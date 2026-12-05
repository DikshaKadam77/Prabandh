from functools import lru_cache

from django.conf import settings
from pymongo import ASCENDING,DESCENDING, MongoClient


@lru_cache(maxsize=1)
def get_client():
    return MongoClient(settings.MONGO_URI, serverSelectionTimeoutMS=5000, tz_aware=True)


def get_db():
    return get_client()[settings.MONGO_DB_NAME]


def ensure_indexes(db=None):
    db = db if db is not None else get_db()
    db.tenants.create_index([("slug", ASCENDING)], unique=True)
    # A tenant can't have two store types with the same key
    # (built-ins use tenant_id = None, so they're unique among themselves too).
    db.store_types.create_index(
        [("tenant_id", ASCENDING), ("key", ASCENDING)], unique=True
    )
    db.stores.create_index(
        [("tenant_id", ASCENDING), ("name", ASCENDING)], unique=True
    )
    db.products.create_index(
        [("tenant_id", ASCENDING), ("store_id", ASCENDING), ("sku", ASCENDING)], unique=True
    )
    db.products.create_index(
        [("tenant_id", ASCENDING), ("store_id", ASCENDING)]
    )
    db.users.create_index([("email", ASCENDING)], unique=True)
    db.memberships.create_index([("user_id", ASCENDING), ("tenant_id", ASCENDING)], unique=True)
    
    db.stock_movements.create_index([("tenant_id", ASCENDING), ("product_id", ASCENDING), ("created_at", DESCENDING)])
    
    db.sales.create_index([("tenant_id", ASCENDING), ("invoice_no", ASCENDING)], unique=True)
    
    db.sales.create_index([("tenant_id", ASCENDING), ("created_at", DESCENDING)])
    
    db.sales.create_index([("tenant_id", ASCENDING), ("sale_date", DESCENDING)])