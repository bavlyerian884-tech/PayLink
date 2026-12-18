import base64
import hashlib
import hmac
import json
import os
import time


def _secret() -> bytes:
    value = os.getenv("PAYLINK_JWT_SECRET")
    if not value or len(value) < 32:
        raise RuntimeError("PAYLINK_JWT_SECRET must be configured with at least 32 characters")
    return value.encode()


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"pbkdf2_sha256$310000${base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(digest).decode()}"


def verify_password(password: str, encoded: str | None) -> bool:
    if not encoded: return False
    try:
        scheme, rounds, salt, expected = encoded.split("$")
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.urlsafe_b64decode(salt), int(rounds))
        return scheme == "pbkdf2_sha256" and hmac.compare_digest(actual, base64.urlsafe_b64decode(expected))
    except (ValueError, TypeError): return False


def create_token(user_id: str) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"sub": user_id, "exp": int(time.time()) + 3600}).encode()).decode().rstrip("=")
    signature = base64.urlsafe_b64encode(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return payload + "." + signature


def decode_token(token: str) -> str:
    try:
        payload, signature = token.split(".")
        expected = base64.urlsafe_b64encode(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest()).decode().rstrip("=")
        if not hmac.compare_digest(signature, expected): raise ValueError()
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if int(data["exp"]) < time.time(): raise ValueError()
        return data["sub"]
    except Exception as exc: raise ValueError("invalid token") from exc


def verify_webhook_signature(raw_body: bytes, supplied_signature: str | None) -> bool:
    """Verify TopUpNet's SHA-256 HMAC over the exact raw callback body."""
    secret = os.getenv("TOPUPNET_CALLBACK_SECRET")
    if not secret or len(secret.encode("utf-8")) < 32 or not supplied_signature:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied_signature, expected)
