from bson import ObjectId
from bson.errors import InvalidId
from rest_framework.exceptions import APIException, NotFound

def _iso(dt):
    return dt.isoformat() if dt else None

class Conflict(APIException):
    status_code = 409
    default_detail = "That already exists."
    default_code = "conflict"

class Unauthorized(APIException):
    status_code = 401
    default_detail = "Unauthorized."
    default_code = "unauthorized"

def present_tenant(d):
    return {
        "id": str(d["_id"]),
        "name": d["name"],
        "slug": d["slug"],
        "created_at": d["created_at"].isoformat(),
    }


def present_store_type(d):
    return {
        "key": d["key"],
        "label": d["label"],
        "fields": d["fields"],
        "builtin": d.get("tenant_id") is None,   # True for grocery/apparel/electronics
    }
    
def to_oid(value, what="item"):
    try:
        return ObjectId(str(value))
    except (InvalidId, TypeError):
        raise NotFound(f"{what} not found.")
    
    
def present_store(d):
    return {
        "id": str(d["_id"]),
        "name": d["name"],
        "store_type": d["store_type"],
        "city": d.get("city", ""),
        "address": d.get("address", ""),
        "created_at": d["created_at"].isoformat(),
    }
    
def present_user(user):
    return {
        "id": str(user["_id"]),
        "name": user["name"],
        "email": user["email"],
    }
    
def paise_to_rupees(price):
    return f"{price//100}.{price%100:02d}"

def present_product(d):
    return {
        "id": str(d["_id"]),
        "store": str(d["store_id"]),
        "name": d["name"],
        "sku": d["sku"],
        "price": paise_to_rupees(d["price_paise"]),
        "stock": d["stock"],
        "attributes": d.get("attributes", {}),
        "created_at": d["created_at"].isoformat(),
        "updated_at": d["updated_at"].isoformat(),
    }

def present_movement(m):
    return {
        "id": str(m["_id"]),
        "product": str(m["product_id"]),
        "type": m["type"],
        "quantity": m["quantity"],
        "stock_after": m["stock_after"],
        "reason": m["reason"],
        "created_by": str(m["created_by"]),
        "created_at": _iso(m.get("created_at")),
    }

