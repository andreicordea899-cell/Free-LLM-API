import time

import jwt
import pytest

from atlas.core.security import create_token, decode_token, hash_password, verify_password
from tests.conftest import make_settings


def test_password_hashing():
    h = hash_password("s3cret-pass-phrase")
    assert h != "s3cret-pass-phrase"
    assert verify_password("s3cret-pass-phrase", h)
    assert not verify_password("wrong", h)
    assert not verify_password("x", "not-a-hash")


def test_token_roundtrip_and_kind():
    s = make_settings()
    tok, _ = create_token(s, user_id="u1", role="admin", kind="access")
    assert decode_token(s, tok, expected_kind="access")["sub"] == "u1"
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(s, tok, expected_kind="refresh")


def test_token_tamper_and_expiry():
    s = make_settings()
    tok, _ = create_token(s, user_id="u1", role="viewer", kind="access")
    other = make_settings(jwt_secret="another-secret-" + "y" * 40)
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(other, tok, expected_kind="access")
    expired = jwt.encode(
        {"sub": "u1", "typ": "access", "iss": s.jwt_issuer, "iat": 1, "exp": int(time.time()) - 10},
        s.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(s, expired, expected_kind="access")


def test_settings_reject_placeholder_secret():
    with pytest.raises(ValueError):
        make_settings(jwt_secret="change-me-" + "z" * 40)
    with pytest.raises(ValueError):
        make_settings(jwt_secret="short")
