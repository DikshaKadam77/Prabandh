from datetime import datetime, timedelta, timezone

from django.utils.timezone import now

import jwt
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password

TOKEN_HOURS = 12

def hash_password(plain):
    return make_password(plain)

def verify_password(plain, hashed):
    return check_password(plain, hashed)

def make_token(user_id):
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(hours=TOKEN_HOURS),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")

def decode_token(token):
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return None