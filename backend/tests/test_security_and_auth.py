"""
Security, authentication, RBAC, registration privilege-escalation, CORS,
and Pydantic input-validation test suite.
"""
import hashlib
import secrets
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from fastapi.testclient import TestClient

from app.core.auth import (
    create_access_token,
    decode_access_token,
    hash_password,
    needs_password_rehash,
    validate_password_policy,
    verify_password,
)
from app.core.config import Settings, settings
from app.core.database import get_db
from app.main import app


class _FakeResult:
    def __init__(self, rows=None, scalar_val=None):
        self._rows = rows or []
        self._scalar_val = scalar_val

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return self._rows

    def fetchone(self):
        if not self._rows:
            return None
        m = MagicMock()
        m._mapping = self._rows[0]
        return m

    def scalar(self):
        if self._scalar_val is not None:
            return self._scalar_val
        if self._rows:
            first = self._rows[0]
            if isinstance(first, dict):
                return next(iter(first.values()))
            return first[0]
        return None


def _make_token(role: str, email: str = "user@iers.gov.in", entity_id: str | None = None) -> str:
    return create_access_token({
        "sub": "00000000-0000-0000-0000-000000000001",
        "name": f"Test {role}",
        "email": email,
        "role": role,
        "assigned_entity_id": entity_id,
    })


# ---------------------------------------------------------------------------
# 1. Password Hashing (Argon2id + Legacy PBKDF2) & Password Policy
# ---------------------------------------------------------------------------
def test_argon2id_hashing_and_legacy_pbkdf2_compatibility():
    pw = "StrongPass2026"
    argon_hash = hash_password(pw)
    assert argon_hash.startswith("$argon2id$")
    assert verify_password(pw, argon_hash) is True
    assert verify_password("WrongPass2026", argon_hash) is False
    assert needs_password_rehash(argon_hash) is False

    # Legacy PBKDF2 hash must still verify and flag rehash=True
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode("utf-8"), 120_000)
    legacy_hash = f"pbkdf2_sha256$120000${salt}${dk.hex()}"
    assert verify_password(pw, legacy_hash) is True
    assert verify_password("WrongPass2026", legacy_hash) is False
    assert needs_password_rehash(legacy_hash) is True


@pytest.mark.parametrize("bad_pw", ["1234", "short1", "onlyletters", "12345678", ""])
def test_password_policy_rejects_weak_passwords(bad_pw):
    with pytest.raises(ValueError):
        validate_password_policy(bad_pw)


def test_password_policy_accepts_strong_password():
    validate_password_policy("SecureDispatch2026")


# ---------------------------------------------------------------------------
# 2. JWT Security Review (HS256, expiry, tampering, alg:none, issuer)
# ---------------------------------------------------------------------------
def test_jwt_validation_and_tamper_resistance():
    tok = _make_token("DISPATCHER", "disp@iers.gov.in")
    decoded = decode_access_token(tok)
    assert decoded is not None
    assert decoded["role"] == "DISPATCHER"
    assert decoded["iss"] == settings.JWT_ISSUER

    # Expired token must be rejected
    expired = create_access_token({"sub": "u1", "role": "CITIZEN", "email": "a@b.com"}, ttl_seconds=-10)
    assert decode_access_token(expired) is None

    # Tampered signature must be rejected
    parts = tok.split(".")
    tampered = f"{parts[0]}.{parts[1]}.{'A' * len(parts[2])}"
    assert decode_access_token(tampered) is None

    # Unsigned alg:none token must be rejected
    alg_none_tok = jwt.encode(
        {"sub": "u1", "role": "DISPATCHER", "iat": 1700000000, "exp": 9999999999, "iss": settings.JWT_ISSUER},
        key="",
        algorithm="none",
    )
    assert decode_access_token(alg_none_tok) is None


# ---------------------------------------------------------------------------
# 3. CORS Policy Enforcement
# ---------------------------------------------------------------------------
def test_cors_rejects_wildcard_in_settings():
    with pytest.raises(ValueError):
        Settings(CORS_ALLOWED_ORIGINS="*")


def test_cors_allows_configured_origin_and_blocks_untrusted():
    client = TestClient(app)
    ok_res = client.options(
        "/api/v1/health",
        headers={"Origin": "http://localhost:8000", "Access-Control-Request-Method": "GET"},
    )
    assert ok_res.headers.get("access-control-allow-origin") == "http://localhost:8000"

    bad_res = client.options(
        "/api/v1/health",
        headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "GET"},
    )
    assert bad_res.headers.get("access-control-allow-origin") is None


# ---------------------------------------------------------------------------
# 4. Registration Privilege Escalation Prevention
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("elevated_role", ["AMBULANCE_OPERATOR", "HOSPITAL_STAFF", "DISPATCHER", "ADMIN"])
def test_public_registration_blocks_elevated_roles(elevated_role):
    fake_db = AsyncMock()

    async def _override_db():
        yield fake_db

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        res = client.post(
            "/api/v1/auth/register",
            json={
                "name": "Attacker User",
                "email": "attacker@example.com",
                "password": "Password123",
                "role": elevated_role,
            },
        )
        assert res.status_code == 403
        assert fake_db.execute.await_count == 0
    finally:
        app.dependency_overrides.clear()


def test_public_registration_rejects_short_password():
    client = TestClient(app)
    res = client.post(
        "/api/v1/auth/register",
        json={"name": "Short Pw", "email": "short@example.com", "password": "1234"},
    )
    assert res.status_code == 422


def test_public_registration_creates_citizen_only():
    fake_db = AsyncMock()
    fake_db.execute = AsyncMock(
        side_effect=[
            _FakeResult(scalar_val=None),  # email does not exist
            _FakeResult(
                rows=[{
                    "user_id": "11111111-1111-1111-1111-111111111111",
                    "name": "New Citizen",
                    "email": "citizen.new@example.com",
                    "role": "CITIZEN",
                    "assigned_entity_id": None,
                }]
            ),
        ]
    )

    async def _override_db():
        yield fake_db

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        res = client.post(
            "/api/v1/auth/register",
            json={
                "name": "New Citizen",
                "email": "citizen.new@example.com",
                "password": "Password123",
            },
        )
        assert res.status_code == 201
        data = res.json()
        assert data["user"]["role"] == "CITIZEN"
        assert data["user"]["assigned_entity_id"] is None
    finally:
        app.dependency_overrides.clear()


def test_dispatcher_user_provisioning_requires_explicit_entity_for_operator():
    tok_disp = _make_token("DISPATCHER", "dispatcher@iers.gov.in")
    client = TestClient(app)
    # Missing assigned_entity_id for AMBULANCE_OPERATOR -> 422
    res = client.post(
        "/api/v1/users",
        headers={"Authorization": f"Bearer {tok_disp}"},
        json={
            "name": "Op Without Unit",
            "email": "op_nounit@iers.gov.in",
            "password": "Password123",
            "role": "AMBULANCE_OPERATOR",
        },
    )
    assert res.status_code == 422


# ---------------------------------------------------------------------------
# 5. Public API Exposure & Role-Scoped Access Control
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/v1/system/database-info",
        "/api/v1/gis/network-diagnostics",
        "/api/v1/ambulances",
        "/api/v1/incidents",
        "/api/v1/simulation/status",
    ],
)
def test_sensitive_endpoints_require_authentication(endpoint):
    client = TestClient(app)
    res = client.get(endpoint)
    assert res.status_code == 401


def test_database_info_restricted_to_dispatcher():
    client = TestClient(app)
    for role in ("CITIZEN", "HOSPITAL_STAFF", "AMBULANCE_OPERATOR"):
        tok = _make_token(role)
        res = client.get("/api/v1/system/database-info", headers={"Authorization": f"Bearer {tok}"})
        assert res.status_code == 403


def test_ambulances_endpoint_blocks_citizen():
    client = TestClient(app)
    tok = _make_token("CITIZEN")
    res = client.get("/api/v1/ambulances", headers={"Authorization": f"Bearer {tok}"})
    assert res.status_code == 403


def test_hospitals_returns_public_safe_schema_when_unauthenticated():
    fake_db = AsyncMock()
    fake_db.execute = AsyncMock(
        return_value=_FakeResult(
            rows=[{
                "id": "hosp-1",
                "hospital_code": "HOSP_01",
                "name": "KIMS Hospital",
                "city": "Hubballi",
                "latitude": 15.3696,
                "longitude": 75.1231,
                "trauma_level": 1,
                "has_helipad": False,
                "has_icu": True,
                "has_trauma_care": True,
                "has_cardiology": True,
                "service_status": "OPERATIONAL",
            }]
        )
    )

    async def _override_db():
        yield fake_db

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        res = client.get("/api/v1/hospitals")
        assert res.status_code == 200
        body = res.json()
        assert len(body) == 1
        assert "contact_number" not in body[0]
        assert "service_notes" not in body[0]
        assert "available_beds" not in body[0]
    finally:
        app.dependency_overrides.clear()


def test_routing_compare_validates_algorithm_and_weight():
    tok = _make_token("DISPATCHER")
    client = TestClient(app)

    # Typo algorithm 'ASTARR' must be rejected with 422 (never silently fall back to Dijkstra)
    res_algo = client.post(
        "/api/v1/routing/compare",
        headers={"Authorization": f"Bearer {tok}"},
        json={
            "start_lat": 15.3647,
            "start_lon": 75.1240,
            "end_lat": 15.3696,
            "end_lon": 75.1231,
            "algorithm": "ASTARR",
            "vehicle_weight": 8.0,
        },
    )
    assert res_algo.status_code == 422

    # Negative vehicle weight must be rejected with 422
    res_wt = client.post(
        "/api/v1/routing/compare",
        headers={"Authorization": f"Bearer {tok}"},
        json={
            "start_lat": 15.3647,
            "start_lon": 75.1240,
            "end_lat": 15.3696,
            "end_lon": 75.1231,
            "algorithm": "ASTAR",
            "vehicle_weight": -2.0,
        },
    )
    assert res_wt.status_code == 422
