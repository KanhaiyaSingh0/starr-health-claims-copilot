"""Administrator-only user and safe configuration management APIs."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.auth import hash_password, require_admin
from backend.app.core.config import Settings, get_app_settings
from backend.app.db.models import ApplicationUser
from backend.app.db.session import get_db, get_engine
from backend.app.schemas.auth import (
    AdminConfigurationResponse,
    CreateUserRequest,
    ResetPasswordRequest,
    UpdateUserRequest,
    UserResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/admin",
    tags=["administration"],
    dependencies=[Depends(require_admin)],
)


def _user_response(user: ApplicationUser) -> UserResponse:
    return UserResponse(
        user_id=user.id,
        username=user.username,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


@router.get("/users", response_model=list[UserResponse])
def list_users(db: Session = Depends(get_db)) -> list[UserResponse]:
    users = db.scalars(
        select(ApplicationUser).order_by(ApplicationUser.username)
    )
    return [_user_response(user) for user in users]


@router.post("/users", response_model=UserResponse, status_code=201)
def create_user(
    request: CreateUserRequest,
    db: Session = Depends(get_db),
) -> UserResponse:
    user = ApplicationUser(
        username=request.username,
        password_hash=hash_password(request.password),
        role=request.role,
    )
    db.add(user)
    try:
        db.commit()
        db.refresh(user)
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Username already exists") from error
    return _user_response(user)


@router.patch("/users/{user_id}", response_model=UserResponse)
def update_user(
    user_id: str,
    request: UpdateUserRequest,
    actor: ApplicationUser = Depends(require_admin),
    db: Session = Depends(get_db),
) -> UserResponse:
    if request.role is None and request.is_active is None:
        raise HTTPException(status_code=422, detail="At least one user field is required")
    user = db.get(ApplicationUser, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    new_role = request.role if request.role is not None else user.role
    new_active = request.is_active if request.is_active is not None else user.is_active
    if user.id == actor.id and (not new_active or new_role != "admin"):
        raise HTTPException(status_code=409, detail="An admin cannot disable or demote itself")
    if user.role == "admin" and user.is_active and (
        new_role != "admin" or not new_active
    ):
        other_active_admin = db.scalar(
            select(ApplicationUser.id).where(
                ApplicationUser.role == "admin",
                ApplicationUser.is_active.is_(True),
                ApplicationUser.id != user.id,
            )
        )
        if other_active_admin is None:
            raise HTTPException(
                status_code=409,
                detail="The last active admin cannot be disabled or demoted",
            )
    if new_role != user.role or new_active != user.is_active:
        user.role = new_role
        user.is_active = new_active
        user.session_version += 1
        db.commit()
        db.refresh(user)
    return _user_response(user)


@router.post("/users/{user_id}/reset-password", response_model=UserResponse)
def reset_user_password(
    user_id: str,
    request: ResetPasswordRequest,
    db: Session = Depends(get_db),
) -> UserResponse:
    user = db.get(ApplicationUser, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    user.password_hash = hash_password(request.password)
    user.session_version += 1
    db.commit()
    db.refresh(user)
    logger.info("admin_user_password_reset", extra={"user_id": user.id})
    return _user_response(user)


@router.get("/configuration", response_model=AdminConfigurationResponse)
def get_safe_configuration(
    settings: Settings = Depends(get_app_settings),
) -> AdminConfigurationResponse:
    return AdminConfigurationResponse(
        app_environment=settings.app_environment,
        database_backend=get_engine(settings.database_url).dialect.name,
        evaluation_api_enabled=settings.evaluation_api_enabled,
        policy_reasoning_enabled=settings.policy_reasoning_enabled,
        llm_provider_configured=bool(
            settings.llm_provider
            and settings.llm_api_key
            and settings.llm_api_key.get_secret_value()
        ),
        soap_configured=bool(
            settings.soap_endpoint_url
            and settings.soap_username
            and settings.soap_password
            and settings.soap_password.get_secret_value()
        ),
        max_upload_bytes=settings.max_upload_bytes,
        max_upload_files=settings.max_upload_files,
        max_total_upload_bytes=settings.max_total_upload_bytes,
    )
