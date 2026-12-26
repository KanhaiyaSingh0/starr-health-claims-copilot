"""SSRF-resistant, size-bounded remote document downloads."""

import http.client
import ipaddress
import queue
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

_DNS_LOOKUP_SLOTS = threading.BoundedSemaphore(4)


class RemoteFileError(ValueError):
    """A URL or its remote response is not safe to ingest."""


@dataclass(frozen=True)
class RemoteFile:
    filename: str
    content: bytes


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self,
        host: str,
        port: int,
        family: int,
        sockaddr: tuple,
        deadline: float,
    ):
        super().__init__(host, port)
        self._family = family
        self._sockaddr = sockaddr
        self._deadline = deadline

    def connect(self) -> None:
        sock = socket.socket(self._family, socket.SOCK_STREAM)
        sock.settimeout(max(0.1, self._deadline - time.monotonic()))
        sock.connect(self._sockaddr)
        self.sock = sock


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        port: int,
        family: int,
        sockaddr: tuple,
        deadline: float,
    ):
        super().__init__(host, port, context=ssl.create_default_context())
        self._family = family
        self._sockaddr = sockaddr
        self._deadline = deadline

    def connect(self) -> None:
        sock = socket.socket(self._family, socket.SOCK_STREAM)
        sock.settimeout(max(0.1, self._deadline - time.monotonic()))
        sock.connect(self._sockaddr)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _parse_public_url(url: str) -> tuple[str, int]:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as error:
        raise RemoteFileError("Invalid remote file URL") from error

    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise RemoteFileError("Only public HTTP(S) file URLs are accepted")

    hostname = parsed.hostname.rstrip(".").lower()
    expected_port = 443 if parsed.scheme == "https" else 80
    if port is not None and port != expected_port:
        raise RemoteFileError("Remote file URLs may use only standard HTTP(S) ports")
    if hostname in {
        "localhost",
        "metadata.google.internal",
        "metadata",
        "instance-data",
    } or hostname.endswith(".localhost"):
        raise RemoteFileError("Private and metadata hosts are not allowed")

    return hostname, expected_port


def _public_targets(
    url: str,
    *,
    timeout_seconds: float = 15,
) -> tuple[str, int, list[tuple[int, tuple]]]:
    hostname, expected_port = _parse_public_url(url)
    if not _DNS_LOOKUP_SLOTS.acquire(timeout=timeout_seconds):
        raise RemoteFileError("Remote file host resolution timed out")
    result_queue: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)
    resolver = socket.getaddrinfo

    def resolve() -> None:
        try:
            result_queue.put(
                (
                    True,
                    resolver(
                        hostname,
                        expected_port,
                        type=socket.SOCK_STREAM,
                    ),
                )
            )
        except Exception as error:
            result_queue.put((False, error))
        finally:
            _DNS_LOOKUP_SLOTS.release()

    threading.Thread(target=resolve, daemon=True).start()
    try:
        succeeded, records_or_error = result_queue.get(timeout=timeout_seconds)
    except queue.Empty as error:
        raise RemoteFileError("Remote file host resolution timed out") from error
    if not succeeded:
        if not isinstance(records_or_error, Exception):
            raise RemoteFileError("Remote file host could not be resolved")
        raise RemoteFileError(
            "Remote file host could not be resolved"
        ) from records_or_error
    if not isinstance(records_or_error, list):
        raise RemoteFileError("Remote file host returned invalid address records")
    records = records_or_error
    if not records:
        raise RemoteFileError("Remote file host has no address records")

    targets: list[tuple[int, tuple]] = []
    for family, _socktype, _protocol, _canonical_name, sockaddr in records:
        try:
            address = ipaddress.ip_address(sockaddr[0])
        except ValueError as error:
            raise RemoteFileError("Remote host resolved to an invalid address") from error
        if not address.is_global:
            raise RemoteFileError("Private, local, and metadata addresses are not allowed")
        target = (family, sockaddr)
        if target not in targets:
            targets.append(target)
    return hostname, expected_port, targets


def validate_remote_url(url: str) -> None:
    """Validate URL syntax and reject literal private destinations before queueing."""
    hostname, _port = _parse_public_url(url)
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return
    if not address.is_global:
        raise RemoteFileError("Private, local, and metadata addresses are not allowed")


def download_remote_file(
    url: str,
    *,
    max_bytes: int,
    timeout_seconds: float,
) -> RemoteFile:
    deadline = time.monotonic() + timeout_seconds
    hostname, port, targets = _public_targets(
        url,
        timeout_seconds=timeout_seconds,
    )
    if time.monotonic() >= deadline:
        raise RemoteFileError("Remote file download timed out")
    parsed = urlsplit(url)
    request_target = parsed.path or "/"
    if parsed.query:
        request_target += f"?{parsed.query}"
    filename = PurePosixPath(unquote(parsed.path)).name
    if not filename:
        raise RemoteFileError("Remote file URL must include a filename")

    last_error: Exception | None = None
    for family, sockaddr in targets:
        if parsed.scheme == "https":
            connection = _PinnedHTTPSConnection(
                hostname,
                port,
                family,
                sockaddr,
                deadline,
            )
        else:
            connection = _PinnedHTTPConnection(
                hostname,
                port,
                family,
                sockaddr,
                deadline,
            )
        connection.timeout = timeout_seconds
        try:
            connection.request(
                "GET",
                request_target,
                headers={"User-Agent": "StarrClaimsCopilot/1.0"},
            )
            response = connection.getresponse()
            if 300 <= response.status < 400:
                raise RemoteFileError("Remote file redirects are not allowed")
            if response.status != 200:
                raise RemoteFileError(
                    f"Remote file server returned HTTP {response.status}"
                )
            content_length = response.getheader("Content-Length")
            if content_length is not None:
                try:
                    if int(content_length) > max_bytes:
                        raise RemoteFileError("Remote file exceeds the configured size limit")
                except ValueError as error:
                    if isinstance(error, RemoteFileError):
                        raise
                    raise RemoteFileError("Remote file has an invalid Content-Length") from error

            chunks: list[bytes] = []
            downloaded = 0
            while True:
                if time.monotonic() >= deadline:
                    raise RemoteFileError("Remote file download timed out")
                if connection.sock is not None:
                    connection.sock.settimeout(max(0.1, deadline - time.monotonic()))
                chunk = response.read(min(64 * 1024, max_bytes + 1 - downloaded))
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    raise RemoteFileError("Remote file exceeds the configured size limit")
                chunks.append(chunk)
            return RemoteFile(filename=filename, content=b"".join(chunks))
        except RemoteFileError:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError) as error:
            last_error = error
        finally:
            connection.close()

    raise RemoteFileError("Could not connect to the public file host") from last_error
