from bson import ObjectId
from bson.errors import InvalidId
from rest_framework.exceptions import APIException, NotFound



class Conflict(APIException):
    status_code = 409
    default_detail = "That already exists."
    default_code = "conflict"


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