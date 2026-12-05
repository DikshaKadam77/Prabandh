from datetime import datetime, timedelta, timezone

from rest_framework.exceptions import NotFound, ValidationError

from . import mongo
from pymongo import ReturnDocument
from .billing import invoice_totals, line_amounts, next_invoice_number
from .stock import apply_movement
from .utils import Conflict, to_oid

IST = timezone(timedelta(hours=5, minutes=30))

def _undo(tenant, user, done, reason):
    """Put back the stock of every line that was already taken."""
    for product, line, _movement in done:
        try:
            apply_movement(tenant, product, user, "in", line["quantity"], reason)
        except NotFound:
            pass          # product was deleted in the meantime; nothing to put back


def create_sale(tenant, store, user, items, payment_method, customer_name):
    db = mongo.get_db()

    # 1. Look every product up and take a snapshot of its name, price and GST rate.
    products, lines, amounts_list = [], [], []
    for item in items:
        try:
            product = db.products.find_one({
                "_id": to_oid(item["product"], "Product"),
                "tenant_id": tenant["_id"],
                "store_id": store["_id"],
            })
        except NotFound:                  # the id was not even a valid id
            product = None
        if product is None:
            raise ValidationError({"items": [f"Product {item['product']} was not found in this store."]})
        gst_rate = product.get("gst_rate", 0)
        amounts = line_amounts(product["price_paise"], item["quantity"], gst_rate)
        products.append(product)
        amounts_list.append(amounts)
        lines.append({
            "product_id": product["_id"],
            "name": product["name"],
            "sku": product["sku"],
            "unit_price_paise": product["price_paise"],
            "quantity": item["quantity"],
            "gst_rate": gst_rate,
            "line_total_paise": amounts["line_total"],
            "taxable_paise": amounts["taxable"],
            "gst_paise": amounts["gst"],
            "cgst_paise": amounts["cgst"],
            "sgst_paise": amounts["sgst"],
        })

    # 2. Take the stock, line by line. If any line is short, give everything back.
    done = []
    try:
        for product, line in zip(products, lines):
            movement = apply_movement(tenant, product, user, "out", line["quantity"], "sale")
            done.append((product, line, movement))
    except Conflict:
        _undo(tenant, user, done, "undo: sale failed")
        raise Conflict(f"Not enough stock for '{line['name']}'.") from None

    # 3. Only now take an invoice number (so failed sales don't leave gaps) and save.
    totals = invoice_totals(amounts_list)
    created_at = datetime.now(timezone.utc)
    sale = {
        "tenant_id": tenant["_id"],
        "store_id": store["_id"],
        "store_name": store["name"],
        "invoice_no": next_invoice_number(tenant),
        "status": "completed",
        "items": lines,
        "payment_method": payment_method,
        "customer_name": customer_name,
        "total_paise": totals["total"],
        "taxable_total_paise": totals["taxable_total"],
        "gst_total_paise": totals["gst_total"],
        "created_by": user["_id"],
        "created_at": created_at,
        "sale_date": created_at.astimezone(IST).date().isoformat(),     # the day, in Indian time
    }
    try:
        sale["_id"] = db.sales.insert_one(sale).inserted_id
    except Exception:
        _undo(tenant, user, done, "undo: sale could not be saved")
        raise

    # 4. Stamp the stock history with the invoice, so you can see why stock moved.
    db.stock_movements.update_many(
        {"_id": {"$in": [m["_id"] for _p, _l, m in done]}},
        {"$set": {"sale_id": sale["_id"], "invoice_no": sale["invoice_no"]}},
    )
    return sale

def cancel_sale(tenant, sale, user, reason):
    db = mongo.get_db()
    when = datetime.now(timezone.utc)
    
    
    cancelled = db.sales.find_one_and_update(
        {"_id": sale["_id"], "tenant_id": tenant["_id"], "status": "completed"},
        {"$set": {
            "status": "cancelled",
            "cancelled_at": when,
            "cancelled_by": user["_id"],
            "cancel_reason": reason,
        }},
        return_document=ReturnDocument.AFTER,
    )
    if  cancelled is None:
        raise Conflict("This sale is already cancelled.")
    
    # Give the stock back
    movement_ids = []
    for line in cancelled["items"]:
        product = db.products.find_one({"_id": line["product_id"], "tenant_id": tenant["_id"]})
        if product is None:
            continue
        movement = apply_movement(tenant, product, user, "in", line["quantity"],
                                f"cancelled {cancelled['invoice_no']}")
        movement_ids.append(movement["_id"])
        
    db.stock_movements.update_many(
        {"_id": {"$in": movement_ids}},
        {"$set": {"sale_id": cancelled["_id"], "invoice_no": cancelled["invoice_no"]}},
        
    )
    return cancelled