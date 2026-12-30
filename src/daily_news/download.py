"""Make one bounded HTTP request. The caller decides whether to try again."""

import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import requests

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
                    continue
                if not response.ok:
                    wait = response.headers.get("Retry-After", "")
                    return Download(
                        error=f"HTTP {response.status_code}",
                        temporary=response.status_code in TEMPORARY_STATUSES,
                        retry_after_seconds=int(wait) if wait.isdecimal() else None,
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
    except requests.RequestException as error:
        # Its message can hold a private feed address, so only the kind of failure is kept.
        return Download(error=type(error).__name__, temporary=True)
