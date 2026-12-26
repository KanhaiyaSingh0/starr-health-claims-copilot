"""S3-compatible object storage operations used by claim and policy files."""

import asyncio
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.app.core.config import Settings

logger = logging.getLogger(__name__)
_ResultT = TypeVar("_ResultT")


class ObjectStorageError(RuntimeError):
    """An object-storage operation failed without exposing provider details."""


class ObjectTooLargeError(ObjectStorageError):
    """An object exceeded a caller-supplied download limit."""


_READ_CHUNK_SIZE = 64 * 1024


async def _run_in_thread(
    operation: str,
    function: Callable[..., _ResultT],
    *args: Any,
    **kwargs: Any,
) -> _ResultT:
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        except Exception as error:
            logger.error(
                "object_storage_operation_failed_after_cancellation",
                extra={"operation": operation, "error_type": type(error).__name__},
            )
        raise


@lru_cache(maxsize=4)
def _create_client(
    endpoint_url: str,
    access_key_id: str,
    secret_access_key: str,
    region: str,
) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        region_name=region,
        config=Config(
            connect_timeout=5,
            read_timeout=15,
            retries={"max_attempts": 2, "mode": "standard"},
            s3={"addressing_style": "path"},
        ),
    )


def _client(settings: Settings) -> Any:
    access_key_id = settings.object_storage_access_key_id
    secret_access_key = settings.object_storage_secret_access_key
    endpoint_url = settings.object_storage_endpoint_url
    if (
        settings.object_storage_backend != "s3"
        or not endpoint_url
        or not settings.object_storage_bucket
        or access_key_id is None
        or secret_access_key is None
    ):
        raise ObjectStorageError("S3 object storage is not fully configured")
    return _create_client(
        endpoint_url,
        access_key_id.get_secret_value(),
        secret_access_key.get_secret_value(),
        settings.object_storage_region,
    )


def _bucket(settings: Settings) -> str:
    if not settings.object_storage_bucket:
        raise ObjectStorageError("S3 object storage bucket is not configured")
    return settings.object_storage_bucket


def _validate_key(key: str) -> None:
    if (
        not key
        or key.startswith("/")
        or "\\" in key
        or any(part in {".", ".."} for part in key.split("/"))
    ):
        raise ValueError("Unsafe object-storage key")


def claim_object_key(
    settings: Settings,
    claim_id: str,
    document_id: str,
    extension: str,
) -> str:
    return (
        f"{settings.object_storage_prefix}/claims/"
        f"{claim_id}/{document_id}{extension}"
    )


def policy_object_prefix(settings: Settings) -> str:
    return f"{settings.object_storage_prefix}/policies/"


def policy_source_reference(settings: Settings, key: str) -> str:
    _validate_key(key)
    return f"s3://{_bucket(settings)}/{key}"


def policy_key_from_reference(source_reference: str, settings: Settings) -> str:
    parsed = urlsplit(source_reference)
    key = parsed.path.lstrip("/")
    expected_prefix = policy_object_prefix(settings)
    if parsed.scheme != "s3" or parsed.netloc != _bucket(settings):
        raise ValueError("Policy source does not belong to the configured bucket")
    _validate_key(key)
    if not key.startswith(expected_prefix):
        raise ValueError("Policy source is outside the configured policy prefix")
    return key


def upload_file(
    settings: Settings,
    key: str,
    path: Path,
    content_type: str,
) -> None:
    _validate_key(key)
    try:
        with path.open("rb") as source:
            _client(settings).upload_fileobj(
                source,
                _bucket(settings),
                key,
                ExtraArgs={"ContentType": content_type},
            )
    except (BotoCoreError, ClientError, OSError) as error:
        raise ObjectStorageError("Object storage upload failed") from error


async def upload_file_async(
    settings: Settings,
    key: str,
    path: Path,
    content_type: str,
) -> None:
    await _run_in_thread(
        "upload",
        upload_file,
        settings,
        key,
        path,
        content_type,
    )


def _check_content_length(response: dict[str, Any], max_bytes: int | None) -> None:
    if max_bytes is not None and max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    content_length = response.get("ContentLength")
    if (
        max_bytes is not None
        and isinstance(content_length, int)
        and content_length > max_bytes
    ):
        raise ObjectTooLargeError("Stored object exceeds the configured size limit")


def download_file(
    settings: Settings,
    key: str,
    destination: Path,
    *,
    max_bytes: int | None = None,
) -> None:
    _validate_key(key)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        response = _client(settings).get_object(Bucket=_bucket(settings), Key=key)
        body = response["Body"]
        try:
            _check_content_length(response, max_bytes)
            total = 0
            with destination.open("wb") as target:
                while True:
                    read_size = _READ_CHUNK_SIZE
                    if max_bytes is not None:
                        read_size = min(read_size, max_bytes - total + 1)
                    chunk = body.read(read_size)
                    if not chunk:
                        break
                    total += len(chunk)
                    if max_bytes is not None and total > max_bytes:
                        raise ObjectTooLargeError(
                            "Stored object exceeds the configured size limit"
                        )
                    target.write(chunk)
        finally:
            body.close()
    except ObjectTooLargeError:
        destination.unlink(missing_ok=True)
        raise
    except (BotoCoreError, ClientError, OSError) as error:
        destination.unlink(missing_ok=True)
        raise ObjectStorageError("Object storage download failed") from error


async def download_file_async(
    settings: Settings,
    key: str,
    destination: Path,
    *,
    max_bytes: int | None = None,
) -> None:
    await _run_in_thread(
        "download",
        download_file,
        settings,
        key,
        destination,
        max_bytes=max_bytes,
    )


def read_object(settings: Settings, key: str) -> bytes:
    return _read_object(settings, key, max_bytes=None)


def read_object_limited(settings: Settings, key: str, max_bytes: int) -> bytes:
    return _read_object(settings, key, max_bytes=max_bytes)


def _read_object(
    settings: Settings,
    key: str,
    *,
    max_bytes: int | None,
) -> bytes:
    _validate_key(key)
    try:
        response = _client(settings).get_object(Bucket=_bucket(settings), Key=key)
        body = response["Body"]
        try:
            _check_content_length(response, max_bytes)
            chunks: list[bytes] = []
            total = 0
            while True:
                read_size = _READ_CHUNK_SIZE
                if max_bytes is not None:
                    read_size = min(read_size, max_bytes - total + 1)
                chunk = body.read(read_size)
                if not chunk:
                    break
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise ObjectTooLargeError(
                        "Stored object exceeds the configured size limit"
                    )
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            body.close()
    except ObjectTooLargeError:
        raise
    except (BotoCoreError, ClientError, OSError, KeyError) as error:
        raise ObjectStorageError("Object storage read failed") from error


def delete_object(settings: Settings, key: str) -> None:
    _validate_key(key)
    try:
        _client(settings).delete_object(Bucket=_bucket(settings), Key=key)
    except (BotoCoreError, ClientError) as error:
        raise ObjectStorageError("Object storage delete failed") from error


async def delete_object_async(settings: Settings, key: str) -> None:
    await _run_in_thread("delete", delete_object, settings, key)


def list_objects(settings: Settings, prefix: str) -> list[str]:
    _validate_key(prefix.rstrip("/"))
    try:
        paginator = _client(settings).get_paginator("list_objects_v2")
        keys = [
            item["Key"]
            for page in paginator.paginate(Bucket=_bucket(settings), Prefix=prefix)
            for item in page.get("Contents", [])
            if isinstance(item.get("Key"), str)
        ]
    except (BotoCoreError, ClientError, KeyError) as error:
        raise ObjectStorageError("Object storage listing failed") from error
    return sorted(keys)


def check_bucket_access(settings: Settings) -> None:
    try:
        _client(settings).head_bucket(Bucket=_bucket(settings))
    except (BotoCoreError, ClientError) as error:
        raise ObjectStorageError("Object storage bucket is unavailable") from error
