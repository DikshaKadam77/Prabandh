from datetime import datetime, timezone

from django.core.management.base import BaseCommand

from core import mongo
from core.schemas import validate_schema_definition
from core.seed_data import BUILTIN_STORE_TYPES


class Command(BaseCommand):
    help = "Create MongoDB indexes and load built-in store types (safe to run repeatedly)."

    def handle(self, *args, **options):
        db = mongo.get_db()
        mongo.ensure_indexes(db)
        self.stdout.write("Indexes ready.")

        for t in BUILTIN_STORE_TYPES:
            assert not validate_schema_definition(t["fields"]), t["key"]
            db.store_types.update_one(
                {"tenant_id": None, "key": t["key"]},                 # find it...
                {
                    "$set": {"label": t["label"], "fields": t["fields"]},
                    "$setOnInsert": {"created_at": datetime.now(timezone.utc)},
                },
                upsert=True,                                          # ...or create it
            )
            self.stdout.write(f"  store type: {t['key']}")

        self.stdout.write(self.style.SUCCESS("MongoDB initialised."))