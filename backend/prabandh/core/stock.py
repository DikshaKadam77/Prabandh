from datetime import datetime, timezone

from pymongo import ReturnDocument
from rest_framework.exceptions import NotFound

from . import mongo
from .utils import Conflict

def apply_movement(tenant, product, user, kind, quantity, reason):
    db = mongo.get_db()
    when = datetime.now(timezone.utc)
    
    query = {"_id": product["_id"], "tenant_id": tenant["_id"]}
    if kind == "in":
        change = {"$inc": {"stock": quantity}}
    elif kind == "out":
        query["stock"] = {"$gte": quantity}
        change = {"$inc": {"stock": -quantity}}
    else:
        change = {"$set": {"stock": quantity}}
    change.setdefault("$set", {})["updated_at"] = when
    
    after = db.products.find_one_and_update(
        query, change, return_document=ReturnDocument.AFTER
    )
    if after is None:
        if kind == "out":
            raise Conflict("Not enough stock for this.")
        raise NotFound("Product not found.")
    
    movement = {
        "tenant_id": tenant["_id"],
        "store_id": product["store_id"],
        "product_id": product["_id"],
        "type": kind,
        "quantity": quantity,
        "stock_after": after["stock"],
        "reason": reason,
        "created_by": user["_id"],
        "created_at": when,
    }
    movement["_id"] = db.stock_movements.insert_one(movement).inserted_id
    return movement