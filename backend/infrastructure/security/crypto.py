import asyncio
import secrets
import hashlib
import hmac
import base64
import struct
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any
import jwt
import bcrypt
from backend.core.config import settings

def generate_secure_otp(length: int = 6) -> str:
    """Generate a cryptographically secure numeric OTP."""
    digits = "0123456789"
    return "".join(secrets.choice(digits) for _ in range(length))

def hash_secret(secret: str) -> str:
    """Hash a secret string (token or OTP) using SHA-256 for secure DB lookup."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()

def create_jwt_token(
    user_id: Optional[str] = None,
    role: Optional[str] = None,
    session_id: Optional[str] = None,
    token_type: str = "access",
    expires_delta: Optional[timedelta] = None,
    payload: Optional[Dict[str, Any]] = None
) -> str:
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        if token_type == "refresh":
            expire = now + timedelta(days=7)
        else:
            expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    if payload:
        user_id = payload.get("sub", user_id or str(uuid.uuid4()))
        role = payload.get("role", role or "customer")
        session_id = payload.get("session_id", session_id or str(uuid.uuid4()))
        token_type = payload.get("token_type", token_type)
    else:
        user_id = user_id or str(uuid.uuid4())
        role = role or "customer"
        session_id = session_id or str(uuid.uuid4())
    
    token_payload: Dict[str, Any] = {
        "sub": user_id,
        "role": role,
        "session_id": session_id,
        "token_type": token_type,
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "iss": "vaisentra-mobility",
        "aud": "vaisentra-mobility-clients"
    }
    encoded_jwt = jwt.encode(token_payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt

def decode_jwt_token(token: str) -> Dict[str, Any]:
    return jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=[settings.ALGORITHM],
        issuer=["vaisentra-mobility", "luxury-ride-platform"],
        audience=["vaisentra-mobility-clients", "luxury-ride-clients"]
    )

def verify_hmac_signature(payload_bytes: bytes, signature: str, secret: str) -> bool:
    """Verify HMAC SHA-256 webhook signature in constant time."""
    if not (signature and secret):
        return False
    expected = hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.lower(), signature.lower())

def verify_otp_constant_time(provided_otp: str, actual_otp: str) -> bool:
    """Compare two OTP strings in constant time to prevent timing attacks."""
    return hmac.compare_digest(provided_otp, actual_otp)

MINIMUM_PASSWORD_LENGTH = 12

# Constant-time dummy bcrypt hash (cost 12) used to eliminate user enumeration timing side channels
DUMMY_PASSWORD_HASH = "$2b$12$ArQd/oLmiMPm5nrSGu1wj.Ux4R0YttQbS4nkw7xmE8ylDdsfrLZaa"

def validate_password_strength(password: str) -> None:
    """
    Validate that password meets platform security requirements:
    - Minimum length of 12 characters.
    - Non-empty and not composed solely of whitespace.
    """
    if not password or len(password.strip()) < MINIMUM_PASSWORD_LENGTH:
        raise ValueError(f"Password must contain at least {MINIMUM_PASSWORD_LENGTH} characters.")

def hash_password(password: str) -> str:
    """Hash password using bcrypt."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")

async def hash_password_async(password: str) -> str:
    """Hash password using bcrypt in a worker thread to avoid blocking the event loop."""
    return await asyncio.to_thread(hash_password, password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify password against bcrypt hash in constant time."""
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except Exception:
        return False

async def verify_password_async(plain_password: str, hashed_password: str) -> bool:
    """Verify password against bcrypt hash in a worker thread to avoid blocking the event loop."""
    return await asyncio.to_thread(verify_password, plain_password, hashed_password)

PIN_PBKDF2_ITERATIONS = 100_000

def hash_pin(pin: str) -> str:
    """Hash 4-digit security PIN using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PIN_PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PIN_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"

def verify_pin(pin: str, hashed_pin: str) -> bool:
    """Verify 4-digit PIN against PBKDF2-SHA256 or legacy SHA-256 hash in constant time."""
    if not pin or not hashed_pin:
        return False
    if hashed_pin.startswith("pbkdf2_sha256$"):
        try:
            scheme, iter_str, salt_hex, digest_hex = hashed_pin.split("$", 3)
            iterations = int(iter_str)
            if scheme != "pbkdf2_sha256" or iterations <= 0:
                return False
            salt = bytes.fromhex(salt_hex)
            expected_digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, iterations).hex()
            return hmac.compare_digest(expected_digest, digest_hex)
        except Exception:
            return False
    legacy_hash = hashlib.sha256(f"pin_salt_{pin}_{settings.SECRET_KEY[:8]}".encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy_hash, hashed_pin)

def generate_mfa_secret() -> str:
    """Generate a base32 MFA secret for TOTP authenticators."""
    import base64
    random_bytes = secrets.token_bytes(20)
    return base64.b32encode(random_bytes).decode("utf-8").replace("=", "")


def verify_totp(secret: str, code: str, at_time: Optional[float] = None, window: int = 1) -> bool:
    """Verify RFC 6238 six-digit TOTP with a small clock-skew window."""
    if not secret or len(code) != 6 or not code.isdigit():
        return False
    try:
        padded = secret.upper() + "=" * ((8 - len(secret) % 8) % 8)
        key = base64.b32decode(padded, casefold=True)
        counter = int((at_time if at_time is not None else time.time()) // 30)
        for offset in range(-window, window + 1):
            digest = hmac.new(key, struct.pack(">Q", counter + offset), hashlib.sha1).digest()
            index = digest[-1] & 0x0F
            value = struct.unpack(">I", digest[index:index + 4])[0] & 0x7FFFFFFF
            expected = f"{value % 1_000_000:06d}"
            if hmac.compare_digest(expected, code):
                return True
    except Exception:
        return False
    return False
