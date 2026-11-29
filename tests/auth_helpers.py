"""Test-only Supabase-style tokens, signed ES256 with a throwaway EC key.

The `auth_keys` fixture (tests/conftest.py) points app.auth._signing_key at
PUBLIC_KEY and sets config.SUPABASE_URL to TEST_SUPABASE_URL, so tokens from
make_token() verify exactly like real Supabase ones (aud/iss/exp checked).
"""
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

TEST_SUPABASE_URL = "https://test-project.supabase.co"
TEST_ISSUER = f"{TEST_SUPABASE_URL}/auth/v1"

PRIVATE_KEY = ec.generate_private_key(ec.SECP256R1())
PUBLIC_KEY = PRIVATE_KEY.public_key()


def make_token(sub="u1", email=None, anonymous=False, expired=False, aud="authenticated",
               iat_offset=-60) -> str:
    now = int(time.time())
    claims = {
        "sub": sub,
        "aud": aud,
        "iss": TEST_ISSUER,
        "iat": now + iat_offset,
        "exp": now - 120 if expired else now + 3600,
        "role": "authenticated",
        "is_anonymous": anonymous,
    }
    if email is not None:
        claims["email"] = email
    return jwt.encode(claims, PRIVATE_KEY, algorithm="ES256", headers={"kid": "test-key"})
