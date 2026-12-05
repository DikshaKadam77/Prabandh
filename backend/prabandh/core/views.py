from datetime import date, datetime, timedelta, timezone

from rest_framework.permissions import AllowAny
from .permissions import TenantRolePermission 
from pymongo.errors import DuplicateKeyError, PyMongoError
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from .stock import apply_movement
from .sales import IST, cancel_sale, create_sale
import re
from .auth import hash_password, make_token, verify_password
from . import mongo
from .schemas import coerce_query_value, normalize_schema, validate_attributes

from .serializers import (
    RegisterSerializer,
    LoginSerializer,
    ProductSerializer,
    StockMovementsSerializer,
    StoreSerializer, 
    StoreTypeSerializer,
    TenantSerializer,
    SaleSerializer,
    SaleCancelSerializer,
)
from .utils import (
    Conflict,
    paise_to_rupees,
    present_store,
    present_store_type, 
    present_tenant,
    to_oid,
    present_product,
    present_user,
    Unauthorized,
    present_sale,
    present_movement,
)


def now():
    return datetime.now(timezone.utc)

def rupees_to_paise(price):
    return int(price*100)

def get_tenant(slug):
    tenant = mongo.get_db().tenants.find_one({"slug": slug})
    if not tenant:
        raise NotFound("Tenant not found.")
    return tenant

def get_store_type(tenant, key):
    types = list(
        mongo.get_db().store_types.find(
            {"key": key, "tenant_id": {"$in": [tenant["_id"], None]}}
        )
    )
    return types[0] if types else None

def get_store(tenant, store_id):
    store = mongo.get_db().stores.find_one(
        {"_id": to_oid(store_id, "Store"), "tenant_id": tenant["_id"]}
    )
    if not store:
        raise NotFound("Store not found.")
    return store


def get_product(tenant, product_id):
    product = mongo.get_db().products.find_one(
        {"_id": to_oid(product_id, "Product"), "tenant_id": tenant["_id"]}
    )
    if not product:
        raise NotFound("Product not found.")
    return product


def get_sale(tenant, sale_id):
    sale = mongo.get_db().sales.find_one(
        {"_id": to_oid(sale_id, "Sale"), "tenant_id": tenant["_id"]}
    )
    if not sale:
        raise NotFound("Sale not found.")
    return sale


def get_page_params(request):
    try:
        limit = min(max(int(request.query_params.get("limit", 20)), 1), 100)
        offset = max(int(request.query_params.get("offset", 0)), 0)
    except ValueError:
        raise ValidationError({"detail": "limit and offset must be whole numbers."}) from None
    return limit, offset


def get_date_range(request):
    """?from=YYYY-MM-DD&to=YYYY-MM-DD, both days included. Default: the last 30 days (Indian time)."""
    today = datetime.now(IST).date()
    try:
        end = date.fromisoformat(request.query_params.get("to", today.isoformat()))
        start = date.fromisoformat(request.query_params.get("from", (end - timedelta(days=29)).isoformat()))
    except ValueError:
        raise ValidationError({"detail": "from and to must be dates like 2026-12-31."}) from None
    if start > end:
        raise ValidationError({"detail": "'from' must not be after 'to'."})
    if (end - start).days > 365:
        raise ValidationError({"detail": "Please choose at most one year at a time."})
    return start.isoformat(), end.isoformat()


def report_filter(request, tenant):
    """The Mongo filter every report starts from: this tenant, completed sales, in the date range."""
    start, end = get_date_range(request)
    query = {"tenant_id": tenant["_id"], "status": "completed", "sale_date": {"$gte": start, "$lte": end}}
    if request.query_params.get("store"):
        store = get_store(tenant, request.query_params["store"])
        query["store_id"] = store["_id"]
    return query, start, end

def get_int_param(request, name, default, low, high):
    try:
        value = int(request.query_params.get(name, default))
    except ValueError:
        raise ValidationError({name: ["Must be a whole number."]}) from None
    return min(max(value, low), high)

class HealthView(APIView):
    permission_classes = [AllowAny]
    def get(self, request):
        try:
            mongo.get_db().command("ping")
            return Response({"status": "ok", "mongo": "connected"})
        except PyMongoError as e:
            return Response(
                {"status": "error", "mongo": "unreachable", "detail": str(e)[:200]},
                status=503,
            )


class TenantListView(APIView):
    def get(self, request):
        db = mongo.get_db()
        ids = [m["tenant_id"] for m in db.memberships.find({"user_id": request.user["_id"]})]
        docs = db.tenants.find({"_id": {"$in": ids}}).sort("name", 1)
        return Response([present_tenant(d) for d in docs])

    def post(self, request):
        s = TenantSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        db = mongo.get_db()
        doc = {**s.validated_data, "created_at": now()}
        try:
            doc["_id"] = db.tenants.insert_one(doc).inserted_id
        except DuplicateKeyError:
            raise Conflict("A tenant with this slug already exists.") from None
        db.memberships.insert_one({
            "user_id": request.user["_id"],
            "tenant_id": doc["_id"],
            "role": "owner",
            "created_at": now(),
        })
        return Response(present_tenant(doc), status=201)

class TenantDetailView(APIView):
    permission_classes = [TenantRolePermission]
    def get(self, request, slug):
        return Response(present_tenant(get_tenant(slug)))


class StoreTypeListView(APIView):
    """Built-in types + this tenant's own custom types."""
    permission_classes = [TenantRolePermission]
    def get(self, request, slug):
        tenant = get_tenant(slug)
        docs = mongo.get_db().store_types.find(
            {"tenant_id": {"$in": [tenant["_id"], None]}}
        ).sort("key", 1)
        return Response([present_store_type(d) for d in docs])
    
        

    def post(self, request, slug):
        tenant = get_tenant(slug)
        s = StoreTypeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        doc = {
            "tenant_id": tenant["_id"],
            "key": d["key"],
            "label": d["label"],
            "fields": normalize_schema(d["fields"]),
            "created_at": now(),
        }
        try:
            mongo.get_db().store_types.insert_one(doc)
        except DuplicateKeyError:
            raise Conflict("You already have a store type with this key.") from None
        return Response(present_store_type(doc), status=201)
    
#  Store list 

class StoreListView(APIView):
    permission_classes = [TenantRolePermission]
    def get(self, request, slug):
        tenant = get_tenant(slug)
        docs = mongo.get_db().stores.find({"tenant_id": tenant["_id"]}).sort("name", 1)
        return Response([present_store(d) for d in docs])
    
    def post(self, request, slug):
        tenant = get_tenant(slug)
        s = StoreSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        
        if not get_store_type(tenant, d["store_type"]):
            raise ValidationError({"store_type": [f"Unknown store type '{d['store_type']}',"]})
        
        doc = {**d, "tenant_id": tenant["_id"], "created_at": now()}
        try:
            doc["_id"] = mongo.get_db().stores.insert_one(doc).inserted_id
        except DuplicateKeyError:
            raise Conflict("You already have a store with this name.") from None
        return Response(present_store(doc), status=201)
    
    
class StoreDetailView(APIView):
    permission_classes = [TenantRolePermission]
    def get(self, request, slug, store_id):
        tenant = get_tenant(slug)
        return Response(present_store(get_store(tenant, store_id)))
    
    def delete(self, request, slug, store_id):
        tenant = get_tenant(slug)
        store = get_store(tenant, store_id)
        db = mongo.get_db()
        if db.products.count_documents({"tenant_id": tenant["_id"], "store_id": store["_id"]}, limit=1):
            raise Conflict("This store still has products. Delete them first.")
        db.stores.delete_one({"_id": store["_id"]})
        return Response(status=204)
    
    
class ProductListView(APIView):
    permission_classes = [TenantRolePermission]
    def get(self, request, slug):
        tenant = get_tenant(slug)
        query = {"tenant_id": tenant["_id"]}
        params = request.query_params
        store = None
        if params.get("store"):
            store = get_store(tenant, params["store"])
            query["store_id"] = store["_id"]
            
        if params.get("q"):
            query["name"] = {"$regex": re.escape(params["q"][:80]), "$options": "i"}
        
        attr_filters = {k[5:]: v for k, v in params.items() if k.startswith("attr.")}
        if attr_filters:
            if not store:
                raise ValidationError({"detail": "Filtering by attr.* needs ?store=<id> too."})
            store_type = get_store_type(tenant, store["store_type"])
            fields = {f["key"]: f for f in store_type["fields"]}
            for key, raw in attr_filters.items():
                if key not in fields:
                    raise ValidationError({f"attr.{key}": ["Not a field of this store's type."]})
                try:
                    query[f"attributes.{key}"] = coerce_query_value(fields[key], raw)
                except ValueError as e:
                    raise ValidationError({f"attr.{key}": [str(e)]}) from None
        
        limit, offset = get_page_params(request)
        coll = mongo.get_db().products
        total = coll.count_documents(query)
        docs = coll.find(query).sort([("name", 1), ("_id", 1)]).skip(offset).limit(limit)
        return Response({
            "total": total,
            "limit": limit,
            "offset": offset,
            "results": [present_product(d) for d in docs],
        })    
    def post(self, request, slug):
        tenant = get_tenant(slug)
        s = ProductSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        
        try:
            store = get_store(tenant, d["store"])
        except NotFound:
            raise ValidationError({"store": ["Store not found for this tenant."]})
        
        store_type = get_store_type(tenant, store["store_type"])
        attrs, errors = validate_attributes(store_type["fields"], d["attributes"])
        if errors:
            raise ValidationError({"attributes": errors})
        
        doc = {
            "tenant_id": tenant["_id"],
            "store_id": store["_id"],
            "name": d["name"],
            "sku": d["sku"], 
            "price_paise": rupees_to_paise(d["price"]),
            "stock": d["stock"],
            "gst_rate": d["gst_rate"],
            "attributes": attrs,
            "created_at": now(),
            "updated_at": now(),
            
        }
        
        try:
            doc["_id"] = mongo.get_db().products.insert_one(doc).inserted_id
        except DuplicateKeyError:
            raise Conflict("This store already has a product with that SKU.") from None
        return Response(present_product(doc), status=201)
    
class ProductDetailView(APIView):
    permission_classes = [TenantRolePermission]
    def get(self, request, slug, product_id):
        tenant = get_tenant(slug)
        return Response(present_product(get_product(tenant, product_id)))
    
    def patch(self, request, slug, product_id):
        tenant = get_tenant(slug)
        product = get_product(tenant, product_id)
        
        s = ProductSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        
        changes = {}
        for field in ("name", "sku", "stock", "gst_rate"):
            if field in d:
                changes[field] = d[field]
                
        if "price" in d:
            changes["price_paise"] = rupees_to_paise(d["price"])
        if "attributes" in d:
            store = get_store(tenant, product["store_id"])
            store_type = get_store_type(tenant, store["store_type"])
            attrs, errors = validate_attributes(store_type["fields"], d["attributes"])
            if errors:                    
                raise ValidationError({"attributes": errors})
            changes["attributes"] = attrs
                
        if not changes:
            raise ValidationError({"details": "Nothing to update."})
            
        changes["updated_at"] = now()
        try:
            mongo.get_db().products.update_one({"_id": product["_id"]}, {"$set": changes})
        except DuplicateKeyError:
            raise Conflict("This store already has a product with that SKU.") from None
        return Response(present_product(get_product(tenant, product_id)))
    
    def delete(self, request, slug, product_id):
        tenant = get_tenant(slug)
        product = get_product(tenant, product_id)
        mongo.get_db().products.delete_one({"_id": product["_id"]})
        return Response(status=204)
    
class RegisterView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        s = RegisterSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        doc = {
            "name": d["name"],
            "email": d["email"].lower(),
            "password_hash": hash_password(d["password"]),
            "created_at": now(),
        }
        try:
            result = mongo.get_db().users.insert_one(doc)
        except DuplicateKeyError:
            raise Conflict("That email is already registered.") from None
        doc["_id"] = result.inserted_id
        return Response({"user": present_user(doc), "token": make_token(doc["_id"])}, status=201)


class LoginView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        s = LoginSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        user = mongo.get_db().users.find_one({"email": d["email"].lower()})
        if user is None or not verify_password(d["password"], user["password_hash"]):
            raise Unauthorized("Invalid email or password.")
        return Response({"user": present_user(user), "token": make_token(user["_id"])})

# test
class MeView(APIView):
    def get(self, request):
        if request.user is None:
            raise Unauthorized()
        return Response(present_user(request.user))
    
class ProductStockView(APIView):
    permission_classes = [TenantRolePermission]
    
    def post(self, request, slug, product_id):
        tenant = get_tenant(slug)
        product = get_product(tenant, product_id)
        
        s = StockMovementsSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        
        movement = apply_movement(tenant, product, request.user, d["type"], d["quantity"], d["reason"])
        return Response(present_movement(movement), status=201)
    
    def get(self, request, slug, product_id):
        tenant = get_tenant(slug)
        product = get_product(tenant, product_id)
        
        limit, offset = get_page_params(request)
        query = {"tenant_id": tenant["_id"], "product_id": product["_id"]}
        coll = mongo.get_db().stock_movements
        total = coll.count_documents(query)
        docs = coll.find(query).sort([("created_at", -1), ("_id", -1)]).skip(offset).limit(limit)
        return Response({
            "total": total,
            "limit": limit,
            "offset": offset,
            "results": [present_movement(d) for d in docs],
        })
        
class LowStockView(APIView):
    permission_classes = [TenantRolePermission]
    
    def get(self, request, slug):
        tenant = get_tenant(slug)
        threshold = get_int_param(request, "threshold", 5, 0, 100000)
        query = {"tenant_id": tenant["_id"], "stock": {"$lte": threshold}}
        if request.query_params.get("store"):
            store = get_store(tenant, request.query_params["store"])
            query["store_id"] = store["_id"]
            
        limit, offset = get_page_params(request)
        coll = mongo.get_db().products
        total = coll.count_documents(query)
        docs = coll.find(query).sort([("stock", 1), ("name", 1), ("_id", 1)]).skip(offset).limit(limit)
        return Response({
            "threshold": threshold,
            "total": total,
            "limit": limit,
            "offset": offset,
            "results": [present_product(d) for d in docs],
        })
        
class ExpiringView(APIView):
    permission_classes = [TenantRolePermission]
    
    def get(self, request, slug):
        tenant = get_tenant(slug)
        days = get_int_param(request, "days", 30, 0, 3650)
        today = datetime.now(timezone.utc).date()
        until = (today + timedelta(days=days)).isoformat()
        query = {"tenant_id": tenant["_id"], "attributes.expiry_date": {"$lte": until}}
        if request.query_params.get("store"):
            store = get_store(tenant, request.query_params["store"])
            query["store_id"] = store["_id"]

        limit, offset = get_page_params(request)
        coll = mongo.get_db().products
        total = coll.count_documents(query)
        docs = coll.find(query).sort([("attributes.expiry_date", 1), ("_id", 1)]).skip(offset).limit(limit)
        return Response({
            "today": today.isoformat(),
            "until": until,
            "total": total,
            "limit": limit,
            "offset": offset,
            "results": [present_product(d) for d in docs],
        })
        

class SaleListView(APIView):
    permission_classes = [TenantRolePermission]
    role_needed = {"POST": "staff"}          # cashiers (staff) may create sales

    def post(self, request, slug):
        tenant = get_tenant(slug)
        s = SaleSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data

        try:
            store = get_store(tenant, d["store"])
        except NotFound:
            raise ValidationError({"store": ["Store not found for this tenant."]}) from None

        sale = create_sale(tenant, store, request.user, d["items"], d["payment_method"], d["customer_name"])
        return Response(present_sale(sale), status=201)

    def get(self, request, slug):
        tenant = get_tenant(slug)
        query = {"tenant_id": tenant["_id"]}
        if request.query_params.get("store"):
            store = get_store(tenant, request.query_params["store"])
            query["store_id"] = store["_id"]
        if request.query_params.get("status") in ("completed", "cancelled"):
            query["status"] = request.query_params["status"]

        limit, offset = get_page_params(request)
        coll = mongo.get_db().sales
        total = coll.count_documents(query)
        docs = coll.find(query).sort([("created_at", -1), ("_id", -1)]).skip(offset).limit(limit)
        return Response({
            "total": total,
            "limit": limit,
            "offset": offset,
            "results": [present_sale(d) for d in docs],
        })


class SaleDetailView(APIView):
    permission_classes = [TenantRolePermission]

    def get(self, request, slug, sale_id):
        tenant = get_tenant(slug)
        return Response(present_sale(get_sale(tenant, sale_id)))


class SaleCancelView(APIView):
    permission_classes = [TenantRolePermission]

    def post(self, request, slug, sale_id):
        tenant = get_tenant(slug)
        sale = get_sale(tenant, sale_id)
        s = SaleCancelSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        cancelled = cancel_sale(tenant, sale, request.user, s.validated_data["reason"])
        return Response(present_sale(cancelled))
    
class SalesSummaryView(APIView):
    permission_classes = [TenantRolePermission]
    role_needed = {"GET": "manager"}
    
    def get(self, request, slug):
        tenant = get_tenant(slug)
        query, start, end = report_filter(request, tenant)
        sales = mongo.get_db().sales
        
        rows = list(sales.aggregate([
            {"$match": query},
            {"$group": {
                "_id": None,
                "count": {"$sum": 1},
                "total": {"$sum": "$total_paise"},
                "taxable": {"$sum": "$taxable_total_paise"},
                "gst": {"$sum": "$gst_total_paise"},
            }},
        ]))
        overall = rows[0] if rows else {"count": 0, "total": 0, "taxable": 0, "gst": 0}
        
        by_method = sales.aggregate([
            {"$match": query},
            {"$group": {"_id": "$payment_method", "count": {"$sum": 1}, "total": {"$sum": "$total_paise"}}},
            {"$sort": {"_id": 1}},
        ])
        cancelled = sales.count_documents({**query, "status": "cancelled"})
        
        average = overall["total"] // overall["count"] if overall["count"] else 0
        return Response({
            "from": start,
            "to": end,
            "sales_count": overall["count"],
            "total": paise_to_rupees(overall["total"]),
            "taxable_total": paise_to_rupees(overall["taxable"]),
            "gst_total": paise_to_rupees(overall["gst"]),
            "average_bill": paise_to_rupees(average),
            "cancelled_count": cancelled,
            "by_payment_method": [
                {"method": m["_id"], "count": m["count"], "total": paise_to_rupees(m["total"])}
                for m in by_method
            ],
        })
        

class DailySalesView(APIView):
    permission_classes = [TenantRolePermission]
    role_needed = {"GET": "manager"}
    
    def get(self, request, slug):
        tenant = get_tenant(slug)
        query, start, end = report_filter(request, tenant)
        rows = mongo.get_db().sales.aggregate([
            {"$match": query},
            {"$group": {
                "_id": "$sale_date",
                "count": {"$sum": 1},
                "total": {"$sum": "$total_paise"},
                "gst": {"$sum": "$gst_total_paise"},
            }},
        ])
        by_day = {r["_id"]: r for r in rows}
        
        #  One entry for EVERY day in the range, including days with no sales.
        days = []
        day = date.fromisoformat(start)
        last = date.fromisoformat(end)
        while day <= last:
            row = by_day.get(day.isoformat(), {"count": 0, "total": 0, "gst": 0})
            days.append({
                "date": day.isoformat(),
                "sales_count": row["count"],
                "total": paise_to_rupees(row["total"]),
                "gst_total": paise_to_rupees(row["gst"]),
            })
            day += timedelta(days=1)
        return Response({"from": start, "to": end, "days": days}) 
    
    
#  Top Product : stage 10.4

class TopProductsView(APIView):
    permission_classes = [TenantRolePermission]
    role_needed = {"GET": "manager"}
    
    def get(self, request, slug):
        tenant = get_tenant(slug)
        query, start, end = report_filter(request, tenant)
        limit = get_int_param(request, "limit", 10,1,50)
        sort_by = request.query_params.get("sort", "revenue")
        if sort_by not in ("revenue", "quantity"):
            raise ValidationError({"sort": ["Must be 'revenue' or 'quantity'."]})

        rows = mongo.get_db().sales.aggregate([
            {"$match": query},
            {"$unwind": "$items"},                       # one row per sold line
            {"$group": {
                "_id": "$items.product_id",
                "name": {"$first": "$items.name"},
                "sku": {"$first": "$items.sku"},
                "quantity": {"$sum": "$items.quantity"},
                "revenue": {"$sum": "$items.line_total_paise"},
            }},
            {"$sort": {sort_by: -1, "_id": 1}},          # biggest first; _id breaks ties
            {"$limit": limit},
        ])
        return Response({
            "from": start,
            "to": end,
            "sort": sort_by,
            "results": [
                {
                    "product": str(r["_id"]),
                    "name": r["name"],
                    "sku": r["sku"],
                    "quantity_sold": r["quantity"],
                    "revenue": paise_to_rupees(r["revenue"]),
                }
                for r in rows
            ],
        })
        
#  stage 10.5

GST_FIELDS = ("taxable", "cgst", "sgst", "gst", "total")


def gst_money(row):
    """Turn one bucket (in paise) into rupee text."""
    return {name: paise_to_rupees(row[name]) for name in GST_FIELDS}


class GstSummaryView(APIView):
    permission_classes = [TenantRolePermission]
    role_needed = {"GET": "manager"}

    def get(self, request, slug):
        tenant = get_tenant(slug)
        query, start, end = report_filter(request, tenant)

        slabs = list(mongo.get_db().sales.aggregate([
            {"$match": query},
            {"$unwind": "$items"},
            {"$group": {
                "_id": "$items.gst_rate",
                "taxable": {"$sum": "$items.taxable_paise"},
                "cgst": {"$sum": "$items.cgst_paise"},
                "sgst": {"$sum": "$items.sgst_paise"},
                "gst": {"$sum": "$items.gst_paise"},
                "total": {"$sum": "$items.line_total_paise"},
            }},
            {"$sort": {"_id": 1}},
        ]))
        totals = {name: sum(s[name] for s in slabs) for name in GST_FIELDS}

        return Response({
            "from": start,
            "to": end,
            "slabs": [{"gst_rate": s["_id"], **gst_money(s)} for s in slabs],
            "totals": gst_money(totals),
        })