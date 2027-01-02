"""Make one bounded HTTP request. The caller decides whether to try again."""

import contextlib
import io
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urljoin, urlsplit

import requests
import urllib3

from daily_news.collection.config import LOOPBACK_HOSTS

USER_AGENT = "Mozilla/5.0 (compatible; DailyNewsCollector/1.0)"
CONNECT_AND_READ_TIMEOUT_SECONDS = (5, 15)
MAX_DOWNLOAD_SECONDS = 60
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 4
MAX_ATTEMPTS = 3
MAX_RETRY_WAIT_SECONDS = 30
TEMPORARY_STATUSES = (429, 500, 502, 503, 504)
REQUEST_ERRORS = (ValueError, requests.RequestException, urllib3.exceptions.HTTPError, socket.gaierror)


@dataclass
class Download:
    body: bytes = b""
    error: str | None = None
    temporary: bool = False
    retry_after_seconds: int | None = None
    redirect_url: str | None = None
    content_type: str = ""

    def wait_seconds(self, attempt: int) -> int:
        """How long to wait after this attempt failed."""
        wait_seconds = 2 ** (attempt - 1) if self.retry_after_seconds is None else self.retry_after_seconds
        return min(wait_seconds, MAX_RETRY_WAIT_SECONDS)


def download(url: str, headers: dict[str, str]) -> Download:
    deadline, origin = time.monotonic() + MAX_DOWNLOAD_SECONDS, urlsplit(url)[:2]
    source_is_local = urlsplit(url).hostname in LOOPBACK_HOSTS
    for _ in range(MAX_REDIRECTS + 1):
        # A source's own headers stay with its own host.
        own_headers = headers if urlsplit(url)[:2] == origin else {}
        response = request_once(url, own_headers, deadline)
        if not response.redirect_url:
            return response
        url = response.redirect_url
        refusal = refuse_address(url, source_is_local)
        if refusal:
            return refusal
    return Download(error="too many redirects")


def request_once(
    url: str,
    headers: dict[str, str],
    deadline: float,
    *,
    payload: dict | None = None,
    timeout_seconds: tuple[float, float] = CONNECT_AND_READ_TIMEOUT_SECONDS,
) -> Download:
    """Send one request and follow nothing. `deadline` is a time.monotonic() value. A payload is posted as JSON."""
    try:
        with requests.request(
            "GET" if payload is None else "POST",
            url,
            headers={"User-Agent": USER_AGENT, **headers},
            json=payload,
            timeout=timeout_seconds,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.is_redirect:
                # Python reads headers as latin-1, but letters in an address are sent as UTF-8.
                location = response.headers["Location"].encode("latin-1").decode("utf-8")
                return Download(redirect_url=urljoin(url, location))
            if not response.ok:
                wait = response.headers.get("Retry-After", "")
                # Python refuses to read thousands of digits, and nine are already longer than any wait.
                return Download(
                    error=f"HTTP {response.status_code}",
                    temporary=response.status_code in TEMPORARY_STATUSES,
                    retry_after_seconds=int(wait[:9]) if wait.isdecimal() else None,
                )
            # iter_content would wait for a full chunk, and decoding on the way for the first decoded byte.
            # A slow trickle would then never reach the deadline.
            encoded = _receive(response.raw, deadline)
            if encoded.error:
                return encoded
            encoding = {"Content-Encoding": response.headers.get("Content-Encoding", "")}
            received = urllib3.HTTPResponse(io.BytesIO(encoded.body), encoding, preload_content=False)
            decoded = _read_body(lambda: received.read(65536, decode_content=True), deadline)
            decoded.content_type = response.headers.get("Content-Type", "")
            return decoded
    except REQUEST_ERRORS as error:
        return _failure(error)


def _receive(raw: urllib3.HTTPResponse, deadline: float) -> Download:
    """The body as it was sent. The read timeout starts again at every byte, and one read can wait for a whole
    chunk size or trailer, so a timer ends the connection at the deadline."""
    cut_off = threading.Event()

    def cut() -> None:
        cut_off.set()
        with contextlib.suppress(OSError, RuntimeError, ValueError):  # The connection has already ended.
            raw.shutdown()

    timer = threading.Timer(deadline - time.monotonic(), cut)
    timer.start()
    try:
        received = _read_body(lambda: raw.read1(65536, decode_content=False), deadline)
    except Exception:  # A connection that ends during a read fails in many ways.
        if not cut_off.is_set():
            raise
    finally:
        timer.cancel()
    # After the cut, half a body can look complete.
    return Download(error="response too slow") if cut_off.is_set() else received


def _read_body(read: Callable[[], bytes], deadline: float) -> Download:
    """Everything `read` gives, piece by piece, within the limits on size and time."""
    body = bytearray()
    while chunk := read():
        body += chunk
        if len(body) > MAX_DOWNLOAD_BYTES:
            return Download(error="response too large")
        if time.monotonic() > deadline:
            return Download(error="response too slow")
    return Download(bytes(body))


def refuse_address(
    url: str,
    source_is_local: bool,
    approved_hosts: list[str] | None = None,
    reason: str = "redirect to an address that is not allowed",
) -> Download | None:
    """The failure when this address may not be requested, or None. Without approved hosts any public one will do."""
    try:
        if _may_follow(url, source_is_local, approved_hosts):
            return None
    except REQUEST_ERRORS as error:
        return _failure(error)
    return Download(error=reason)


def _failure(error: Exception) -> Download:
    # An error's message can hold a private feed address, so only the kind of failure is kept.
    # A malformed address or header is a ValueError and stays malformed. Some of these are request errors too.
    return Download(error=type(error).__name__, temporary=not isinstance(error, ValueError))


def _may_follow(url: str, source_is_local: bool, approved_hosts: list[str] | None = None) -> bool:
    """A redirect may lead only to a public https address. A source on this machine may also stay on it."""
    # Read as requests will send it: urlsplit alone can find another host in the same address.
    target = urlsplit(requests.Request("GET", url).prepare().url)
    host = target.hostname or ""
    if approved_hosts is not None and not any(host == name or host.endswith("." + name) for name in approved_hosts):
        return False
    if target.scheme != "https" and not source_is_local:
        return False
    found = socket.getaddrinfo(target.hostname, None, type=socket.SOCK_STREAM)
    addresses = [ip_address(address[0]) for *_, address in found]
    # An IPv4 address can also be written inside an IPv6 one.
    addresses = [getattr(address, "ipv4_mapped", None) or address for address in addresses]
    if source_is_local and all(address.is_loopback for address in addresses):
        return True
    return target.scheme == "https" and all(address.is_global for address in addresses)
