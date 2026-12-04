from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import BasePermission

from . import mongo

ROLE_LEVEL = {"staff": 1, "manager": 2, "owner": 3}

ROLE_NEEDED = {
    "GET": "staff", "HEAD": "staff", "OPTIONS": "staff",
    "POST": "manager", "PUT": "manager", "PATCH": "manager",
    "DELETE": "owner",
}

class IsLoggedIn(BasePermission):
    """For URLs that are not inside one tenant (like the tenant list)."""
    
    def has_permission(self, request, view):
        return request.user is not None
    
class TenantRolePermission(BasePermission):
    """For every URL that has <slug> in it."""
    
    def has_permission(self, request, view):
        if request.user is None:
            return False
        
        db = mongo.get_db()
        tenant = db.tenants.find_one({"slug": view.kwargs["slug"]})
        if tenant is None:
            raise NotFound("Tenant not found.")
        
        membership = db.memberships.find_one(
            {"user_id": request.user["_id"], "tenant_id": tenant["_id"]}
        )
        if membership is None:
            raise NotFound("Tenant not found.")
        
        
        needed = getattr(view, "role_needed", {}).get(request.method) or ROLE_NEEDED.get(request.method, "owner")
        if ROLE_LEVEL[membership["role"]] < ROLE_LEVEL[needed]:
            raise PermissionDenied("Your role cannot do this.")
        return True