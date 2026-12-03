from bson import ObjectId
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from . import mongo
from .auth import decode_token

class JWTAuthentication(BaseAuthentication):
    def authenticate(self, request):
        header = request.headers.get("Authorization", "")
        if not header:
            return None
        
        parts = header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise AuthenticationFailed("Use the header: Authorization: Bearer <token>")
        
        payload = decode_token(parts[1])
        if payload is None:
            raise AuthenticationFailed("Token is invalid or expired.")

        user = mongo.get_db().users.find_one({"_id": ObjectId(payload["sub"])})
        if user is None:
            raise AuthenticationFailed("This user no longer exists.")
        return (user, parts[1])

    def authenticate_header(self, request):
        return "Bearer"