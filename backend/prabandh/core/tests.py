from datetime import datetime, timedelta, timezone
from unittest import mock

import jwt
import mongomock
from bson import ObjectId
from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from core import mongo
from core.sales import IST


# Real password hashing is slow on purpose. Tests use a fast one so they finish quickly.
@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ApiTestCase(SimpleTestCase):
    """Every test starts with a fresh, empty fake MongoDB and nobody logged in."""

    def setUp(self):
        self.db = mongomock.MongoClient()["prabandh_test"]
        patcher = mock.patch.object(mongo, "get_db", return_value=self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        call_command("init_mongo", verbosity=0)
        self.c = APIClient()
        self.tokens = {}          # name -> token, so a test can switch person

    # ---- people ------------------------------------------------------
    def register(self, email, name="Test User"):
        """Create a user and return (token, user_id). Does NOT log them in."""
        r = self.c.post("/api/auth/register/",
                        {"name": name, "email": email, "password": "password123"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.tokens[email] = r.json()["token"]
        return r.json()["token"], r.json()["user"]["id"]

    def log_in_as(self, token):
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def log_out(self):
        self.c.credentials()

    def act_as(self, who):
        """Switch to a person by email, or to a tenant's owner by slug."""
        key = who if who in self.tokens else f"{who}@example.com"
        self.log_in_as(self.tokens[key])

    # ---- data helpers so tests stay short -----------------------------
    def make_tenant(self, slug="sharma"):
        """Registers an owner for this tenant, logs in as them, creates the tenant."""
        token, _ = self.register(f"{slug}@example.com")
        self.log_in_as(token)
        r = self.c.post("/api/tenants/", {"name": slug.title(), "slug": slug}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        return slug

    def add_member(self, slug, email, role):
        """Give an existing/new user a role in a tenant (straight into the database)."""
        token, user_id = self.register(email)
        tenant = self.db.tenants.find_one({"slug": slug})
        self.db.memberships.insert_one({"user_id": ObjectId(user_id), "tenant_id": tenant["_id"], "role": role})
        return token

    def make_store(self, tenant, name, store_type):
        r = self.c.post(f"/api/tenants/{tenant}/stores/",
                        {"name": name, "store_type": store_type}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()["id"]

    def post_product(self, tenant, store, **changes):
        body = {"store": store, "name": "Thing", "sku": "S1", "price": "10", "stock": 1, "attributes": {}}
        body.update(changes)
        return self.c.post(f"/api/tenants/{tenant}/products/", body, format="json")


GROCERY_OK = {"unit": "kg", "expiry_date": "2027-03-01"}
KURTA_OK = {"size": "L", "color": "Indigo", "fabric": "Cotton"}


class TenantTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        token, _ = self.register("someone@example.com")
        self.log_in_as(token)

    def test_health(self):
        self.log_out()                                   # health is public
        self.assertEqual(self.c.get("/api/health/").json()["mongo"], "connected")

    def test_create_and_duplicate(self):
        body = {"name": "Sharma Retail", "slug": "sharma"}
        self.assertEqual(self.c.post("/api/tenants/", body, format="json").status_code, 201)
        self.assertEqual(self.c.post("/api/tenants/", body, format="json").status_code, 409)

    def test_bad_slug(self):
        r = self.c.post("/api/tenants/", {"name": "X", "slug": "has spaces"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_unknown_tenant(self):
        self.assertEqual(self.c.get("/api/tenants/nope/stores/").status_code, 404)


class StoreTypeTests(ApiTestCase):
    def test_builtin_types_exist(self):
        t = self.make_tenant()
        keys = {x["key"] for x in self.c.get(f"/api/tenants/{t}/store-types/").json()}
        self.assertTrue({"grocery", "apparel", "electronics"} <= keys)

    def test_custom_type_is_private_to_its_tenant(self):
        a, b = self.make_tenant("ta"), self.make_tenant("tb")
        self.act_as(a)
        r = self.c.post(f"/api/tenants/{a}/store-types/", {
            "key": "pharmacy", "label": "Pharmacy",
            "fields": [{"key": "batch_no", "type": "text", "required": True}]}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.act_as(b)
        keys_b = {x["key"] for x in self.c.get(f"/api/tenants/{b}/store-types/").json()}
        self.assertNotIn("pharmacy", keys_b)

    def test_bad_definitions_rejected(self):
        t = self.make_tenant()
        bad = [[], [{"key": "a", "type": "color"}], [{"key": "a", "type": "choice"}],
               [{"key": "Bad Key", "type": "text"}]]
        for fields in bad:
            r = self.c.post(f"/api/tenants/{t}/store-types/",
                            {"key": "x1", "label": "X", "fields": fields}, format="json")
            self.assertEqual(r.status_code, 400, fields)


class StoreTests(ApiTestCase):
    def test_store_with_unknown_type(self):
        t = self.make_tenant()
        r = self.c.post(f"/api/tenants/{t}/stores/", {"name": "S", "store_type": "spaceship"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_duplicate_store_name(self):
        t = self.make_tenant()
        self.make_store(t, "Mart", "grocery")
        r = self.c.post(f"/api/tenants/{t}/stores/", {"name": "Mart", "store_type": "grocery"}, format="json")
        self.assertEqual(r.status_code, 409)

    def test_bad_id_is_404_not_500(self):
        t = self.make_tenant()
        self.assertEqual(self.c.get(f"/api/tenants/{t}/stores/hello/").status_code, 404)

    def test_other_tenant_cannot_see_store(self):
        a, b = self.make_tenant("ta"), self.make_tenant("tb")
        self.act_as(a)
        store = self.make_store(a, "Mart", "grocery")
        self.act_as(b)
        self.assertEqual(self.c.get(f"/api/tenants/{b}/stores/{store}/").status_code, 404)
        self.assertEqual(self.c.delete(f"/api/tenants/{b}/stores/{store}/").status_code, 404)

    def test_cannot_delete_store_with_products(self):
        t = self.make_tenant()
        store = self.make_store(t, "Mart", "grocery")
        self.post_product(t, store, attributes=GROCERY_OK)
        self.assertEqual(self.c.delete(f"/api/tenants/{t}/stores/{store}/").status_code, 409)


class ProductTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.t = self.make_tenant()
        self.mart = self.make_store(self.t, "Mart", "grocery")
        self.fashion = self.make_store(self.t, "Fashion", "apparel")

    def test_grocery_and_apparel_live_together(self):
        r1 = self.post_product(self.t, self.mart, name="Rice", sku="RICE1", price="89.50", attributes=GROCERY_OK)
        r2 = self.post_product(self.t, self.fashion, name="Kurta", sku="KUR1", price="799", attributes=KURTA_OK)
        self.assertEqual(r1.status_code, 201, r1.content)
        self.assertEqual(r2.status_code, 201, r2.content)
        self.assertEqual(r1.json()["price"], "89.50")
        self.assertEqual(r2.json()["price"], "799.00")
        self.assertEqual(self.db.products.count_documents({}), 2)   # ONE collection

    def test_price_is_stored_as_whole_paise(self):
        self.post_product(self.t, self.mart, sku="P1", price="89.50", attributes=GROCERY_OK)
        self.assertEqual(self.db.products.find_one({"sku": "P1"})["price_paise"], 8950)

    def test_kurta_rejects_grocery_fields_and_missing_required(self):
        r = self.post_product(self.t, self.fashion, attributes={"unit": "kg", "size": "L"})
        self.assertEqual(r.status_code, 400)
        errors = r.json()["attributes"]
        self.assertIn("unit", errors)       # not allowed for apparel
        self.assertIn("color", errors)      # required, missing
        self.assertIn("fabric", errors)

    def test_bad_attribute_values(self):
        r = self.post_product(self.t, self.mart, attributes={"unit": "bucket", "expiry_date": "31/12/2027"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(set(r.json()["attributes"]), {"unit", "expiry_date"})

    def test_bad_price_and_stock(self):
        self.assertEqual(self.post_product(self.t, self.mart, price="-1", attributes=GROCERY_OK).status_code, 400)
        self.assertEqual(self.post_product(self.t, self.mart, price="1.234", attributes=GROCERY_OK).status_code, 400)
        self.assertEqual(self.post_product(self.t, self.mart, stock=-3, attributes=GROCERY_OK).status_code, 400)

    def test_duplicate_sku_in_same_store(self):
        self.assertEqual(self.post_product(self.t, self.mart, attributes=GROCERY_OK).status_code, 201)
        self.assertEqual(self.post_product(self.t, self.mart, attributes=GROCERY_OK).status_code, 409)

    def test_same_sku_in_different_stores_is_fine(self):
        self.assertEqual(self.post_product(self.t, self.mart, sku="X", attributes=GROCERY_OK).status_code, 201)
        self.assertEqual(self.post_product(self.t, self.fashion, sku="X", attributes=KURTA_OK).status_code, 201)

    def test_store_must_exist_and_belong_to_tenant(self):
        other = self.make_tenant("other")
        other_store = self.make_store(other, "Theirs", "grocery")
        self.act_as(self.t)
        self.assertEqual(self.post_product(self.t, "abc", attributes=GROCERY_OK).status_code, 400)
        self.assertEqual(self.post_product(self.t, other_store, attributes=GROCERY_OK).status_code, 400)

    def test_patch_and_delete(self):
        pid = self.post_product(self.t, self.mart, attributes=GROCERY_OK).json()["id"]
        url = f"/api/tenants/{self.t}/products/{pid}/"
        r = self.c.patch(url, {"price": "95", "stock": 30}, format="json")
        self.assertEqual((r.json()["price"], r.json()["stock"]), ("95.00", 30))
        bad = self.c.patch(url, {"attributes": {"unit": "oops", "expiry_date": "2027-03-01"}}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.c.patch(url, {}, format="json").status_code, 400)
        self.assertEqual(self.c.delete(url).status_code, 204)
        self.assertEqual(self.c.get(url).status_code, 404)

    def test_other_tenant_cannot_touch_product(self):
        pid = self.post_product(self.t, self.mart, attributes=GROCERY_OK).json()["id"]
        other = self.make_tenant("other")
        url = f"/api/tenants/{other}/products/{pid}/"
        self.assertEqual(self.c.get(url).status_code, 404)
        self.assertEqual(self.c.delete(url).status_code, 404)


class ProductListTests(ApiTestCase):
    """Stage 6: pages, search and filters."""

    def setUp(self):
        super().setUp()
        self.t = self.make_tenant()
        self.mart = self.make_store(self.t, "Mart", "grocery")
        self.fashion = self.make_store(self.t, "Fashion", "apparel")
        for i in range(5):
            self.post_product(self.t, self.mart, name=f"Item {i}", sku=f"G{i}",
                              attributes={**GROCERY_OK, "is_refrigerated": i % 2 == 0})
        self.post_product(self.t, self.fashion, name="Red Shirt", sku="K1", attributes={**KURTA_OK, "color": "Red"})
        self.post_product(self.t, self.fashion, name="Blue Shirt", sku="K2", attributes={**KURTA_OK, "color": "Blue"})
        self.url = f"/api/tenants/{self.t}/products/"

    def test_response_shape_and_total(self):
        data = self.c.get(self.url).json()
        self.assertEqual(data["total"], 7)
        self.assertEqual(set(data), {"total", "limit", "offset", "results"})

    def test_pagination(self):
        data = self.c.get(self.url + "?limit=3&offset=6").json()
        self.assertEqual((data["total"], len(data["results"])), (7, 1))

    def test_pages_do_not_overlap(self):
        first = [p["id"] for p in self.c.get(self.url + "?limit=4").json()["results"]]
        second = [p["id"] for p in self.c.get(self.url + "?limit=4&offset=4").json()["results"]]
        self.assertEqual(len(set(first) | set(second)), 7)

    def test_limit_is_capped_and_bad_values_rejected(self):
        self.assertEqual(self.c.get(self.url + "?limit=500").json()["limit"], 100)
        self.assertEqual(self.c.get(self.url + "?limit=abc").status_code, 400)
        self.assertEqual(self.c.get(self.url + "?offset=-3").json()["offset"], 0)

    def test_filter_by_store(self):
        self.assertEqual(self.c.get(self.url + f"?store={self.fashion}").json()["total"], 2)
        self.assertEqual(self.c.get(self.url + "?store=hello").status_code, 404)

    def test_search_by_name_ignores_case(self):
        self.assertEqual(self.c.get(self.url + "?q=SHIRT").json()["total"], 2)
        self.assertEqual(self.c.get(self.url + "?q=nothing").json()["total"], 0)

    def test_search_is_safe_against_regex_characters(self):
        self.assertEqual(self.c.get(self.url + "?q=.*").json()["total"], 0)

    def test_filter_by_text_attribute(self):
        base = self.url + f"?store={self.fashion}"
        self.assertEqual(self.c.get(base + "&attr.color=Red").json()["total"], 1)
        self.assertEqual(self.c.get(base + "&attr.color=Green").json()["total"], 0)

    def test_filter_by_boolean_attribute(self):
        base = self.url + f"?store={self.mart}"
        self.assertEqual(self.c.get(base + "&attr.is_refrigerated=true").json()["total"], 3)
        self.assertEqual(self.c.get(base + "&attr.is_refrigerated=false").json()["total"], 2)

    def test_attribute_filter_needs_a_store(self):
        self.assertEqual(self.c.get(self.url + "?attr.color=Red").status_code, 400)

    def test_attribute_filter_rejects_unknown_field_and_bad_value(self):
        base = self.url + f"?store={self.fashion}"
        self.assertEqual(self.c.get(base + "&attr.unit=kg").status_code, 400)       # not an apparel field
        self.assertEqual(self.c.get(base + "&attr.size=XXXL").status_code, 400)     # not an allowed size
        self.assertEqual(self.c.get(self.url + f"?store={self.mart}&attr.is_refrigerated=maybe").status_code, 400)

    def test_filters_never_leak_other_tenants_products(self):
        other = self.make_tenant("other")
        self.assertEqual(self.c.get(f"/api/tenants/{other}/products/").json()["total"], 0)


# =====================  STAGE 7: login and permissions  =====================

class AuthTests(ApiTestCase):
    def reg(self, **changes):
        body = {"name": "Diksha", "email": "diksha@example.com", "password": "password123"}
        body.update(changes)
        return self.c.post("/api/auth/register/", body, format="json")

    def test_register_returns_token_and_hides_password(self):
        r = self.reg()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertIn("token", r.json())
        self.assertNotIn("password", r.content.decode())
        self.assertEqual(set(r.json()["user"]), {"id", "name", "email"})

    def test_password_is_stored_hashed(self):
        self.reg()
        saved = self.db.users.find_one({"email": "diksha@example.com"})
        self.assertNotEqual(saved["password_hash"], "password123")
        self.assertNotIn("password123", saved["password_hash"])

    def test_duplicate_email_even_with_different_capitals(self):
        self.assertEqual(self.reg().status_code, 201)
        self.assertEqual(self.reg(email="DIKSHA@example.com").status_code, 409)

    def test_bad_registration_input(self):
        self.assertEqual(self.reg(password="short").status_code, 400)
        self.assertEqual(self.reg(email="not-an-email").status_code, 400)
        self.assertEqual(self.reg(name="").status_code, 400)

    def test_login_works_with_any_capitals_in_email(self):
        self.reg()
        r = self.c.post("/api/auth/login/", {"email": "Diksha@Example.com", "password": "password123"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn("token", r.json())

    def test_wrong_password_and_unknown_email_look_the_same(self):
        self.reg()
        wrong = self.c.post("/api/auth/login/", {"email": "diksha@example.com", "password": "nope-nope"}, format="json")
        unknown = self.c.post("/api/auth/login/", {"email": "who@example.com", "password": "password123"}, format="json")
        self.assertEqual((wrong.status_code, unknown.status_code), (401, 401))
        self.assertEqual(wrong.json(), unknown.json())      # attacker learns nothing

    def test_me_with_valid_token(self):
        token = self.reg().json()["token"]
        self.log_in_as(token)
        r = self.c.get("/api/auth/me/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["email"], "diksha@example.com")

    def test_me_without_token_or_with_bad_token(self):
        self.assertEqual(self.c.get("/api/auth/me/").status_code, 401)
        self.c.credentials(HTTP_AUTHORIZATION="Bearer garbage")
        self.assertEqual(self.c.get("/api/auth/me/").status_code, 401)
        self.c.credentials(HTTP_AUTHORIZATION="Token abc")      # wrong word, not "Bearer"
        self.assertEqual(self.c.get("/api/auth/me/").status_code, 401)

    def test_expired_token_is_rejected(self):
        user_id = self.reg().json()["user"]["id"]
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        old = jwt.encode({"sub": user_id, "iat": past - timedelta(hours=12), "exp": past},
                         settings.SECRET_KEY, algorithm="HS256")
        self.log_in_as(old)
        self.assertEqual(self.c.get("/api/auth/me/").status_code, 401)

    def test_token_signed_with_another_key_is_rejected(self):
        user_id = self.reg().json()["user"]["id"]
        fake = jwt.encode({"sub": user_id, "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                          "some-other-secret-key-that-is-long-enough-123", algorithm="HS256")
        self.log_in_as(fake)
        self.assertEqual(self.c.get("/api/auth/me/").status_code, 401)

    def test_token_of_deleted_user_stops_working(self):
        token = self.reg().json()["token"]
        self.db.users.delete_many({})
        self.log_in_as(token)
        self.assertEqual(self.c.get("/api/auth/me/").status_code, 401)

    def test_everything_except_health_register_login_needs_a_token(self):
        t = self.make_tenant()
        self.log_out()
        for url in ("/api/tenants/", f"/api/tenants/{t}/", f"/api/tenants/{t}/stores/",
                    f"/api/tenants/{t}/products/", f"/api/tenants/{t}/store-types/"):
            self.assertEqual(self.c.get(url).status_code, 401, url)
        self.assertEqual(self.c.get("/api/health/").status_code, 200)


class PermissionTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.t = self.make_tenant("acme")               # logged in as acme's owner
        self.store = self.make_store(self.t, "Mart", "grocery")
        self.pid = self.post_product(self.t, self.store, attributes=GROCERY_OK).json()["id"]
        self.staff = self.add_member(self.t, "staff@example.com", "staff")
        self.manager = self.add_member(self.t, "manager@example.com", "manager")
        self.owner = self.tokens["acme@example.com"]
        self.base = f"/api/tenants/{self.t}"

    def test_creator_becomes_owner(self):
        tenant = self.db.tenants.find_one({"slug": self.t})
        m = self.db.memberships.find_one({"tenant_id": tenant["_id"], "role": "owner"})
        self.assertIsNotNone(m)

    def test_tenant_list_shows_only_my_tenants(self):
        other = self.make_tenant("other")               # now logged in as other's owner
        slugs = [x["slug"] for x in self.c.get("/api/tenants/").json()]
        self.assertEqual(slugs, [other])

    def test_outsider_gets_404_everywhere(self):
        self.make_tenant("other")                       # outsider = other's owner
        for url in (f"{self.base}/", f"{self.base}/stores/", f"{self.base}/products/",
                    f"{self.base}/stores/{self.store}/", f"{self.base}/products/{self.pid}/"):
            self.assertEqual(self.c.get(url).status_code, 404, url)
        self.assertEqual(self.post_product(self.t, self.store, sku="HACK", attributes=GROCERY_OK).status_code, 404)
        self.assertEqual(self.c.delete(f"{self.base}/products/{self.pid}/").status_code, 404)

    def test_staff_can_read_but_not_change(self):
        self.log_in_as(self.staff)
        self.assertEqual(self.c.get(f"{self.base}/stores/").status_code, 200)
        self.assertEqual(self.c.get(f"{self.base}/products/").status_code, 200)
        self.assertEqual(self.c.get(f"{self.base}/products/{self.pid}/").status_code, 200)
        self.assertEqual(self.post_product(self.t, self.store, sku="NEW", attributes=GROCERY_OK).status_code, 403)
        self.assertEqual(self.c.patch(f"{self.base}/products/{self.pid}/", {"stock": 5}, format="json").status_code, 403)
        self.assertEqual(self.c.delete(f"{self.base}/products/{self.pid}/").status_code, 403)
        r = self.c.post(f"{self.base}/stores/", {"name": "New", "store_type": "grocery"}, format="json")
        self.assertEqual(r.status_code, 403)

    def test_manager_can_create_and_edit_but_not_delete(self):
        self.log_in_as(self.manager)
        self.assertEqual(self.post_product(self.t, self.store, sku="NEW", attributes=GROCERY_OK).status_code, 201)
        self.assertEqual(self.c.patch(f"{self.base}/products/{self.pid}/", {"stock": 5}, format="json").status_code, 200)
        self.assertEqual(self.c.delete(f"{self.base}/products/{self.pid}/").status_code, 403)
        self.assertEqual(self.c.delete(f"{self.base}/stores/{self.store}/").status_code, 403)

    def test_owner_can_delete(self):
        self.log_in_as(self.owner)
        self.assertEqual(self.c.delete(f"{self.base}/products/{self.pid}/").status_code, 204)
        self.assertEqual(self.c.delete(f"{self.base}/stores/{self.store}/").status_code, 204)

    def test_role_in_one_tenant_gives_nothing_in_another(self):
        other = self.make_tenant("other")
        # the acme OWNER has no role in "other", so they are an outsider there
        self.log_in_as(self.owner)
        self.assertEqual(self.c.get(f"/api/tenants/{other}/stores/").status_code, 404)


# =====================  STAGE 8: stock movements and alerts  =====================

class StockTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.t = self.make_tenant("acme")                  # logged in as owner
        self.store = self.make_store(self.t, "Mart", "grocery")
        self.pid = self.post_product(self.t, self.store, stock=10, attributes=GROCERY_OK).json()["id"]
        self.url = f"/api/tenants/{self.t}/products/{self.pid}/stock/"
        self.product_url = f"/api/tenants/{self.t}/products/{self.pid}/"

    def move(self, **body):
        return self.c.post(self.url, body, format="json")

    def stock_now(self):
        return self.c.get(self.product_url).json()["stock"]

    def test_stock_in_adds(self):
        r = self.move(type="in", quantity=5, reason="delivery")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["stock_after"], 15)
        self.assertEqual(self.stock_now(), 15)

    def test_stock_out_subtracts(self):
        r = self.move(type="out", quantity=3, reason="sold")
        self.assertEqual((r.status_code, r.json()["stock_after"]), (201, 7))
        self.assertEqual(self.stock_now(), 7)

    def test_cannot_take_out_more_than_you_have(self):
        r = self.move(type="out", quantity=11)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.stock_now(), 10)                                  # unchanged
        self.assertEqual(self.db.stock_movements.count_documents({}), 0)        # nothing recorded

    def test_can_take_out_exactly_everything(self):
        self.assertEqual(self.move(type="out", quantity=10).status_code, 201)
        self.assertEqual(self.stock_now(), 0)
        self.assertEqual(self.move(type="out", quantity=1).status_code, 409)    # now empty

    def test_adjust_sets_the_number_after_a_recount(self):
        self.assertEqual(self.move(type="adjust", quantity=25, reason="recount").json()["stock_after"], 25)
        self.assertEqual(self.stock_now(), 25)
        self.assertEqual(self.move(type="adjust", quantity=0).status_code, 201)   # empty shelf is fine
        self.assertEqual(self.stock_now(), 0)

    def test_bad_input_is_rejected(self):
        self.assertEqual(self.move(type="in", quantity=0).status_code, 400)
        self.assertEqual(self.move(type="out", quantity=0).status_code, 400)
        self.assertEqual(self.move(type="in", quantity=-4).status_code, 400)
        self.assertEqual(self.move(type="steal", quantity=1).status_code, 400)
        self.assertEqual(self.move(quantity=1).status_code, 400)
        self.assertEqual(self.move(type="in").status_code, 400)
        self.assertEqual(self.move(type="in", quantity="abc").status_code, 400)
        self.assertEqual(self.stock_now(), 10)

    def test_movement_remembers_who_and_why(self):
        self.move(type="out", quantity=2, reason="damaged in transit")
        saved = self.db.stock_movements.find_one({})
        owner = self.db.users.find_one({"email": "acme@example.com"})
        self.assertEqual(saved["created_by"], owner["_id"])
        self.assertEqual(saved["reason"], "damaged in transit")
        self.assertEqual(saved["type"], "out")

    def test_history_is_newest_first_and_paged(self):
        for n in (1, 2, 3):
            self.move(type="in", quantity=n)
        data = self.c.get(self.url).json()
        self.assertEqual(data["total"], 3)
        self.assertEqual([m["quantity"] for m in data["results"]], [3, 2, 1])
        page = self.c.get(self.url + "?limit=2&offset=2").json()
        self.assertEqual([m["quantity"] for m in page["results"]], [1])

    def test_history_only_shows_this_product(self):
        other = self.post_product(self.t, self.store, sku="OTHER", attributes=GROCERY_OK).json()["id"]
        self.c.post(f"/api/tenants/{self.t}/products/{other}/stock/", {"type": "in", "quantity": 9}, format="json")
        self.move(type="in", quantity=1)
        self.assertEqual(self.c.get(self.url).json()["total"], 1)

    def test_unknown_product_is_404(self):
        bad = f"/api/tenants/{self.t}/products/hello/stock/"
        self.assertEqual(self.c.post(bad, {"type": "in", "quantity": 1}, format="json").status_code, 404)
        self.assertEqual(self.c.get(bad).status_code, 404)

    def test_roles(self):
        staff = self.add_member(self.t, "staff@example.com", "staff")
        manager = self.add_member(self.t, "manager@example.com", "manager")
        self.log_in_as(staff)
        self.assertEqual(self.c.get(self.url).status_code, 200)                 # staff may read history
        self.assertEqual(self.move(type="in", quantity=1).status_code, 403)     # but not change stock
        self.log_in_as(manager)
        self.assertEqual(self.move(type="in", quantity=1).status_code, 201)

    def test_other_tenant_cannot_touch_stock(self):
        self.make_tenant("other")                           # now logged in as an outsider
        self.assertEqual(self.move(type="in", quantity=1).status_code, 404)
        self.assertEqual(self.c.get(self.url).status_code, 404)
        self.act_as(self.t)
        self.assertEqual(self.stock_now(), 10)

    def test_needs_login(self):
        self.log_out()
        self.assertEqual(self.move(type="in", quantity=1).status_code, 401)
        self.assertEqual(self.c.get(self.url).status_code, 401)


class AlertTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.t = self.make_tenant("acme")
        self.mart = self.make_store(self.t, "Mart", "grocery")
        self.fashion = self.make_store(self.t, "Fashion", "apparel")
        self.low_url = f"/api/tenants/{self.t}/alerts/low-stock/"
        self.exp_url = f"/api/tenants/{self.t}/alerts/expiring/"

    def grocery(self, sku, stock=10, days_from_today=None):
        attrs = {"unit": "kg", "expiry_date": "2099-01-01"}
        if days_from_today is not None:
            when = datetime.now(timezone.utc).date() + timedelta(days=days_from_today)
            attrs["expiry_date"] = when.isoformat()
        r = self.post_product(self.t, self.mart, name=sku, sku=sku, stock=stock, attributes=attrs)
        self.assertEqual(r.status_code, 201, r.content)

    # ---------- low stock ----------
    def test_low_stock_default_threshold_and_order(self):
        for sku, stock in [("a", 50), ("b", 5), ("c", 0), ("d", 6), ("e", 3)]:
            self.grocery(sku, stock=stock)
        data = self.c.get(self.low_url).json()
        self.assertEqual(data["threshold"], 5)
        self.assertEqual([p["stock"] for p in data["results"]], [0, 3, 5])      # emptiest first
        self.assertEqual(data["total"], 3)

    def test_low_stock_custom_threshold(self):
        for sku, stock in [("a", 50), ("b", 5), ("c", 0)]:
            self.grocery(sku, stock=stock)
        self.assertEqual(self.c.get(self.low_url + "?threshold=0").json()["total"], 1)
        self.assertEqual(self.c.get(self.low_url + "?threshold=100").json()["total"], 3)
        self.assertEqual(self.c.get(self.low_url + "?threshold=abc").status_code, 400)

    def test_low_stock_store_filter_covers_all_store_types(self):
        self.grocery("g1", stock=1)
        self.post_product(self.t, self.fashion, name="Kurta", sku="K1", stock=2, attributes=KURTA_OK)
        self.assertEqual(self.c.get(self.low_url).json()["total"], 2)           # both shop types
        self.assertEqual(self.c.get(self.low_url + f"?store={self.fashion}").json()["total"], 1)
        self.assertEqual(self.c.get(self.low_url + "?store=hello").status_code, 404)

    def test_stock_movement_changes_the_alert(self):
        self.grocery("g1", stock=20)
        self.assertEqual(self.c.get(self.low_url).json()["total"], 0)
        pid = self.c.get(f"/api/tenants/{self.t}/products/").json()["results"][0]["id"]
        self.c.post(f"/api/tenants/{self.t}/products/{pid}/stock/", {"type": "out", "quantity": 18}, format="json")
        self.assertEqual(self.c.get(self.low_url).json()["total"], 1)

    # ---------- expiring ----------
    def test_expiring_default_30_days_includes_already_expired(self):
        self.grocery("expired", days_from_today=-1)
        self.grocery("soon", days_from_today=10)
        self.grocery("later", days_from_today=100)
        data = self.c.get(self.exp_url).json()
        self.assertEqual([p["name"] for p in data["results"]], ["expired", "soon"])   # earliest first
        self.assertEqual(data["total"], 2)
        self.assertLess(data["today"], data["until"])

    def test_expiring_days_setting(self):
        self.grocery("expired", days_from_today=-1)
        self.grocery("soon", days_from_today=10)
        self.grocery("later", days_from_today=100)
        self.assertEqual(self.c.get(self.exp_url + "?days=0").json()["total"], 1)
        self.assertEqual(self.c.get(self.exp_url + "?days=365").json()["total"], 3)
        self.assertEqual(self.c.get(self.exp_url + "?days=abc").status_code, 400)

    def test_products_without_expiry_are_never_listed(self):
        self.post_product(self.t, self.fashion, name="Kurta", sku="K1", attributes=KURTA_OK)
        self.assertEqual(self.c.get(self.exp_url + "?days=3650").json()["total"], 0)

    def test_expiring_store_filter(self):
        self.grocery("soon", days_from_today=5)
        self.assertEqual(self.c.get(self.exp_url + f"?store={self.mart}").json()["total"], 1)
        self.assertEqual(self.c.get(self.exp_url + f"?store={self.fashion}").json()["total"], 0)

    # ---------- security ----------
    def test_alerts_never_leak_across_tenants_and_need_login(self):
        self.grocery("mine", stock=0, days_from_today=-5)
        other = self.make_tenant("other")                   # outsider, logged in
        for url in (self.low_url, self.exp_url):
            self.assertEqual(self.c.get(url).status_code, 404)                  # not a member of acme
        for name in ("low-stock", "expiring"):                                  # their own lists are empty
            self.assertEqual(self.c.get(f"/api/tenants/{other}/alerts/{name}/").json()["total"], 0, name)
        self.log_out()
        for url in (self.low_url, self.exp_url):
            self.assertEqual(self.c.get(url).status_code, 401)

    def test_staff_can_read_alerts(self):
        staff = self.add_member(self.t, "staff@example.com", "staff")
        self.log_in_as(staff)
        self.assertEqual(self.c.get(self.low_url).status_code, 200)
        self.assertEqual(self.c.get(self.exp_url).status_code, 200)


# =====================  STAGE 9: GST, sales and billing  =====================

class BillingMathTests(SimpleTestCase):
    """Pure arithmetic. No database, no login."""

    def test_gst_is_taken_out_of_the_price_not_added_on_top(self):
        from core.billing import line_amounts
        a = line_amounts(10500, 1, 5)                  # Rs 105 at 5%
        self.assertEqual((a["line_total"], a["gst"], a["taxable"]), (10500, 500, 10000))

    def test_quantity_multiplies_the_price(self):
        from core.billing import line_amounts
        a = line_amounts(8950, 2, 5)                   # 2 x Rs 89.50
        self.assertEqual((a["line_total"], a["gst"], a["taxable"]), (17900, 852, 17048))

    def test_zero_rate_means_no_tax(self):
        from core.billing import line_amounts
        a = line_amounts(5000, 3, 0)
        self.assertEqual((a["gst"], a["taxable"], a["line_total"]), (0, 15000, 15000))

    def test_cgst_and_sgst_always_add_up_to_gst(self):
        from core.billing import line_amounts
        for price in range(1, 3000, 37):
            for rate in (0, 5, 12, 18, 28):
                a = line_amounts(price, 3, rate)
                self.assertEqual(a["cgst"] + a["sgst"], a["gst"])
                self.assertEqual(a["taxable"] + a["gst"], a["line_total"])

    def test_odd_paisa_goes_to_sgst(self):
        from core.billing import line_amounts
        a = line_amounts(10000, 1, 18)                 # gst 1525 -> cgst 762, sgst 763
        self.assertEqual((a["gst"], a["cgst"], a["sgst"]), (1525, 762, 763))

    def test_rounds_to_nearest_paisa(self):
        from core.billing import gst_inside
        self.assertEqual(gst_inside(100, 5), 5)        # 4.76 -> 5
        self.assertEqual(gst_inside(0, 18), 0)

    def test_invoice_totals_add_up_the_lines(self):
        from core.billing import invoice_totals, line_amounts
        t = invoice_totals([line_amounts(8950, 2, 5), line_amounts(10500, 1, 5)])
        self.assertEqual(t, {"total": 28400, "gst_total": 1352, "taxable_total": 27048})


class GstProductTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.t = self.make_tenant("acme")
        self.store = self.make_store(self.t, "Mart", "grocery")

    def test_gst_rate_is_saved_and_defaults_to_zero(self):
        r = self.post_product(self.t, self.store, sku="A", attributes=GROCERY_OK, gst_rate=18)
        self.assertEqual((r.status_code, r.json()["gst_rate"]), (201, 18))
        r = self.post_product(self.t, self.store, sku="B", attributes=GROCERY_OK)
        self.assertEqual(r.json()["gst_rate"], 0)

    def test_only_real_gst_slabs_are_allowed(self):
        for bad in (7, -1, 100, "abc"):
            r = self.post_product(self.t, self.store, sku="X", attributes=GROCERY_OK, gst_rate=bad)
            self.assertEqual(r.status_code, 400, bad)

    def test_gst_rate_can_be_changed_and_survives_other_edits(self):
        pid = self.post_product(self.t, self.store, attributes=GROCERY_OK, gst_rate=5).json()["id"]
        url = f"/api/tenants/{self.t}/products/{pid}/"
        self.assertEqual(self.c.patch(url, {"gst_rate": 12}, format="json").json()["gst_rate"], 12)
        self.assertEqual(self.c.patch(url, {"stock": 3}, format="json").json()["gst_rate"], 12)


class SaleTestCase(ApiTestCase):
    """Shared set-up: one tenant, two shops, three products and a cashier."""

    def setUp(self):
        super().setUp()
        self.t = self.make_tenant("acme")
        self.mart = self.make_store(self.t, "Mart", "grocery")
        self.fashion = self.make_store(self.t, "Fashion", "apparel")
        self.rice = self.post_product(self.t, self.mart, name="Rice", sku="R", price="89.50", stock=10,
                                      gst_rate=5, attributes=GROCERY_OK).json()["id"]
        self.oil = self.post_product(self.t, self.mart, name="Oil", sku="O", price="105", stock=4,
                                     gst_rate=5, attributes=GROCERY_OK).json()["id"]
        self.kurta = self.post_product(self.t, self.fashion, name="Kurta", sku="K", price="799", stock=3,
                                       gst_rate=12, attributes=KURTA_OK).json()["id"]
        self.cashier = self.add_member(self.t, "cashier@example.com", "staff")
        self.manager = self.add_member(self.t, "manager@example.com", "manager")
        self.owner = self.tokens["acme@example.com"]
        self.url = f"/api/tenants/{self.t}/sales/"

    def sell(self, items=None, **extra):
        body = {"store": self.mart, "payment_method": "upi", "customer_name": "Asha",
                "items": items if items is not None else
                [{"product": self.rice, "quantity": 2}, {"product": self.oil, "quantity": 1}]}
        body.update(extra)
        return self.c.post(self.url, body, format="json")

    def stock(self, pid):
        return self.c.get(f"/api/tenants/{self.t}/products/{pid}/").json()["stock"]


class SaleTests(SaleTestCase):
    def test_a_sale_gets_correct_totals_and_an_invoice_number(self):
        self.log_in_as(self.cashier)
        r = self.sell()
        self.assertEqual(r.status_code, 201, r.content)
        sale = r.json()
        self.assertEqual(sale["invoice_no"], "INV-000001")
        self.assertEqual((sale["total"], sale["gst_total"], sale["taxable_total"]), ("284.00", "13.52", "270.48"))
        self.assertEqual(sale["status"], "completed")
        rice = sale["items"][0]
        self.assertEqual((rice["name"], rice["unit_price"], rice["quantity"], rice["line_total"]),
                         ("Rice", "89.50", 2, "179.00"))
        self.assertEqual((rice["gst"], rice["cgst"], rice["sgst"], rice["taxable"]),
                         ("8.52", "4.26", "4.26", "170.48"))

    def test_stock_goes_down_and_history_names_the_invoice(self):
        self.log_in_as(self.cashier)
        self.sell()
        self.assertEqual((self.stock(self.rice), self.stock(self.oil)), (8, 3))
        moves = list(self.db.stock_movements.find({"invoice_no": "INV-000001"}))
        self.assertEqual(len(moves), 2)
        self.assertTrue(all(m["type"] == "out" and m["reason"] == "sale" for m in moves))
        cashier = self.db.users.find_one({"email": "cashier@example.com"})
        self.assertEqual(self.db.sales.find_one({})["created_by"], cashier["_id"])

    def test_the_price_always_comes_from_the_server(self):
        self.log_in_as(self.cashier)
        r = self.sell(items=[{"product": self.rice, "quantity": 1, "price": "0.01", "unit_price": "0.01"}])
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["items"][0]["unit_price"], "89.50")
        self.assertEqual(r.json()["total"], "89.50")

    def test_invoice_keeps_the_old_price_after_the_product_changes(self):
        self.log_in_as(self.cashier)
        sale_id = self.sell().json()["id"]
        self.log_in_as(self.manager)
        self.c.patch(f"/api/tenants/{self.t}/products/{self.rice}/", {"price": "500", "name": "Gold Rice"}, format="json")
        again = self.c.get(f"{self.url}{sale_id}/").json()
        self.assertEqual(again["total"], "284.00")
        self.assertEqual(again["items"][0]["name"], "Rice")
        self.assertEqual(again["items"][0]["unit_price"], "89.50")

    def test_invoice_numbers_count_up_and_each_tenant_has_its_own(self):
        self.log_in_as(self.cashier)
        self.assertEqual(self.sell().json()["invoice_no"], "INV-000001")
        self.assertEqual(self.sell(items=[{"product": self.rice, "quantity": 1}]).json()["invoice_no"], "INV-000002")
        other = self.make_tenant("other")                         # logged in as other's owner
        shop = self.make_store(other, "Shop", "grocery")
        pid = self.post_product(other, shop, stock=5, attributes=GROCERY_OK).json()["id"]
        r = self.c.post(f"/api/tenants/{other}/sales/", {"store": shop, "payment_method": "cash",
                        "items": [{"product": pid, "quantity": 1}]}, format="json")
        self.assertEqual(r.json()["invoice_no"], "INV-000001")

    def test_not_enough_stock_changes_nothing_and_burns_no_invoice_number(self):
        self.log_in_as(self.cashier)
        r = self.sell(items=[{"product": self.rice, "quantity": 3}, {"product": self.oil, "quantity": 99}])
        self.assertEqual(r.status_code, 409)
        self.assertIn("Oil", r.json()["detail"])
        self.assertEqual((self.stock(self.rice), self.stock(self.oil)), (10, 4))      # rice was given back
        self.assertEqual(self.db.sales.count_documents({}), 0)
        self.assertEqual(self.sell().json()["invoice_no"], "INV-000001")              # no gap

    def test_can_sell_exactly_what_is_left(self):
        self.log_in_as(self.cashier)
        self.assertEqual(self.sell(items=[{"product": self.oil, "quantity": 4}]).status_code, 201)
        self.assertEqual(self.stock(self.oil), 0)
        self.assertEqual(self.sell(items=[{"product": self.oil, "quantity": 1}]).status_code, 409)

    def test_cannot_sell_a_product_from_another_shop_or_tenant(self):
        self.log_in_as(self.cashier)
        self.assertEqual(self.sell(items=[{"product": self.kurta, "quantity": 1}]).status_code, 400)  # kurta is in Fashion
        self.assertEqual(self.stock(self.kurta), 3)
        self.assertEqual(self.sell(items=[{"product": "hello", "quantity": 1}]).status_code, 400)
        self.assertEqual(self.sell(items=[{"product": "6b128385830e981275616010", "quantity": 1}]).status_code, 400)
        other = self.make_tenant("other")
        theirs = self.make_store(other, "Shop", "grocery")
        self.act_as(self.t)
        self.assertEqual(self.sell(store=theirs).status_code, 400)                    # not our shop
        self.assertEqual(self.sell(store="hello").status_code, 400)

    def test_bad_requests_are_rejected_and_touch_nothing(self):
        self.log_in_as(self.cashier)
        bad = [
            {"items": []},
            {"items": [{"product": self.rice, "quantity": 0}]},
            {"items": [{"product": self.rice, "quantity": -2}]},
            {"items": [{"product": self.rice, "quantity": "x"}]},
            {"items": [{"product": self.rice, "quantity": 1}, {"product": self.rice, "quantity": 2}]},
            {"payment_method": "bitcoin"},
        ]
        for change in bad:
            self.assertEqual(self.sell(**change).status_code, 400, change)
        self.assertEqual(self.c.post(self.url, {}, format="json").status_code, 400)
        self.assertEqual((self.stock(self.rice), self.stock(self.oil)), (10, 4))
        self.assertEqual(self.db.sales.count_documents({}), 0)

    def test_old_products_without_a_gst_rate_are_treated_as_zero_percent(self):
        from bson import ObjectId
        self.db.products.update_one({"_id": ObjectId(self.oil)}, {"$unset": {"gst_rate": ""}})
        self.log_in_as(self.cashier)
        r = self.sell(items=[{"product": self.oil, "quantity": 1}])
        self.assertEqual((r.status_code, r.json()["gst_total"], r.json()["total"]), (201, "0.00", "105.00"))

    def test_sales_in_the_apparel_shop_use_its_own_gst_rate(self):
        self.log_in_as(self.cashier)
        r = self.sell(store=self.fashion, items=[{"product": self.kurta, "quantity": 1}])
        self.assertEqual((r.json()["total"], r.json()["gst_total"], r.json()["taxable_total"]),
                         ("799.00", "85.61", "713.39"))

    def test_roles(self):
        self.log_in_as(self.cashier)
        self.assertEqual(self.sell().status_code, 201)                                 # cashier may sell
        self.assertEqual(self.post_product(self.t, self.mart, sku="NEW", attributes=GROCERY_OK).status_code, 403)
        self.assertEqual(self.c.get(self.url).status_code, 200)                        # and read bills
        self.log_in_as(self.manager)
        self.assertEqual(self.sell(items=[{"product": self.rice, "quantity": 1}]).status_code, 201)

    def test_outsiders_and_anonymous_visitors_are_blocked(self):
        self.log_in_as(self.cashier)
        sale_id = self.sell().json()["id"]
        self.make_tenant("other")                                                      # outsider
        self.assertEqual(self.c.get(self.url).status_code, 404)
        self.assertEqual(self.c.get(f"{self.url}{sale_id}/").status_code, 404)
        self.assertEqual(self.sell().status_code, 404)
        self.log_out()
        self.assertEqual(self.c.get(self.url).status_code, 401)
        self.assertEqual(self.sell().status_code, 401)
        self.assertEqual(self.c.get(f"{self.url}{sale_id}/").status_code, 401)

    def test_other_tenants_cannot_see_these_sales(self):
        self.log_in_as(self.cashier)
        self.sell()
        other = self.make_tenant("other")
        self.assertEqual(self.c.get(f"/api/tenants/{other}/sales/").json()["total"], 0)
        self.assertEqual(self.c.get(f"/api/tenants/{other}/sales/hello/").status_code, 404)

    def test_list_is_newest_first_paged_and_filterable(self):
        self.log_in_as(self.cashier)
        self.sell(items=[{"product": self.rice, "quantity": 1}])
        self.sell(items=[{"product": self.rice, "quantity": 2}])
        self.sell(store=self.fashion, items=[{"product": self.kurta, "quantity": 1}])
        data = self.c.get(self.url).json()
        self.assertEqual(data["total"], 3)
        self.assertEqual([s["invoice_no"] for s in data["results"]], ["INV-000003", "INV-000002", "INV-000001"])
        self.assertEqual(len(self.c.get(self.url + "?limit=2").json()["results"]), 2)
        self.assertEqual(self.c.get(self.url + "?limit=2&offset=2").json()["results"][0]["invoice_no"], "INV-000001")
        self.assertEqual(self.c.get(self.url + f"?store={self.fashion}").json()["total"], 1)
        self.assertEqual(self.c.get(self.url + "?store=hello").status_code, 404)

    def test_one_invoice_can_be_fetched_by_id(self):
        self.log_in_as(self.cashier)
        sale_id = self.sell().json()["id"]
        r = self.c.get(f"{self.url}{sale_id}/")
        self.assertEqual((r.status_code, r.json()["invoice_no"]), (200, "INV-000001"))
        self.assertEqual(self.c.get(f"{self.url}hello/").status_code, 404)


class CancelSaleTests(SaleTestCase):
    def setUp(self):
        super().setUp()
        self.log_in_as(self.cashier)
        self.sale_id = self.sell().json()["id"]
        self.cancel_url = f"{self.url}{self.sale_id}/cancel/"

    def test_manager_can_cancel_and_stock_comes_back(self):
        self.assertEqual((self.stock(self.rice), self.stock(self.oil)), (8, 3))
        self.log_in_as(self.manager)
        r = self.c.post(self.cancel_url, {"reason": "customer returned it"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["status"], r.json()["cancel_reason"]), ("cancelled", "customer returned it"))
        self.assertIsNotNone(r.json()["cancelled_at"])
        self.assertEqual((self.stock(self.rice), self.stock(self.oil)), (10, 4))

    def test_cancelling_is_recorded_in_the_stock_history(self):
        self.log_in_as(self.manager)
        self.c.post(self.cancel_url, {}, format="json")
        ins = list(self.db.stock_movements.find({"type": "in", "invoice_no": "INV-000001"}))
        self.assertEqual(len(ins), 2)
        self.assertTrue(all(m["reason"] == "cancelled INV-000001" for m in ins))

    def test_a_sale_can_only_be_cancelled_once(self):
        self.log_in_as(self.manager)
        self.assertEqual(self.c.post(self.cancel_url, {}, format="json").status_code, 200)
        self.assertEqual(self.c.post(self.cancel_url, {}, format="json").status_code, 409)
        self.assertEqual((self.stock(self.rice), self.stock(self.oil)), (10, 4))      # not restored twice

    def test_cashiers_cannot_cancel(self):
        self.assertEqual(self.c.post(self.cancel_url, {}, format="json").status_code, 403)       # still the cashier
        self.assertEqual((self.stock(self.rice), self.stock(self.oil)), (8, 3))
        self.assertEqual(self.c.get(f"{self.url}{self.sale_id}/").json()["status"], "completed")

    def test_outsiders_and_anonymous_visitors_cannot_cancel(self):
        self.make_tenant("other")
        self.assertEqual(self.c.post(self.cancel_url, {}, format="json").status_code, 404)
        self.log_out()
        self.assertEqual(self.c.post(self.cancel_url, {}, format="json").status_code, 401)
        self.log_in_as(self.owner)                                                    # nothing changed meanwhile
        self.assertEqual(self.c.get(f"{self.url}{self.sale_id}/").json()["status"], "completed")
        self.assertEqual((self.stock(self.rice), self.stock(self.oil)), (8, 3))

    def test_the_cancelled_invoice_stays_and_numbering_continues(self):
        self.log_in_as(self.manager)
        self.c.post(self.cancel_url, {}, format="json")
        self.assertEqual(self.sell(items=[{"product": self.rice, "quantity": 1}]).json()["invoice_no"], "INV-000002")
        self.assertEqual(self.db.sales.count_documents({}), 2)
        self.assertEqual(self.c.get(self.url + "?status=cancelled").json()["total"], 1)
        self.assertEqual(self.c.get(self.url + "?status=completed").json()["total"], 1)

    def test_cancelling_one_sale_leaves_other_sales_alone(self):
        self.log_in_as(self.manager)
        second = self.sell(items=[{"product": self.rice, "quantity": 1}]).json()["id"]
        self.c.post(self.cancel_url, {}, format="json")
        self.assertEqual(self.c.get(f"{self.url}{second}/").json()["status"], "completed")
        self.assertEqual(self.stock(self.rice), 9)                                     # 10 - 1 (second sale)

    def test_cancel_still_works_if_a_product_was_deleted_meanwhile(self):
        self.log_in_as(self.owner)
        self.c.delete(f"/api/tenants/{self.t}/products/{self.oil}/")
        r = self.c.post(self.cancel_url, {}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.stock(self.rice), 10)

    def test_unknown_sale_is_404(self):
        self.log_in_as(self.manager)
        self.assertEqual(self.c.post(f"{self.url}hello/cancel/", {}, format="json").status_code, 404)
        

class SaleDateTests(SaleTestCase):
    def test_new_sales_get_a_sale_date(self):
        self.log_in_as(self.cashier)
        self.sell()
        sale = self.db.sales.find_one({})
        datetime.strptime(sale["sale_date"], "%Y-%m-%d")        # raises if it is not a plain date

    def test_a_late_night_sale_lands_on_the_indian_day(self):
        utc = datetime(2026, 12, 3, 19, 30, tzinfo=timezone.utc)   # 1:00 am on 4 Dec in India
        self.assertEqual(utc.astimezone(IST).date().isoformat(), "2026-12-04")


class ReportTests(SaleTestCase):
    def sell_on(self, day, **kwargs):
        """Make a sale as the cashier, then pretend it happened on `day`."""
        self.log_in_as(self.cashier)
        r = self.sell(**kwargs)
        self.assertEqual(r.status_code, 201, r.content)
        self.db.sales.update_one({"_id": ObjectId(r.json()["id"])}, {"$set": {"sale_date": day}})
        return r.json()["id"]

    def setUp(self):
        super().setUp()
        # 1 Dec: rice x2 + oil x1, UPI = 284.00
        self.sell_on("2026-12-01")
        # 3 Dec: rice x1, cash = 89.50 and kurta x1, card = 799.00
        self.sell_on("2026-12-03", items=[{"product": self.rice, "quantity": 1}], payment_method="cash")
        self.sell_on("2026-12-03", store=self.fashion, payment_method="card",
                     items=[{"product": self.kurta, "quantity": 1}])
        # 2 Dec: oil x1 = 105.00, then cancelled
        cancelled = self.sell_on("2026-12-02", items=[{"product": self.oil, "quantity": 1}])
        self.log_in_as(self.manager)
        self.c.post(f"{self.url}{cancelled}/cancel/", {}, format="json")
        # 15 Nov: outside the range we ask for
        self.sell_on("2026-11-15", items=[{"product": self.rice, "quantity": 1}])

        self.log_in_as(self.manager)
        self.base = f"/api/tenants/{self.t}/reports/"
        self.range = "?from=2026-12-01&to=2026-12-31"

    # ---- sales summary ------------------------------------------------
    def test_sales_summary(self):
        r = self.c.get(self.base + "sales-summary/" + self.range)
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(
            (d["sales_count"], d["total"], d["taxable_total"], d["gst_total"], d["average_bill"], d["cancelled_count"]),
            (3, "1172.50", "1069.11", "103.39", "390.83", 1),
        )
        self.assertEqual(d["by_payment_method"], [
            {"method": "card", "count": 1, "total": "799.00"},
            {"method": "cash", "count": 1, "total": "89.50"},
            {"method": "upi", "count": 1, "total": "284.00"},
        ])

    def test_summary_can_be_limited_to_one_store(self):
        d = self.c.get(self.base + "sales-summary/" + self.range + f"&store={self.fashion}").json()
        self.assertEqual((d["sales_count"], d["total"]), (1, "799.00"))

    def test_unknown_store_is_404(self):
        r = self.c.get(self.base + "sales-summary/" + self.range + "&store=hello")
        self.assertEqual(r.status_code, 404)

    def test_an_empty_range_gives_zeros(self):
        d = self.c.get(self.base + "sales-summary/?from=2025-01-01&to=2025-01-31").json()
        self.assertEqual((d["sales_count"], d["total"], d["average_bill"], d["by_payment_method"]),
                         (0, "0.00", "0.00", []))

    def test_bad_dates_are_rejected(self):
        for q in ("?from=hello", "?from=2026-12-05&to=2026-12-01", "?from=2024-01-01&to=2026-12-31"):
            r = self.c.get(self.base + "sales-summary/" + q)
            self.assertEqual(r.status_code, 400, q)

    # ---- daily sales --------------------------------------------------
    def test_daily_sales_lists_every_day_even_empty_ones(self):
        d = self.c.get(self.base + "daily-sales/?from=2026-12-01&to=2026-12-04").json()
        self.assertEqual(
            [(x["date"], x["sales_count"], x["total"], x["gst_total"]) for x in d["days"]],
            [("2026-12-01", 1, "284.00", "13.52"),
             ("2026-12-02", 0, "0.00", "0.00"),          # only a cancelled sale: not counted
             ("2026-12-03", 2, "888.50", "89.87"),
             ("2026-12-04", 0, "0.00", "0.00")],
        )

    def test_daily_sales_covers_the_whole_month(self):
        self.assertEqual(len(self.c.get(self.base + "daily-sales/" + self.range).json()["days"]), 31)

    # ---- top products -------------------------------------------------
    def test_top_products_by_revenue(self):
        d = self.c.get(self.base + "top-products/" + self.range).json()
        self.assertEqual(
            [(p["name"], p["quantity_sold"], p["revenue"]) for p in d["results"]],
            [("Kurta", 1, "799.00"), ("Rice", 3, "268.50"), ("Oil", 1, "105.00")],
        )

    def test_top_products_by_quantity_and_limit(self):
        d = self.c.get(self.base + "top-products/" + self.range + "&sort=quantity&limit=1").json()
        self.assertEqual([(p["name"], p["quantity_sold"]) for p in d["results"]], [("Rice", 3)])

    def test_top_products_rejects_a_bad_sort_or_limit(self):
        self.assertEqual(self.c.get(self.base + "top-products/?sort=colour").status_code, 400)
        self.assertEqual(self.c.get(self.base + "top-products/?limit=abc").status_code, 400)

    # ---- GST ----------------------------------------------------------
    def test_gst_summary_per_slab(self):
        d = self.c.get(self.base + "gst-summary/" + self.range).json()
        self.assertEqual(d["slabs"], [
            {"gst_rate": 5, "taxable": "355.72", "cgst": "8.89", "sgst": "8.89", "gst": "17.78", "total": "373.50"},
            {"gst_rate": 12, "taxable": "713.39", "cgst": "42.80", "sgst": "42.81", "gst": "85.61", "total": "799.00"},
        ])
        self.assertEqual(d["totals"],
                         {"taxable": "1069.11", "cgst": "51.69", "sgst": "51.70", "gst": "103.39", "total": "1172.50"})

    def test_gst_totals_match_the_sales_summary(self):
        gst = self.c.get(self.base + "gst-summary/" + self.range).json()["totals"]
        summary = self.c.get(self.base + "sales-summary/" + self.range).json()
        self.assertEqual((gst["gst"], gst["taxable"], gst["total"]),
                         (summary["gst_total"], summary["taxable_total"], summary["total"]))

    # ---- who may read reports ----------------------------------------
    def test_only_managers_and_owners_can_read_reports(self):
        for name in ("sales-summary", "daily-sales", "top-products", "gst-summary"):
            url = self.base + name + "/" + self.range
            self.log_in_as(self.cashier)
            self.assertEqual(self.c.get(url).status_code, 403, name)
            self.log_in_as(self.owner)
            self.assertEqual(self.c.get(url).status_code, 200, name)
            self.log_in_as(self.manager)
            self.assertEqual(self.c.get(url).status_code, 200, name)
            self.log_out()
            self.assertEqual(self.c.get(url).status_code, 401, name)

    def test_another_tenants_owner_gets_404(self):
        self.make_tenant("other")                        # now logged in as other's owner
        for name in ("sales-summary", "daily-sales", "top-products", "gst-summary"):
            self.assertEqual(self.c.get(self.base + name + "/").status_code, 404, name)