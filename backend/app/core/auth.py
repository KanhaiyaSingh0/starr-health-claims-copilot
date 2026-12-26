"""Signed cookie sessions and role checks for officer/admin APIs."""

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request, Response, status
from pwdlib import PasswordHash
from pwdlib.exceptions import HashVerificationError, UnknownHashError
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.db.models import ApplicationUser
from backend.app.db.session import get_db

SESSION_COOKIE_NAME = "starr_session"
CSRF_COOKIE_NAME = "starr_csrf"
_PASSWORD_HASHER = PasswordHash.recommended()
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash(secrets.token_urlsafe(32))


class LoginFailureLimiter:
    """Bound repeated invalid logins per client without storing raw addresses."""

    def __init__(self, *, max_attempts: int = 8, window_seconds: int = 900) -> None:
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    @staticmethod
    def _client_key(client_host: str | None) -> str:
        return hashlib.sha256((client_host or "unknown").encode()).hexdigest()

    def is_limited(self, client_host: str | None) -> bool:
        now = time.monotonic()
        key = self._client_key(client_host)
        with self._lock:
            attempts = self._attempts[key]
            while attempts and now - attempts[0] >= self._window_seconds:
                attempts.popleft()
            return len(attempts) >= self._max_attempts

    def record_failure(self, client_host: str | None) -> None:
        key = self._client_key(client_host)
        with self._lock:
            self._attempts[key].append(time.monotonic())

    def clear(self, client_host: str | None) -> None:
        key = self._client_key(client_host)
        with self._lock:
            self._attempts.pop(key, None)


def hash_password(password: str) -> str:
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        return _PASSWORD_HASHER.verify(
            password,
            password_hash or _DUMMY_PASSWORD_HASH,
        )
    except (HashVerificationError, UnknownHashError):
        return False


def bootstrap_configured_users(session: Session, settings: Settings) -> int:
    configured_users = (
        (
            settings.auth_bootstrap_admin_username,
            settings.auth_bootstrap_admin_password,
            "admin",
        ),
        (
            settings.auth_demo_officer_username,
            settings.auth_demo_officer_password,
            "officer",
        ),
    )
    created = 0
    for username, password, role in configured_users:
        if (
            username is None
            or password is None
            or not password.get_secret_value()
        ):
            continue
        if session.query(ApplicationUser).filter_by(username=username).first() is not None:
            continue
        session.add(
            ApplicationUser(
                username=username,
                password_hash=hash_password(password.get_secret_value()),
                role=role,
            )
        )
        created += 1
    if created:
        session.commit()
    if settings.app_environment == "production":
        has_active_admin = (
            session.query(ApplicationUser)
            .filter_by(role="admin", is_active=True)
            .first()
            is not None
        )
        if not has_active_admin:
            raise RuntimeError(
                "Production startup requires an active admin or configured bootstrap admin"
            )
    return created


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _signing_key(request: Request, settings: Settings) -> str:
    configured_key = settings.auth_signing_key
    if configured_key is not None and configured_key.get_secret_value():
        return configured_key.get_secret_value()
    return request.app.state.auth_signing_key


def set_session_cookies(
    request: Request,
    response: Response,
    user: ApplicationUser,
) -> None:
    settings = _settings(request)
    csrf_token = secrets.token_urlsafe(32)
    issued_at = datetime.now(timezone.utc)
    expires_at = issued_at + timedelta(minutes=settings.auth_session_minutes)
    token = jwt.encode(
        {
            "sub": user.id,
            "sv": user.session_version,
            "csrf": csrf_token,
            "iat": issued_at,
            "exp": expires_at,
        },
        _signing_key(request, settings),
        algorithm="HS256",
    )
    cookie_options = {
        "max_age": settings.auth_session_minutes * 60,
        "expires": expires_at,
        "path": "/",
        "secure": settings.auth_cookie_secure,
        "samesite": settings.auth_cookie_samesite,
    }
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        httponly=True,
        **cookie_options,
    )
    response.set_cookie(
        CSRF_COOKIE_NAME,
        csrf_token,
        httponly=False,
        **cookie_options,
    )


def clear_session_cookies(request: Request, response: Response) -> None:
    settings = _settings(request)
    for name in (SESSION_COOKIE_NAME, CSRF_COOKIE_NAME):
        response.delete_cookie(
            name,
            path="/",
            secure=settings.auth_cookie_secure,
            httponly=name == SESSION_COOKIE_NAME,
            samesite=settings.auth_cookie_samesite,
        )


def get_session_user(
    request: Request,
    session: Session,
) -> tuple[ApplicationUser, str]:
    settings = _settings(request)
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    try:
        payload = jwt.decode(
            token,
            _signing_key(request, settings),
            algorithms=["HS256"],
            options={
                "require": ["sub", "sv", "csrf", "iat", "exp"],
            },
        )
    except jwt.InvalidTokenError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication session is invalid or expired",
        ) from error

    user = session.get(ApplicationUser, payload["sub"])
    if (
        user is None
        or not user.is_active
        or user.session_version != payload["sv"]
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication session is no longer valid",
        )
    return user, payload["csrf"]


def _validate_csrf(request: Request, session_csrf: str) -> None:
    if request.method.upper() in {"GET", "HEAD", "OPTIONS"}:
        return
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME, "")
    header_token = request.headers.get("X-CSRF-Token", "")
    if not (
        cookie_token
        and header_token
        and hmac.compare_digest(
            session_csrf.encode("utf-8"),
            cookie_token.encode("utf-8"),
        )
        and hmac.compare_digest(
            cookie_token.encode("utf-8"),
            header_token.encode("utf-8"),
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF token is missing or invalid",
        )


def require_officer(
    request: Request,
    session: Session = Depends(get_db),
) -> ApplicationUser:
    user = require_authenticated(request, session)
    if user.role != "officer":
        raise HTTPException(status_code=403, detail="Officer role required")
    return user


def require_admin(
    request: Request,
    session: Session = Depends(get_db),
) -> ApplicationUser:
    user = require_authenticated(request, session)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin role required")
    return user


def require_authenticated(
    request: Request,
    session: Session = Depends(get_db),
) -> ApplicationUser:
    user, csrf_token = get_session_user(request, session)
    _validate_csrf(request, csrf_token)
    return user


def authorize_officer_request(request: Request, session: Session) -> ApplicationUser:
    return require_officer(request, session)
