"""Supabase Auth: JWT verification, the current-user dependency, client IP.

Tokens are verified only against the project's published asymmetric signing
keys (JWKS). There is deliberately no shared-secret (HS256) path and no dev
bypass: if SUPABASE_URL is unset or the keys can't be fetched, every token is
rejected with 401. See docs/superpowers/specs/2026-11-29-chat-auth-gate-design.md.
"""
from dataclasses import dataclass
from threading import Lock

import jwt
from fastapi import Depends, HTTPException, Request
from loguru import logger

from app import config
from app.db import store

AUDIENCE = "authenticated"
# Asymmetric only. PyJWT also refuses a key whose type doesn't match the alg.
ALGORITHMS = ["ES256", "RS256"]
# Seconds of clock skew tolerated on exp/iat/nbf, so a fresh token from a
# slightly-ahead issuer clock isn't rejected.
LEEWAY_SECONDS = 30

_jwks_clients: dict[str, jwt.PyJWKClient] = {}
_jwks_lock = Lock()


@dataclass(frozen=True)
class CurrentUser:
    user_id: str
    email: str | None
    is_anonymous: bool
    is_admin: bool
    ip: str | None


def _jwks_client(base_url: str) -> jwt.PyJWKClient:
    with _jwks_lock:
        client = _jwks_clients.get(base_url)
        if client is None:
            client = jwt.PyJWKClient(
                f"{base_url}/auth/v1/.well-known/jwks.json",
                cache_keys=True, lifespan=600, timeout=5,
            )
            _jwks_clients[base_url] = client
        return client


def _signing_key(token: str):
    """Public key for `token`'s `kid` from the Supabase JWKS. Tests patch this."""
    base_url = config.SUPABASE_URL
    if not base_url:
        raise jwt.InvalidTokenError("auth is not configured")
    try:
        return _jwks_client(base_url).get_signing_key_from_jwt(token).key
    except jwt.PyJWTError:
        raise
    except Exception as e:  # network/parse surprises must still be a token failure
        raise jwt.PyJWKClientError(f"signing key lookup failed: {type(e).__name__}") from e


def decode_token(token: str) -> dict:
    """Verify signature, audience, issuer and expiry; return the claims.
    Raises jwt.PyJWTError on any failure."""
    base_url = config.SUPABASE_URL
    if not base_url:
        raise jwt.InvalidTokenError("auth is not configured")
    try:
        return jwt.decode(
            token,
            _signing_key(token),
            algorithms=ALGORITHMS,
            audience=AUDIENCE,
            issuer=f"{base_url}/auth/v1",
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError:
        raise
    except Exception as e:
        raise jwt.InvalidTokenError(f"token verification failed: {type(e).__name__}") from e


def client_ip(request: Request) -> str | None:
    """The TRUSTED_PROXY_HOPS-th X-Forwarded-For entry from the right (entries
    further left are client-supplied and spoofable); else the socket peer."""
    hops = config.TRUSTED_PROXY_HOPS
    # Repeated header lines == one comma-joined value (RFC 9110 §5.3); .get()
    # would return only the first (client-controlled) line.
    header = ",".join(request.headers.getlist("x-forwarded-for"))
    if header and hops > 0:
        parts = [p.strip() for p in header.split(",") if p.strip()]
        if len(parts) >= hops:
            return parts[-hops]
    return request.client.host if request.client else None


def _unauthenticated(message: str) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail={"code": "unauthenticated", "message": message},
        headers={"WWW-Authenticate": "Bearer"},
    )


def current_user(request: Request) -> CurrentUser:
    auth = request.headers.get("authorization") or ""
    scheme, _, token = auth.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise _unauthenticated("Sign in to continue.")
    try:
        claims = decode_token(token)
    except jwt.PyJWTError as e:
        logger.info(f"auth: rejected token ({type(e).__name__})")
        raise _unauthenticated("Your session is invalid or has expired. Please sign in again.")

    user_id = claims.get("sub")
    if not isinstance(user_id, str) or not user_id:
        raise _unauthenticated("Your session is invalid or has expired. Please sign in again.")
    is_anonymous = claims.get("is_anonymous") is True
    email = claims.get("email")
    email = email.strip() if isinstance(email, str) and email.strip() else None
    is_admin = (not is_anonymous and email is not None
                and email.lower() in config.ADMIN_EMAILS)
    ip = client_ip(request)

    store.touch_user(user_id, email, is_anonymous, ip)
    return CurrentUser(user_id=user_id, email=email, is_anonymous=is_anonymous,
                       is_admin=is_admin, ip=ip)


def _optional_user(request: Request) -> CurrentUser | None:
    try:
        return current_user(request)
    except HTTPException:
        return None


def require_admin_user(user: CurrentUser | None = Depends(_optional_user)) -> CurrentUser:
    """Admin-only routes hide themselves: anything but an admin gets 404."""
    if user is None or not user.is_admin:
        raise HTTPException(status_code=404, detail="Not Found")
    return user
