"""Shared synthetic fixtures for API and document-processing tests."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.app.modules.adjudication.models import (
    AdjudicationInput,
    BillLineItem,
    LineCategory,
    Plan,
    RoomType,
)
from backend.app.core.config import Settings
from backend.app.main import create_app


class AuthenticatedTestClient(TestClient):
    def __init__(
        self,
        app,
        *,
        authenticated: bool,
        role: str,
    ) -> None:
        super().__init__(app)
        self.authenticated = authenticated
        self.role = role

    def __enter__(self):
        super().__enter__()
        if self.authenticated:
            username = "test-admin" if self.role == "admin" else "test-officer"
            response = super().post(
                "/api/auth/login",
                json={"username": username, "password": "test-password-123"},
            )
            if response.status_code != 200:
                raise AssertionError(f"Test user login failed: {response.status_code}")
        return self

    def request(self, method: str, url: str, *args: Any, **kwargs: Any):
        if self.authenticated and method.upper() not in {"GET", "HEAD", "OPTIONS"}:
            headers = dict(kwargs.pop("headers", {}) or {})
            headers.setdefault("X-CSRF-Token", self.cookies.get("starr_csrf", ""))
            kwargs["headers"] = headers
        return super().request(method, url, *args, **kwargs)


@pytest.fixture
def make_pdf():
    def build_pdf(*pages: str) -> bytes:
        document = pymupdf.open()
        for page_text in pages:
            page = document.new_page()
            if page_text:
                page.insert_text((72, 72), page_text)
        content = document.tobytes()
        document.close()
        return content

    return build_pdf


@pytest.fixture
def client_factory(tmp_path):
    def build_client(
        *,
        authenticated: bool = True,
        role: str = "officer",
        **overrides,
    ) -> tuple[TestClient, Settings]:
        settings_values = {
            "database_url": f"sqlite:///{(tmp_path / 'claims.db').as_posix()}",
            "upload_dir": tmp_path / "uploads",
            "auth_signing_key": "test-signing-key-that-is-at-least-32-chars",
            "auth_bootstrap_admin_username": "test-admin",
            "auth_bootstrap_admin_password": "test-password-123",
            "auth_demo_officer_username": "test-officer",
            "auth_demo_officer_password": "test-password-123",
        }
        settings_values.update(overrides)
        settings = Settings(
            **settings_values,
        )
        return AuthenticatedTestClient(
            create_app(settings),
            authenticated=authenticated,
            role=role,
        ), settings

    return build_client


@pytest.fixture
def client(client_factory) -> Iterator[TestClient]:
    test_client, _settings = client_factory()
    with test_client:
        yield test_client


@pytest.fixture
def adjudication_input_factory():
    def build(**overrides) -> AdjudicationInput:
        values = {
            "policy_plan": Plan.FAMILY,
            "admission_date": date(2027, 1, 1),
            "discharge_date": date(2027, 1, 1),
            "discharge_summary_text": "Day-care treatment",
            "diagnosis": "acute infection",
            "line_items": (
                BillLineItem("Hospital pharmacy", LineCategory.PHARMACY, Decimal("10000")),
            ),
            "gross_amount": Decimal("10000"),
            "policy_start_date": date(2025, 1, 1),
            "continuous_coverage": True,
            "continuous_coverage_start_date": None,
            "illness_onset_date": date(2027, 1, 1),
            "is_accident": False,
            "age_at_admission": 50,
            "sum_insured": Decimal("500000"),
            "available_sum_insured": Decimal("500000"),
            "room_type": None,
            "room_days": None,
            "cataract_eye_count": None,
            "daycare_procedure_covered": True,
            "network_status": True,
            "cosmetic_treatment": False,
            "self_inflicted_injury": False,
            "treatment_outside_india": False,
            "documents_consistent": True,
        }
        values.update(overrides)
        return AdjudicationInput(**values)

    return build
