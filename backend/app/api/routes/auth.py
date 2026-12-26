"""Login and signed-session APIs."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.auth import (
    clear_session_cookies,
    get_session_user,
    require_authenticated,
    set_session_cookies,
    verify_password,
)
from backend.app.db.models import ApplicationUser
from backend.app.db.session import get_db
from backend.app.schemas.auth import LoginRequest, UserResponse

router = APIRouter(prefix="/api/auth", tags=["authentication"])


def _user_response(user: ApplicationUser) -> UserResponse:
    return UserResponse(
        user_id=user.id,
        username=user.username,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


@router.post("/login", response_model=UserResponse)
def login(
    request: Request,
    credentials: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> UserResponse:
    client_host = request.client.host if request.client is not None else None
    limiter = request.app.state.login_failure_limiter
    if limiter.is_limited(client_host):
        raise HTTPException(
            status_code=429,
            detail="Too many unsuccessful sign-in attempts; try again later",
        )
    user = db.scalar(
        select(ApplicationUser).where(
            ApplicationUser.username == credentials.username
        )
    )
    password_matches = verify_password(
        credentials.password,
        user.password_hash if user is not None else None,
    )
    if (
        user is None
        or not user.is_active
        or not password_matches
    ):
        limiter.record_failure(client_host)
        raise HTTPException(status_code=401, detail="Invalid username or password")

    limiter.clear(client_host)
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    set_session_cookies(request, response, user)
    return _user_response(user)


@router.get("/me", response_model=UserResponse)
def get_current_session_user(
    request: Request,
    db: Session = Depends(get_db),
) -> UserResponse:
    user, _csrf_token = get_session_user(request, db)
    return _user_response(user)


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    user: ApplicationUser = Depends(require_authenticated),
    db: Session = Depends(get_db),
) -> Response:
    user.session_version += 1
    db.commit()
    clear_session_cookies(request, response)
    response.status_code = 204
    return response
