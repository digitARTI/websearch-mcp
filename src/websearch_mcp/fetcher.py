import asyncio
import re
from urllib.parse import urljoin

import httpx
import pypdf
import trafilatura

from .passages import select_passages
from .safety import BlockedAddress, check_public

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_URLS = 5
MAX_REDIRECTS = 5
MAX_BYTES = 10 * 1024 * 1024
TOTAL_BUDGET = 12000
DEFAULT_CHARS = 4000
QUERY_CHARS = 1500
URL_TIMEOUT_S = 15
REDIRECT_CODES = {301, 302, 303, 307, 308}
HTML_TYPES = {"text/html", "application/xhtml+xml"}


class FetchError(Exception):
    """Per-URL failure with a ready-to-print reason."""


def _error_block(url: str, reason: str) -> str:
    return f"== {url} ==\nerror: {reason}"


def _validate(urls, max_chars, offset, query=None) -> str | None:
    if not isinstance(urls, list) or not 1 <= len(urls) <= MAX_URLS:
        return f"Error: 1 to {MAX_URLS} URLs required."
    if max_chars <= 0:
        return "Error: max_chars must be greater than 0."
    if offset < 0:
        return "Error: offset must not be negative."
    if query and offset > 0:
        return "Error: offset cannot be used with query."
    return None


def _check_url(url) -> None:
    """Per-URL syntax check; raises FetchError with the reason."""
    try:
        parsed = httpx.URL(url)
    except Exception:
        raise FetchError("invalid URL") from None
    if parsed.scheme not in ("http", "https"):
        raise FetchError("unsupported scheme")
    if not parsed.host:
        raise FetchError("invalid URL")


def is_fetchable(url) -> bool:
    """True if `_check_url` accepts the URL (syntax only, no network)."""
    try:
        _check_url(url)
    except FetchError:
        return False
    return True


async def _download(client, url, resolver):
    """Follow redirects by hand, vetting every hop BEFORE it is requested."""
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        # Check exactly what httpx will connect to (IDNA2008 punycode), not the
        # Unicode form, which getaddrinfo would re-encode with IDNA2003.
        host = httpx.URL(current).raw_host.decode("ascii")
        try:
            await check_public(host, resolver)
        except BlockedAddress:
            raise FetchError("non-public address") from None
        async with client.stream(
            "GET", current, headers={"User-Agent": USER_AGENT}, follow_redirects=False
        ) as resp:
            location = resp.headers.get("location")
            if resp.status_code in REDIRECT_CODES and location:
                if hop == MAX_REDIRECTS:
                    raise FetchError("too many redirects")
                current = urljoin(str(resp.url), location)
                if httpx.URL(current).scheme not in ("http", "https"):
                    raise FetchError("unsupported scheme")
                continue
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            declared = resp.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_BYTES:
                raise FetchError("response over 10 MB")
            chunks, size = [], 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise FetchError("response over 10 MB")
                chunks.append(chunk)
            return (
                str(resp.url),
                resp.status_code,
                ctype,
                resp.headers.get("content-type", ""),
                b"".join(chunks),
            )
    raise FetchError("too many redirects")  # pragma: no cover


def _decode(body: bytes, content_type_header: str) -> str:
    m = re.search(r"charset=([\w.-]+)", content_type_header, re.I)
    for enc in ([m.group(1)] if m else []) + ["utf-8"]:
        try:
            return body.decode(enc, errors="replace")
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace")  # pragma: no cover


def _extract_html(body: bytes) -> tuple[str, dict]:
    text = trafilatura.extract(body, output_format="txt", with_metadata=False)
    if not text or not text.strip():
        text = trafilatura.html2txt(body)
    meta = trafilatura.extract_metadata(body)
    info = {}
    if meta is not None:
        info = {
            "title": meta.title,
            "author": meta.author,
            "date": meta.date,
            "lang": meta.language,
        }
    return text or "", info


def _extract_pdf(body: bytes) -> str:
    import io

    reader = pypdf.PdfReader(io.BytesIO(body))
    return "\n\n".join((page.extract_text() or "") for page in reader.pages)


async def _fetch_one(
    client, url, max_chars, offset, resolver, query=None
) -> tuple[str, bool]:
    """Return (block, ok); ok is False for an error block or a non-2xx page
    (the page text is still shown, but must not be cached)."""
    try:
        _check_url(url)
        async with asyncio.timeout(URL_TIMEOUT_S):
            final_url, status, ctype, raw_ctype, body = await _download(client, url, resolver)
            info: dict = {}
            if ctype in HTML_TYPES:
                text, info = await asyncio.to_thread(_extract_html, body)
            elif ctype == "application/pdf":
                text = await asyncio.to_thread(_extract_pdf, body)
            elif ctype.startswith("text/") or ctype == "application/json":
                text = _decode(body, raw_ctype)
            else:
                raise FetchError(f"unsupported content type {ctype or 'unknown'}")
            text = text.strip()
            if not text:
                raise FetchError("no extractable text")
    except FetchError as e:
        return _error_block(url, str(e)), False
    except (TimeoutError, httpx.TimeoutException):
        return _error_block(url, "timeout"), False
    except Exception as e:  # httpx errors, gaierror, pypdf errors: stay bound to this URL
        return _error_block(url, type(e).__name__), False

    ok = 200 <= status < 300
    cap = max_chars  # already clamped by the caller to the per-page budget
    if query:
        chunk, k, n = select_passages(text, query, cap)
        meta = [f"{k_}={info[k_]}" for k_ in ("title", "author", "date", "lang") if info.get(k_)]
        meta.append(f"words={len(text.split())}")
        meta.append(f"passages={k}/{n}")
        return f"== {final_url} (status {status}) ==\n{' '.join(meta)}\n\n{chunk}", ok
    if offset >= len(text):
        return (
            f"== {final_url} (status {status}) ==\noffset past end (len={len(text)})",
            ok,
        )
    chunk = text[offset : offset + cap]
    meta = [f"{k}={info[k]}" for k in ("title", "author", "date", "lang") if info.get(k)]
    meta.append(f"words={len(text.split())}")
    if offset + len(chunk) < len(text):
        meta.append(f"truncated=true next_offset={offset + len(chunk)}")
    return f"== {final_url} (status {status}) ==\n{' '.join(meta)}\n\n{chunk}", ok


async def fetch_with_meta(
    client: httpx.AsyncClient,
    urls: list[str],
    max_chars: int | None = None,
    offset: int = 0,
    query: str | None = None,
    resolver=None,
) -> tuple[str, bool]:
    """Return (text, cacheable). Not cacheable on call-level errors, any URL error
    or any non-2xx page.

    max_chars=None means 4000 (1500 per page with a query)."""
    if isinstance(query, str) and not query.strip():
        query = None
    if max_chars is None:
        max_chars = QUERY_CHARS if query else DEFAULT_CHARS
    error = _validate(urls, max_chars, offset, query)
    if error:
        return error, False
    cap = min(max_chars, TOTAL_BUDGET // len(urls))
    results = await asyncio.gather(
        *(_fetch_one(client, u, cap, offset, resolver, query) for u in urls)
    )
    return "\n\n".join(b for b, _ in results), all(ok for _, ok in results)


async def fetch_page(
    client: httpx.AsyncClient, url: str, query: str, budget: int, resolver=None
) -> tuple[str, bool]:
    """One-URL query-focused fetch; same block format as `fetch`. Returns (block, ok)."""
    return await _fetch_one(client, url, budget, 0, resolver, query)


async def run_fetch(*args, **kwargs) -> str:
    return (await fetch_with_meta(*args, **kwargs))[0]
