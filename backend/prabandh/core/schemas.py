
import re
from datetime import date

FIELD_TYPES = {"text", "number", "integer", "boolean", "date", "choice", "multi_choice"}

# lowercase letters, digits, underscore. This also keeps '$' and '.' out of
# field names, which MongoDB treats as special characters.
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def validate_schema_definition(fields):
    """Check a field list. Returns a list of error messages (empty = fine)."""
    errors, seen = [], set()
    if not isinstance(fields, list) or not fields:
        return ["fields must be a non-empty list."]
    
    for i, f in enumerate(fields):
        where = f"fields[{i}]"
        if not isinstance(f, dict):
            errors.append(f"{where}: must be an object.")
            continue

        key, ftype = f.get("key"), f.get("type")

        if not isinstance(key, str) or not KEY_RE.match(key):
            errors.append(f"{where}.key: use lowercase letters, digits, underscore (start with a letter).")
        elif key in seen:
            errors.append(f"{where}.key: '{key}' is duplicated.")
        else:
            seen.add(key)

        if ftype not in FIELD_TYPES:
            errors.append(f"{where}.type: must be one of {sorted(FIELD_TYPES)}.")

        if ftype in ("choice", "multi_choice"):
            opts = f.get("options")
            if not isinstance(opts, list) or not opts or not all(isinstance(o, str) and o for o in opts):
                errors.append(f"{where}.options: provide a non-empty list of strings.")
    return errors


def normalize_schema(fields):
    """Keep only the keys we know, so junk can't sneak into the database."""
    out = []
    for f in fields:
        item = {
            "key": f["key"],
            "label": f.get("label") or f["key"].replace("_", " ").title(),
            "type": f["type"],
            "required": bool(f.get("required", False)),
        }
        if f["type"] in ("choice", "multi_choice"):
            item["options"] = list(f["options"])
        out.append(item)
    return out

def _coerce(field, value):
    """Check ONE value against ONE field. Return it cleaned, or raise ValueError."""
    t = field["type"]
    if t == "text":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be non-empty text.")
        if len(value) > 200:
            raise ValueError("must be at most 200 characters.")
        return value.strip()
    if t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("must be a whole number.")
        return value
    if t == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("must be a number.")
        return value
    if t == "boolean":
        if not isinstance(value, bool):
            raise ValueError("must be true or false.")
        return value
    if t == "date":
        try:
            if not isinstance(value, str):
                raise ValueError
            return date.fromisoformat(value).isoformat()
        except ValueError:
            raise ValueError("must be a date like 2026-12-31.") from None
    if t == "choice":
        if value not in field["options"]:
            raise ValueError(f"must be one of {field['options']}.")
        return value
    if t == "multi_choice":
        if not isinstance(value, list) or not all(v in field["options"] for v in value):
            raise ValueError(f"must be a list with values from {field['options']}.")
        return list(dict.fromkeys(value))
    raise ValueError("unsupported field type.")


def validate_attributes(fields, attrs):
    """
    Check a product's attributes against its store type's fields.
    Returns (clean, errors). If errors is empty, everything is fine.
    """
    if not isinstance(attrs, dict):
        return {}, {"attributes": ["must be an object."]}

    by_key = {f["key"]: f for f in fields}
    clean, errors = {}, {}

    # 1) things the user sent that this store type does not allow
    for key in attrs:
        if key not in by_key:
            errors[key] = ["Unknown attribute for this store type."]

    # 2) things this store type defines: required? valid?
    for key, field in by_key.items():
        value = attrs.get(key)
        if value is None:
            if field.get("required"):
                errors[key] = ["This field is required."]
            continue
        try:
            clean[key] = _coerce(field, value)
        except ValueError as e:
            errors[key] = [str(e)]

    return clean, errors

def coerce_query_value(field, raw):
    # Turn text from the address bar into the right type.
    t = field["type"]
    if t == "boolean":
        if raw.lower() in ("true", "1"):
            return True
        if raw.lower() in ("false","0"):
            return False
        raise ValueError("use true or false,")
    if  t == "integer":
        return int(raw)
    if t == "number":
        return float(raw)
    if t == "multi_choice":
        return raw
    return _coerce(field, raw)
