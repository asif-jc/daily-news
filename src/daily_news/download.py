"""Make one bounded HTTP request. The caller decides whether to try again."""

import socket
import time
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urljoin, urlsplit

import requests

from .config import LOOPBACK_HOSTS

USER_AGENT = "Mozilla/5.0 (compatible; DailyNewsCollector/1.0)"
CONNECT_AND_READ_TIMEOUT_SECONDS = (5, 15)
MAX_DOWNLOAD_SECONDS = 60
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 4
TEMPORARY_STATUSES = (429, 500, 502, 503, 504)


@dataclass
class Download:
    body: bytes = b""
    error: str | None = None
    temporary: bool = False
    retry_after_seconds: int | None = None


def download(url: str, headers: dict[str, str]) -> Download:
    started, origin = time.monotonic(), urlsplit(url)[:2]
    source_is_local = urlsplit(url).hostname in LOOPBACK_HOSTS
    try:
        for _ in range(MAX_REDIRECTS + 1):
            # A source's own headers stay with its own host.
            own_headers = headers if urlsplit(url)[:2] == origin else {}
            with requests.get(
                url,
                headers={"User-Agent": USER_AGENT, **own_headers},
                timeout=CONNECT_AND_READ_TIMEOUT_SECONDS,
                allow_redirects=False,
                stream=True,
            ) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    if not _may_follow(url, source_is_local):
                        return Download(error="redirect to an address that is not allowed")
                    continue
                if not response.ok:
                    wait = response.headers.get("Retry-After", "")
                    # Python refuses to read thousands of digits, and nine are already longer than any wait.
                    return Download(
                        error=f"HTTP {response.status_code}",
                        temporary=response.status_code in TEMPORARY_STATUSES,
                        retry_after_seconds=int(wait[:9]) if wait.isdecimal() else None,
                    )
                body = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    body += chunk
                    if len(body) > MAX_DOWNLOAD_BYTES:
                        return Download(error="response too large")
                    if time.monotonic() - started > MAX_DOWNLOAD_SECONDS:
                        return Download(error="response too slow")
                return Download(bytes(body))
        return Download(error="too many redirects")
    # An error's message can hold a private feed address, so only the kind of failure is kept.
    except ValueError as error:  # A malformed address or header stays malformed. Some of these are request errors too.
        return Download(error=type(error).__name__)
    except (requests.RequestException, socket.gaierror) as error:
        return Download(error=type(error).__name__, temporary=True)


def _may_follow(url: str, source_is_local: bool) -> bool:
    """A redirect may lead only to a public https address. A source on this machine may also stay on it."""
    # Read as requests will send it: urlsplit alone can find another host in the same address.
    target = urlsplit(requests.Request("GET", url).prepare().url)
    if target.scheme != "https" and not source_is_local:
        return False
    found = socket.getaddrinfo(target.hostname, None, type=socket.SOCK_STREAM)
    addresses = [ip_address(address[0]) for *_, address in found]
    # An IPv4 address can also be written inside an IPv6 one.
    addresses = [getattr(address, "ipv4_mapped", None) or address for address in addresses]
    if source_is_local and all(address.is_loopback for address in addresses):
        return True
    return target.scheme == "https" and all(address.is_global for address in addresses)
