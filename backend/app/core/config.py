"""Environment-backed application settings."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import Request
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_environment: Literal["development", "production"] = Field(
        default="development",
        validation_alias="APP_ENV",
    )
    database_url: str = "sqlite:///./storage/starr_claims.db"
    upload_dir: Path = Path("storage/uploads")
    policy_source_dir: Path = (
        Path(__file__).resolve().parents[3]
        / "data"
        / "challenge_dataset"
        / "policies"
    )
    frontend_dist_dir: Path = Path("frontend/dist")
    object_storage_backend: Literal["local", "s3"] = "local"
    object_storage_endpoint_url: str | None = None
    object_storage_bucket: str | None = None
    object_storage_access_key_id: SecretStr | None = None
    object_storage_secret_access_key: SecretStr | None = None
    object_storage_region: str = "auto"
    object_storage_prefix: str = "starr-health-claims-copilot"
    max_upload_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    max_upload_files: int = Field(default=20, ge=1)
    max_total_upload_bytes: int = Field(default=100 * 1024 * 1024, ge=1)
    processing_max_attempts: int = Field(default=2, ge=1)
    evaluation_download_timeout_seconds: float = Field(default=15, gt=0, le=120)
    evaluation_api_enabled: bool = False
    policy_reasoning_enabled: bool = False
    llm_provider: str | None = None
    llm_api_key: SecretStr | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = Field(default=25, gt=0, le=120)
    soap_endpoint_url: str = ""
    soap_username: str = ""
    soap_password: SecretStr | None = None
    soap_timeout_seconds: float = Field(default=20, gt=0, le=120)
    soap_max_retries: int = Field(default=3, ge=1, le=5)
    auth_signing_key: SecretStr | None = None
    auth_session_minutes: int = Field(default=60, ge=5, le=1440)
    auth_cookie_secure: bool = False
    auth_cookie_samesite: Literal["lax", "strict", "none"] = "strict"
    auth_bootstrap_admin_username: str | None = Field(
        default=None, min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$"
    )
    auth_bootstrap_admin_password: SecretStr | None = None
    auth_demo_officer_username: str | None = Field(
        default=None, min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$"
    )
    auth_demo_officer_password: SecretStr | None = None
    cors_allowed_origins: str = ""
    trusted_hosts: str = "localhost,127.0.0.1,testserver"

    @field_validator(
        "auth_bootstrap_admin_username",
        "auth_demo_officer_username",
        mode="before",
    )
    @classmethod
    def empty_bootstrap_username_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator(
        "object_storage_endpoint_url",
        "object_storage_bucket",
        "object_storage_access_key_id",
        "object_storage_secret_access_key",
        mode="before",
    )
    @classmethod
    def empty_object_storage_values_are_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("object_storage_prefix")
    @classmethod
    def validate_object_storage_prefix(cls, value: str) -> str:
        prefix = value.strip("/")
        if (
            not prefix
            or "\\" in prefix
            or any(part in {".", ".."} for part in prefix.split("/"))
        ):
            raise ValueError("OBJECT_STORAGE_PREFIX must be a safe object-key prefix")
        return prefix

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]

    @property
    def trusted_host_list(self) -> list[str]:
        return [host.strip() for host in self.trusted_hosts.split(",") if host.strip()]

    @model_validator(mode="after")
    def validate_security_configuration(self) -> "Settings":
        if ("*" in self.cors_origin_list) or any(
            not origin.startswith(("https://", "http://")) or origin.endswith("/")
            for origin in self.cors_origin_list
        ):
            raise ValueError("CORS origins must be explicit HTTP(S) origins without paths")
        for username, password, label in (
            (
                self.auth_bootstrap_admin_username,
                self.auth_bootstrap_admin_password,
                "bootstrap admin",
            ),
            (
                self.auth_demo_officer_username,
                self.auth_demo_officer_password,
                "demo officer",
            ),
        ):
            password_value = (
                password.get_secret_value() if password is not None else ""
            )
            if bool(username) != bool(password_value):
                raise ValueError(f"Both username and password are required for the {label}")
            if password_value and len(password_value) < 12:
                raise ValueError(f"The {label} password must contain at least 12 characters")
        if (
            self.auth_bootstrap_admin_username
            and self.auth_bootstrap_admin_username == self.auth_demo_officer_username
        ):
            raise ValueError("Admin and officer bootstrap usernames must be different")
        if self.auth_cookie_samesite == "none" and not self.auth_cookie_secure:
            raise ValueError("SameSite=None authentication cookies must use Secure")
        object_storage_values = (
            self.object_storage_endpoint_url,
            self.object_storage_bucket,
            self.object_storage_access_key_id,
            self.object_storage_secret_access_key,
        )
        if self.object_storage_backend == "s3" and any(
            value is None for value in object_storage_values
        ):
            raise ValueError(
                "S3 storage requires endpoint, bucket, access key ID, and secret access key"
            )
        if self.app_environment == "production":
            signing_key = (
                self.auth_signing_key.get_secret_value()
                if self.auth_signing_key is not None
                else ""
            )
            if len(signing_key) < 32:
                raise ValueError("Production requires AUTH_SIGNING_KEY with at least 32 characters")
            if not self.auth_cookie_secure:
                raise ValueError("Production requires AUTH_COOKIE_SECURE=true")
            if not self.trusted_host_list or "*" in self.trusted_host_list:
                raise ValueError("Production requires explicit TRUSTED_HOSTS")
            if any(not origin.startswith("https://") for origin in self.cors_origin_list):
                raise ValueError("Production CORS origins must use HTTPS")
            if not self.database_url.startswith(
                (
                    "postgresql://",
                    "postgres://",
                    "postgresql+psycopg://",
                )
            ):
                raise ValueError("Production requires a PostgreSQL DATABASE_URL")
            if self.object_storage_backend != "s3":
                raise ValueError("Production requires OBJECT_STORAGE_BACKEND=s3")
            if (
                self.object_storage_endpoint_url is None
                or not self.object_storage_endpoint_url.startswith("https://")
            ):
                raise ValueError("Production object storage endpoint must use HTTPS")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings
