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