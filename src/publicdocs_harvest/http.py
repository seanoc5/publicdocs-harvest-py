"""Tiny stdlib HTTP helpers (no third-party dependencies)."""

from __future__ import annotations

import http.client
import time
import urllib.error
import urllib.request
import uuid

USER_AGENT = "publicdocs-harvest/0.1 (+https://github.com/seanoc5/publicdocs-harvest-py)"


class HttpError(RuntimeError):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} from {url}: {body[:500]}")
        self.status = status


def get(url: str, timeout: int = 120, retries: int = 3, headers: dict[str, str] | None = None,
        retry_429: bool = True) -> bytes:
    """GET ``url``, retrying transient failures (connection errors, dropped/short reads, timeouts, HTTP 429 and 5xx).

    ``headers`` are sent in addition to the project User-Agent. ``retry_429=False`` raises ``HttpError``
    at once on 429 (for APIs where it means a used-up quota rather than a brief throttle).

    Other HTTP errors (404, 403, 410, ...) raise ``HttpError`` immediately. When retries are
    exhausted the last failure is raised (``HttpError`` or ``RuntimeError``).
    """
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    last: Exception | None = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            err = HttpError(e.code, e.read().decode("utf-8", "replace"), url)
            if (e.code == 429 and not retry_429) or (e.code != 429 and e.code < 500):
                raise err from None
            last = err
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
            last = e
        if attempt < retries - 1:
            time.sleep(2 * (attempt + 1))
    if isinstance(last, HttpError):
        raise last
    raise RuntimeError(f"GET failed after {retries} attempts: {url}: {last}")


def post(url: str, data: bytes, headers: dict[str, str], timeout: int = 300) -> bytes:
    req = urllib.request.Request(url, data=data, method="POST", headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", "replace"), url) from None


def multipart(fields: dict[str, str], files: list[tuple[str, str, bytes, str]]) -> tuple[bytes, str]:
    """Encode form fields plus (field, filename, bytes, content-type) files; returns (body, content-type)."""
    boundary = uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'.encode()
        out += v.encode() + b"\r\n"
    for field, filename, body, ctype in files:
        out += (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode()
        out += body + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"
