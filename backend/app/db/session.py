"""SQLAlchemy engine and session helpers."""

from functools import lru_cache
from pathlib import Path
from typing import Iterator

from fastapi import Request
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import Settings
from backend.app.core.object_storage import policy_key_from_reference
from backend.app.db.base import Base
from backend.app.db import models  # noqa: F401
from backend.app.db.models import Document, PolicySource
from backend.app.modules.policy.ingestion import ingest_policy_sources


@lru_cache
def get_engine(database_url: str):
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    connect_args = (
        {"check_same_thread": False}
        if url.get_backend_name() == "sqlite"
        else {}
    )
    return create_engine(url, connect_args=connect_args, pool_pre_ping=True)


@lru_cache
def get_session_factory(database_url: str) -> sessionmaker[Session]:
    return sessionmaker(
        bind=get_engine(database_url),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def validate_storage_references(session: Session, settings: Settings) -> None:
    """Fail startup rather than interpreting local paths as object keys."""
    if settings.object_storage_backend != "s3":
        return

    claim_prefix = f"{settings.object_storage_prefix}/claims/"
    invalid_documents = sum(
        not storage_path.startswith(claim_prefix)
        for storage_path in session.scalars(select(Document.storage_path))
    )
    invalid_policies = 0
    for source_reference in session.scalars(
        select(PolicySource.source_reference)
    ):
        try:
            policy_key_from_reference(source_reference, settings)
        except ValueError:
            invalid_policies += 1

    if invalid_documents or invalid_policies:
        raise RuntimeError(
            "Storage migration required before enabling S3: "
            f"{invalid_documents} document and {invalid_policies} policy references "
            "do not point into the configured object-storage bucket and prefixes. "
            "Migrate and verify those objects, or keep OBJECT_STORAGE_BACKEND=local."
        )


def initialize_database(settings: Settings) -> None:
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
        Path(url.database).resolve().parent.mkdir(parents=True, exist_ok=True)
    if settings.object_storage_backend == "local":
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=get_engine(settings.database_url))
    with get_session_factory(settings.database_url)() as session:
        validate_storage_references(session, settings)
        ingest_policy_sources(session, settings)


def get_db(request: Request) -> Iterator[Session]:
    settings: Settings = request.app.state.settings
    session = get_session_factory(settings.database_url)()
    try:
        yield session
    finally:
        session.close()
