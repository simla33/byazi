"""Optional HTTP metadata and site-preview image capture; no browser required."""
from __future__ import annotations

from http.client import HTTPException
from io import BytesIO
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import warnings

from PIL import Image, ImageOps


_HTML_LIMIT = 2 * 1024 * 1024
_IMAGE_LIMIT = 8 * 1024 * 1024
_IMAGE_PIXELS = 20_000_000
_THUMBNAIL_SIZE = (800, 600)
_TIMEOUT = 10
_READ_SECONDS = 30


class CaptureError(ValueError):
    """The requested page could not supply a safe bookmark title."""


def _validate_url(url: str) -> str:
    if not isinstance(url, str) or not url or any(ord(char) <= 32 or 127 <= ord(char) <= 159 for char in url):
        raise CaptureError("Capture requires an HTTP(S) URL without whitespace or control characters.")
    try:
        parts = urlsplit(url)
        port = parts.port
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            raise ValueError
        if parts.username is not None or parts.password is not None or "\\" in parts.netloc:
            raise ValueError
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise CaptureError("Capture requires a valid HTTP(S) URL without embedded credentials.") from None
    return url


class _WebRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        try:
            _validate_url(newurl)
        except CaptureError:
            response.close()
            raise
        return super().redirect_request(request, response, code, message, headers, newurl)

    def http_error_302(self, request, response, code, message, headers):
        location = headers.get("Location", headers.get("URI", ""))
        if any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in location):
            response.close()
            raise CaptureError("The server returned an unsafe redirect.")
        return super().http_error_302(request, response, code, message, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _download(url: str, limit: int, *, html: bool) -> tuple[bytes, str, str | None]:
    _validate_url(url)
    request = Request(url, headers={
        "User-Agent": "Byazi/0.1 (bookmark metadata capture)",
        "Accept": "text/html, application/xhtml+xml" if html else "image/*",
        "Accept-Encoding": "identity",
    })
    try:
        with build_opener(_WebRedirects()).open(request, timeout=_TIMEOUT) as response:
            final_url = _validate_url(response.geturl())
            if response.headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
                raise CaptureError("The server returned an unsupported compressed response.")
            content_type = response.headers.get_content_type()
            if html and response.headers.get("Content-Type") and content_type not in ("text/html", "application/xhtml+xml"):
                raise CaptureError("The URL did not return an HTML page.")
            size = response.headers.get("Content-Length")
            if size is not None:
                try:
                    too_large = int(size) > limit
                except ValueError:
                    raise CaptureError("The server returned an invalid response length.") from None
                if too_large:
                    raise CaptureError("The response exceeds the capture size limit.")
            deadline = time.monotonic() + _READ_SECONDS
            body = bytearray()
            while len(body) <= limit:
                if time.monotonic() > deadline:
                    raise CaptureError("The response exceeded the capture time limit.")
                chunk = response.read1(min(65536, limit + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
            if len(body) > limit:
                raise CaptureError("The response exceeds the capture size limit.")
            return bytes(body), final_url, response.headers.get_content_charset()
    except HTTPError as error:
        error.close()
        raise CaptureError(f"The server returned HTTP {error.code}.") from None
    except (URLError, OSError, HTTPException, UnicodeError, ValueError) as error:
        if isinstance(error, CaptureError):
            raise
        raise CaptureError("The URL could not be fetched; check the address and network connection.") from None


def _thumbnail(url: str, directory: Path) -> Path:
    body, _, _ = _download(url, _IMAGE_LIMIT, html=False)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(body)) as image:
                if image.width * image.height > _IMAGE_PIXELS:
                    raise CaptureError("The preview image exceeds the capture pixel limit.")
                image.load()
                with ImageOps.exif_transpose(image) as oriented:
                    oriented.thumbnail(_THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
                    with oriented.convert("RGBA" if "A" in oriented.getbands() or "transparency" in oriented.info else "RGB") as converted:
                        target = directory / "preview.png"
                        converted.save(target, format="PNG")
        return target
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
        if isinstance(error, CaptureError):
            raise
        raise CaptureError("The preview image could not be safely decoded or saved.") from None


def fetch_page(url: str, directory: Path, *, description: bool = True, thumbnail: bool = True) -> dict:
    """Fetch a page title, optional description, and optional PNG site preview.

    The original link is retained. Page/title errors abort capture; image errors
    are returned as warnings so a successfully fetched title remains usable.
    """
    url = _validate_url(url)
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        raise CaptureError(
            "URL capture needs the optional capture extra. Reinstall with "
            "uv tool install --force '/path/to/byazi[capture]' or "
            "pipx install --force '/path/to/byazi[capture]' (use your checkout path)."
        ) from None

    body, final_url, charset = _download(url, _HTML_LIMIT, html=True)
    page = BeautifulSoup(body, "html.parser", from_encoding=charset)
    metadata: dict[str, str] = {}
    for tag in page.find_all("meta"):
        key = tag.get("property") or tag.get("name")
        value = tag.get("content")
        if isinstance(key, str) and isinstance(value, str):
            value = " ".join(value.split())
            if value:
                metadata.setdefault(key.lower(), value)
    title = " ".join(page.title.get_text().split()) if page.title is not None else ""
    title = title or metadata.get("og:title", "") or metadata.get("twitter:title", "")
    if not title:
        raise CaptureError("The page has no title; create a title-only bookmark instead.")

    result = {"title": title, "link": url, "description": "", "thumbnail": None, "warnings": []}
    if description:
        result["description"] = metadata.get("description", "") or metadata.get("og:description", "") or metadata.get("twitter:description", "")
    if thumbnail:
        image_url = metadata.get("og:image", "") or metadata.get("twitter:image", "") or metadata.get("twitter:image:src", "")
        if not image_url:
            result["warnings"].append("The page has no Open Graph or Twitter preview image; no thumbnail was attached.")
        else:
            try:
                base = page.find("base", href=True)
                base_url = urljoin(final_url, base["href"]) if base is not None else final_url
                result["thumbnail"] = _thumbnail(urljoin(base_url, image_url), directory)
            except (CaptureError, ValueError):
                result["warnings"].append("The site's preview image could not be captured; no thumbnail was attached.")
    return result
