"""Built-in store types that every tenant can use."""

BUILTIN_STORE_TYPES = [
    {
        "key": "grocery",
        "label": "Grocery / Kirana",
        "fields": [
            {"key": "unit", "label": "Unit", "type": "choice", "required": True,
            "options": ["kg", "g", "l", "ml", "piece", "pack"]},
            {"key": "expiry_date", "label": "Expiry date", "type": "date", "required": True},
            {"key": "is_refrigerated", "label": "Needs refrigeration", "type": "boolean", "required": False},
            {"key": "is_vegetarian", "label": "Vegetarian", "type": "boolean", "required": False},
            {"key": "brand", "label": "Brand", "type": "text", "required": False},
        ],
    },
    {
        "key": "apparel",
        "label": "Apparel / Clothing",
        "fields": [
            {"key": "size", "label": "Size", "type": "choice", "required": True,
            "options": ["XS", "S", "M", "L", "XL", "XXL"]},
            {"key": "color", "label": "Color", "type": "text", "required": True},
            {"key": "fabric", "label": "Fabric", "type": "text", "required": True},
            {"key": "sleeve_type", "label": "Sleeve type", "type": "choice", "required": False,
            "options": ["sleeveless", "half", "three_quarter", "full"]},
            {"key": "chest_inches", "label": "Chest (inches)", "type": "number", "required": False},
            {"key": "gender", "label": "Gender", "type": "choice", "required": False,
            "options": ["men", "women", "unisex", "kids"]},
        ],
    },
    {
        "key": "electronics",
        "label": "Electronics",
        "fields": [
            {"key": "brand", "label": "Brand", "type": "text", "required": True},
            {"key": "model_number", "label": "Model number", "type": "text", "required": True},
            {"key": "warranty_months", "label": "Warranty (months)", "type": "integer", "required": False},
            {"key": "has_gst_invoice", "label": "GST invoice available", "type": "boolean", "required": False},
        ],
    },
]