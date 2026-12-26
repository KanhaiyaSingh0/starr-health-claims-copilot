"""SQLAlchemy engine and session helpers."""

from functools import lru_cache
from pathlib import Path
from typing import Iterator

from fastapi import Request
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import Settings
from backend.app.db.base import Base
from backend.app.db import models  # noqa: F401
from backend.app.modules.policy.ingestion import ingest_policy_directory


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


def initialize_database(settings: Settings) -> None:
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
        Path(url.database).resolve().parent.mkdir(parents=True, exist_ok=True)
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=get_engine(settings.database_url))
    with get_session_factory(settings.database_url)() as session:
        ingest_policy_directory(session, settings.policy_source_dir)


def get_db(request: Request) -> Iterator[Session]:
    settings: Settings = request.app.state.settings
    session = get_session_factory(settings.database_url)()
    try:
        yield session
    finally:
        session.close()
