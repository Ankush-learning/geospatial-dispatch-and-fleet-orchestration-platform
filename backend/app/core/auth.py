import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from typing import Optional, Dict, Any, Callable

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHashError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from app.core.config import settings

logger = logging.getLogger(__name__)

# Argon2id (OWASP recommended baseline parameters)
_argon2_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

# Ephemeral dev secret generated at process startup if IERS_JWT_SECRET is omitted in development
_EPHEMERAL_DEV_SECRET = secrets.token_urlsafe(48)

security = HTTPBearer(auto_error=False)

ALLOWED_ROLES = frozenset({"CITIZEN", "DISPATCHER", "HOSPITAL_STAFF", "AMBULANCE_OPERATOR"})


def _get_jwt_secret() -> str:
    env_secret = os.getenv("IERS_JWT_SECRET") or settings.IERS_JWT_SECRET
    if env_secret:
        if settings.ENVIRONMENT.lower() in ("production", "staging") and len(env_secret) < 32:
            raise RuntimeError("IERS_JWT_SECRET must be at least 32 characters in staging/production")
        return env_secret

    if settings.ENVIRONMENT.lower() in ("production", "staging"):
        raise RuntimeError("IERS_JWT_SECRET must be explicitly set in staging/production environments")

    logger.warning("IERS_JWT_SECRET not configured; using ephemeral development signing key.")
    return _EPHEMERAL_DEV_SECRET


def validate_password_policy(password: str) -> None:
    """Enforce minimum password strength: length >= MIN_PASSWORD_LENGTH, contains letter and digit."""
    min_len = settings.MIN_PASSWORD_LENGTH
    if not isinstance(password, str) or len(password) < min_len:
        raise ValueError(f"Password must be at least {min_len} characters long")
    if len(password) > 128:
        raise ValueError("Password must not exceed 128 characters")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise ValueError("Password must contain at least one letter and one digit")


def hash_password(password: str) -> str:
    """Hash passwords with Argon2id."""
    return _argon2_hasher.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    """
    Verify password against Argon2id hashes, with backwards-compatible verification
    for legacy pbkdf2_sha256 hashes already stored in existing databases.
    """
    if not password or not stored_hash:
        return False

    if stored_hash.startswith("$argon2"):
        try:
            return _argon2_hasher.verify(stored_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    # Legacy PBKDF2-SHA256 verification path
    try:
        scheme, iters_s, salt, hex_digest = stored_hash.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        if iters < 10_000:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iters)
        return hmac.compare_digest(dk.hex(), hex_digest)
    except Exception:
        return False


def needs_password_rehash(stored_hash: str) -> bool:
    """Return True if a legacy hash or outdated Argon2 parameters should be upgraded on login."""
    if not stored_hash.startswith("$argon2"):
        return True
    try:
        return _argon2_hasher.check_needs_rehash(stored_hash)
    except Exception:
        return True


def create_access_token(payload: Dict[str, Any], ttl_seconds: Optional[int] = None) -> str:
    """Create a signed HS256 JWT with standard registered claims (iat, nbf, exp, iss, jti)."""
    now = int(time.time())
    ttl = int(ttl_seconds if ttl_seconds is not None else settings.JWT_TTL_SECONDS)
    claims = {
        **payload,
        "iat": now,
        "nbf": now,
        "exp": now + ttl,
        "iss": settings.JWT_ISSUER,
        "jti": secrets.token_hex(12),
    }
    return jwt.encode(claims, _get_jwt_secret(), algorithm="HS256")


def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    """
    Strictly decode and validate HS256 JWT tokens.
    Rejects alg:none, invalid signatures, expired tokens, wrong issuer, or missing claims.
    """
    if not token or not isinstance(token, str):
        return None
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "HS256":
            return None
        payload = jwt.decode(
            token,
            _get_jwt_secret(),
            algorithms=["HS256"],
            issuer=settings.JWT_ISSUER,
            options={"require": ["sub", "exp", "iat", "role"]},
        )
        if payload.get("role") not in ALLOWED_ROLES:
            return None
        return payload
    except jwt.PyJWTError:
        return None
    except Exception:
        return None


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> Dict[str, Any]:
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = decode_access_token(credentials.credentials)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


async def get_optional_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> Optional[Dict[str, Any]]:
    if not credentials or not credentials.credentials:
        return None
    return decode_access_token(credentials.credentials)


def require_roles(*allowed_roles: str) -> Callable:
    async def _checker(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        if user.get("role") not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{user.get('role')}' is not permitted for this operation. Allowed: {', '.join(allowed_roles)}",
            )
        return user
    return _checker
