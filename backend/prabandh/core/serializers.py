from rest_framework import serializers

from .schemas import validate_schema_definition


class TenantSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    slug = serializers.SlugField(max_length=50)


class StoreTypeSerializer(serializers.Serializer):
    key = serializers.RegexField(r"^[a-z][a-z0-9_]{1,29}$")
    label = serializers.CharField(max_length=80)
    fields = serializers.ListField(child=serializers.DictField())
    
    def validate_fields(self, value):
        errors = validate_schema_definition(value)
        if errors:
            raise serializers.ValidationError(errors)
        return value

class StoreSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    store_type = serializers.CharField(max_length=30)
    city = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    address = serializers.CharField(max_length=250, required=False, allow_blank=True, default="")

    
class ProductSerializer(serializers.Serializer):
    store = serializers.CharField()
    name = serializers.CharField(max_length=160)
    sku = serializers.CharField(max_length=60)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0)
    stock = serializers.IntegerField(min_value=0, default=0)
    gst_rate = serializers.ChoiceField(choices=[0, 5, 12, 18, 28], default=0)
    attributes = serializers.DictField(default=dict)
    

class RegisterSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    email =serializers.EmailField()
    password=serializers.CharField(min_length=8, max_length=128, write_only=True)
    
class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(min_length=8, max_length=128, write_only=True)
    

class StockMovementsSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=["in", "out", "adjust"])
    quantity = serializers.IntegerField(min_value=0)
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    
    def validate(self, data):
        if data["type"] in ("in", "out") and data["quantity"] < 1:
            raise serializers.ValidationError({"quantity": ["Must be at least 1 for in/out"]})
        return data
    
class SaleItemSerializer(serializers.Serializer):
    product = serializers.CharField()
    quantity = serializers.IntegerField(min_value=1, max_value=100000)
    
class SaleSerializer(serializers.Serializer):
    store = serializers.CharField()
    items = SaleItemSerializer(many=True, allow_empty=False)
    payment_method = serializers.ChoiceField(choices=["cash", "upi", "card"])
    customer_name = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    
    def validate_items(self, items):
        seen = set()
        for item in items:
            if item["product"] in seen:
                raise serializers.ValidationError("Each product can appear only once. Add up the quantities instead.")
            seen.add(item["product"])
        return items
    

class SaleCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")