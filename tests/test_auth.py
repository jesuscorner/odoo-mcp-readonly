"""Locally signed JWTs; no identity provider is contacted."""

import threading
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from odoo_mcp_readonly.auth import JWTTokenVerifier


@pytest.fixture(scope="module")
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def claims():
    now = int(time.time())
    return {
        "iss": "https://idp.example.com/realms/example",
        "aud": "odoo-mcp-readonly",
        "sub": "allowed-subject",
        "iat": now - 1,
        "exp": now + 300,
        "azp": "assistant-client",
        "scope": "openid odoo.read unrelated odoo.write",
    }


@pytest.fixture
def verifier(private_key, claims):
    instance = JWTTokenVerifier(
        issuer_url=claims["iss"],
        jwks_uri="https://idp.example.com/realms/example/protocol/openid-connect/certs",
        audience=claims["aud"],
        allowed_subjects={claims["sub"], "second-subject"},
    )
    instance._jwks_client = SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(key=private_key.public_key())
    )
    return instance


def sign(claims, key, algorithm="RS256"):
    return jwt.encode(claims, key, algorithm=algorithm)


def test_constructor_requires_subjects():
    with pytest.raises(ValueError):
        JWTTokenVerifier("https://i.example.com", "https://i.example.com/certs", "aud", set())


@pytest.mark.asyncio
async def test_valid_token_keeps_only_the_read_scope(verifier, private_key, claims):
    token = sign(claims, private_key)
    result = await verifier.verify_token(token)
    assert result is not None
    assert result.client_id == "assistant-client"
    assert result.subject == claims["sub"]
    assert result.scopes == ["odoo.read"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value"), [
    ("aud", "other-resource"),
    ("iss", "https://other.example.com/realms/example"),
    ("sub", "someone-else"),
    ("exp", 1),
    ("iat", 4102444800),
    ("scope", ["odoo.read"]),
    ("exp", "4102444800"),
])
async def test_reject_invalid_claims(verifier, private_key, claims, field, value):
    claims[field] = value
    assert await verifier.verify_token(sign(claims, private_key)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["exp", "iat", "iss", "aud", "sub"])
async def test_reject_missing_required_claim(verifier, private_key, claims, field):
    del claims[field]
    assert await verifier.verify_token(sign(claims, private_key)) is None


@pytest.mark.asyncio
async def test_reject_wrong_signature_algorithm_and_garbage(verifier, private_key, claims):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert await verifier.verify_token(sign(claims, other)) is None
    assert await verifier.verify_token(sign(claims, private_key, "RS512")) is None
    assert await verifier.verify_token("invalid-token") is None


@pytest.mark.asyncio
async def test_jwks_failure_is_denied(verifier, private_key, claims):
    def fail(token):
        raise jwt.PyJWKClientConnectionError("simulated outage")

    verifier._jwks_client = SimpleNamespace(get_signing_key_from_jwt=fail)
    assert await verifier.verify_token(sign(claims, private_key)) is None


@pytest.mark.asyncio
async def test_jwks_lookup_off_event_loop(verifier, private_key, claims):
    loop_thread, seen = threading.get_ident(), []

    def lookup(token):
        seen.append(threading.get_ident())
        return SimpleNamespace(key=private_key.public_key())

    verifier._jwks_client = SimpleNamespace(get_signing_key_from_jwt=lookup)
    assert await verifier.verify_token(sign(claims, private_key)) is not None
    assert seen and seen[0] != loop_thread


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["", "openid profile", "odoo.write"])
async def test_token_without_read_scope_has_no_scopes(verifier, private_key, claims, scope):
    claims["scope"] = scope
    result = await verifier.verify_token(sign(claims, private_key))
    assert result is not None and result.scopes == []
