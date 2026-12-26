"""Authentication, role, CSRF, and safe-admin configuration tests."""

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.core.auth import bootstrap_configured_users
from backend.app.core.config import Settings
from backend.app.db.base import Base
from backend.app.db.session import get_engine


def test_claim_apis_require_officer_session_but_health_is_public(client_factory) -> None:
    client, _settings = client_factory(authenticated=False)
    with client:
        assert client.get("/health").status_code == 200
        assert client.get("/readyz").status_code == 200
        assert client.get("/api/claims").status_code == 401
        assert client.get("/api/claims/synthetic").status_code == 401


def test_login_uses_signed_http_only_cookie_and_logout_clears_it(client_factory) -> None:
    client, _settings = client_factory(authenticated=False)
    with client:
        login = client.post(
            "/api/auth/login",
            json={"username": "test-officer", "password": "test-password-123"},
        )
        assert login.status_code == 200
        assert login.json()["role"] == "officer"
        set_cookie_headers = login.headers.get_list("set-cookie")
        assert any("starr_session=" in value and "httponly" in value.lower() for value in set_cookie_headers)
        assert any("starr_csrf=" in value and "httponly" not in value.lower() for value in set_cookie_headers)
        assert client.get("/api/auth/me").json()["username"] == "test-officer"
        old_session = client.cookies.get("starr_session")

        logout = client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": client.cookies.get("starr_csrf")},
        )
        assert logout.status_code == 204
        client.cookies.set("starr_session", old_session)
        assert client.get("/api/claims").status_code == 401


def test_csrf_is_required_for_authenticated_mutations(client_factory) -> None:
    client, _settings = client_factory(authenticated=False)
    with client:
        assert (
            client.post(
                "/api/auth/login",
                json={"username": "test-officer", "password": "test-password-123"},
            ).status_code
            == 200
        )
        response = client.post("/api/claims", files=[])
        assert response.status_code == 403


def test_expired_signed_session_is_rejected(client_factory) -> None:
    client, settings = client_factory(authenticated=False)
    with client:
        user = client.post(
            "/api/auth/login",
            json={"username": "test-officer", "password": "test-password-123"},
        ).json()
        now = datetime.now(timezone.utc)
        expired = jwt.encode(
            {
                "sub": user["user_id"],
                "sv": 0,
                "csrf": "expired-csrf",
                "iat": now - timedelta(minutes=2),
                "exp": now - timedelta(minutes=1),
            },
            settings.auth_signing_key.get_secret_value(),
            algorithm="HS256",
        )
        client.cookies.set("starr_session", expired)
        assert client.get("/api/claims").status_code == 401


def test_admin_role_is_separate_and_safe_configuration_has_no_secrets(
    client_factory,
) -> None:
    client, _settings = client_factory(role="admin")
    with client:
        assert client.get("/api/claims").status_code == 403
        configuration = client.get("/api/admin/configuration")
        assert configuration.status_code == 200
        assert "soap_password" not in configuration.text.lower()
        assert "auth_signing_key" not in configuration.text.lower()
        assert client.get("/api/admin/users").status_code == 200
        created = client.post(
            "/api/admin/users",
            json={
                "username": "new-demo-officer",
                "password": "new-demo-password-123",
                "role": "officer",
            },
        )
        assert created.status_code == 201
        assert "password_hash" not in created.json()
        assert client.post("/api/auth/register", json={}).status_code in {404, 405}


def test_officer_cannot_access_administrator_apis(client_factory) -> None:
    client, _settings = client_factory()
    with client:
        assert client.get("/api/admin/users").status_code == 403


def test_failed_logins_are_rate_limited(client_factory) -> None:
    client, _settings = client_factory(authenticated=False)
    with client:
        for _ in range(8):
            response = client.post(
                "/api/auth/login",
                json={"username": "unknown-user", "password": "wrong-password"},
            )
            assert response.status_code == 401
        limited = client.post(
            "/api/auth/login",
            json={"username": "test-officer", "password": "test-password-123"},
        )
        assert limited.status_code == 429


def test_sensitive_claim_and_adjudication_routes_are_protected(client_factory) -> None:
    client, _settings = client_factory(
        authenticated=False,
        evaluation_api_enabled=True,
    )
    with client:
        assert client.post("/api/claims", files=[]).status_code == 401
        assert client.get("/api/jobs/unknown").status_code == 401
        assert client.post("/api/claims/unknown/adjudicate", json={}).status_code == 401
        assert client.get("/api/adjudications/unknown").status_code == 401
        assert client.get(
            "/api/claims/unknown/core-submissions/latest"
        ).status_code == 401
        assert client.post(
            "/api/claims/unknown/core-submissions",
            json={},
        ).status_code == 401
        assert client.post(
            "/api/core-submissions/unknown/retry",
            json={},
        ).status_code == 401
        assert client.get("/api/eval/claims/unknown").status_code == 401


def test_authentication_configuration_rejects_unsafe_production_defaults() -> None:
    with pytest.raises(ValueError, match="AUTH_SIGNING_KEY"):
        Settings(
            app_environment="production",
            database_url="postgresql://user:pass@localhost/starr",
            upload_dir="/srv/starr/uploads",
            policy_source_dir="/srv/starr/policies",
            trusted_hosts="claims.example.com",
            auth_cookie_secure=True,
        )


def test_render_app_env_enables_production_validation(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/starr")
    monkeypatch.delenv("AUTH_SIGNING_KEY", raising=False)
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "true")
    monkeypatch.setenv("TRUSTED_HOSTS", "claims.example.test")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://claims.example.test")
    monkeypatch.setenv("UPLOAD_DIR", "/srv/starr/uploads")
    monkeypatch.setenv("POLICY_SOURCE_DIR", "/srv/starr/policies")

    with pytest.raises(ValueError, match="AUTH_SIGNING_KEY"):
        Settings(_env_file=None)

    monkeypatch.setenv("AUTH_SIGNING_KEY", "s" * 48)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./audit.sqlite")
    with pytest.raises(ValueError, match="PostgreSQL DATABASE_URL"):
        Settings(_env_file=None)


def test_environment_example_loads_with_blank_bootstrap_values() -> None:
    settings = Settings(_env_file=".env.example")
    assert settings.auth_bootstrap_admin_username is None
    assert settings.auth_demo_officer_username is None


def test_cors_allows_only_configured_origin(client_factory) -> None:
    client, _settings = client_factory(
        cors_allowed_origins="https://claims.example.test",
    )
    with client:
        allowed = client.options(
            "/api/claims",
            headers={
                "Origin": "https://claims.example.test",
                "Access-Control-Request-Method": "POST",
            },
        )
        rejected = client.options(
            "/api/claims",
            headers={
                "Origin": "https://untrusted.example.test",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert allowed.headers.get("access-control-allow-origin") == "https://claims.example.test"
        assert "access-control-allow-origin" not in rejected.headers


def test_production_settings_use_external_database_and_object_storage() -> None:
    settings = Settings(
        app_environment="production",
        database_url="postgres://user:password@localhost/starr",
        upload_dir="/srv/starr/uploads",
        policy_source_dir="/srv/starr/policies",
        object_storage_backend="s3",
        object_storage_endpoint_url="https://example.r2.cloudflarestorage.com",
        object_storage_bucket="claims",
        object_storage_access_key_id="test-access-key",
        object_storage_secret_access_key="test-secret-key",
        auth_signing_key="s" * 48,
        auth_cookie_secure=True,
        trusted_hosts="claims.example.test",
        cors_allowed_origins="https://claims.example.test",
    )
    assert settings.database_url.startswith("postgres://")
    assert settings.object_storage_backend == "s3"
    engine = get_engine(settings.database_url)
    assert engine.dialect.driver == "psycopg"
    engine.dispose()


def test_production_bootstrap_fails_without_an_active_admin() -> None:
    settings = Settings(
        app_environment="production",
        database_url="postgresql://user:pass@localhost/starr",
        upload_dir="/srv/starr/uploads",
        policy_source_dir="/srv/starr/policies",
        object_storage_backend="s3",
        object_storage_endpoint_url="https://example.r2.cloudflarestorage.com",
        object_storage_bucket="claims",
        object_storage_access_key_id="test-access-key",
        object_storage_secret_access_key="test-secret-key",
        auth_signing_key="s" * 48,
        auth_cookie_secure=True,
        trusted_hosts="claims.example.test",
    )
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        with pytest.raises(RuntimeError, match="active admin"):
            bootstrap_configured_users(session, settings)
    engine.dispose()


def test_production_rejects_local_object_storage() -> None:
    with pytest.raises(ValueError, match="OBJECT_STORAGE_BACKEND=s3"):
        Settings(
            app_environment="production",
            database_url="postgresql://user:pass@localhost/starr",
            object_storage_backend="local",
            auth_signing_key="s" * 48,
            auth_cookie_secure=True,
            trusted_hosts="claims.example.test",
            cors_allowed_origins="https://claims.example.test",
        )
