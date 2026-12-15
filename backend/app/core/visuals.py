"""Extract visuals from the same Chrome page as the Markdown context."""

import asyncio
import ipaddress
import logging
import socket
import struct
from functools import lru_cache
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit

import httpx
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, Request, Response
from pydantic import BaseModel

from app.core.retriever import (
    USER_AGENT,
    ContextResult,
    FetchError,
    _same_origin,
    extract_browser_context,
    get_context,
    open_browser_page,
)
from app.core.security import validate_url_policy

logger = logging.getLogger(__name__)

MAX_VISUALS = 6
MAX_VISUAL_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 6 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_CANDIDATES = 24
MAX_IMAGE_RESPONSES = 256
VISUAL_SELECTOR = (
    "img:visible, canvas:visible, svg:visible:not(svg *), "
    '[role="img"]:visible:not(img, svg, canvas, :has(img, svg, canvas))'
)
RASTER_SIGNATURES = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}


class PageVisual(BaseModel):
    data: bytes
    mime_type: str
    label: str
    source_url: str | None = None


class VisualContext(BaseModel):
    context: ContextResult
    visuals: list[PageVisual]


class VisualURLPolicyError(ValueError):
    """A URL policy failure with a message safe to return to the client."""


def _is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


class _BrowserURLPolicy:
    def __init__(self) -> None:
        self._resolve_host = lru_cache(maxsize=128)(self._resolve_public)

    @staticmethod
    def _resolve_public(hostname: str) -> str | None:
        records = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        addresses = [str(record[4][0]) for record in records]
        if addresses and all(_is_public_ip(address) for address in addresses):
            return addresses[0]
        return None

    def check(self, url: str) -> None:
        self.public_address(url)

    def public_address(self, url: str) -> str:
        try:
            validate_url_policy(url)
            parsed = urlsplit(url)
        except ValueError as exc:
            raise VisualURLPolicyError(str(exc)) from None
        if parsed.username is not None or parsed.password is not None:
            raise VisualURLPolicyError(
                "URLs containing credentials are forbidden by security policy"
            )
        try:
            hostname = parsed.hostname or ""
            address = self._resolve_host(hostname.encode("idna").decode("ascii"))
        except (OSError, ValueError):
            raise VisualURLPolicyError(
                "Could not resolve the URL to a public address"
            ) from None
        if address is None:
            raise VisualURLPolicyError(
                "Access to non-public addresses is forbidden by security policy"
            )
        return address

    def attach(self, page: Page) -> None:
        session = page.context.new_cdp_session(page)

        def check_request(event: dict[str, Any]) -> None:
            request_id = {"requestId": event["requestId"]}
            try:
                self.check(event["request"]["url"])
            except ValueError:
                session.send(
                    "Fetch.failRequest",
                    {**request_id, "errorReason": "BlockedByClient"},
                )
            else:
                session.send("Fetch.continueRequest", request_id)

        # Chrome pauses each redirect hop. Playwright route() sees only the initial URL.
        session.on("Fetch.requestPaused", check_request)
        session.send(
            "Fetch.enable",
            {"patterns": [{"urlPattern": "http://*"}, {"urlPattern": "https://*"}]},
        )


def _image_type(response: Response) -> str:
    return response.headers.get("content-type", "").partition(";")[0].strip().lower()


def _track_image(page: Page, response: Response, images: dict[str, Response]) -> None:
    if (
        len(images) >= MAX_IMAGE_RESPONSES
        or not response.ok
        or response.request.resource_type not in {"image", "document"}
        or _image_type(response) not in RASTER_SIGNATURES
        or response.frame != page.main_frame
    ):
        return
    request: Request | None = response.request
    # currentSrc can be the URL before an image CDN redirect.
    while request is not None and len(images) < MAX_IMAGE_RESPONSES:
        images[urldefrag(request.url)[0]] = response
        request = request.redirected_from


def _original_image(
    element: Locator,
    images: dict[str, Response],
    policy: _BrowserURLPolicy,
    budget: int,
) -> PageVisual | None:
    element.scroll_into_view_if_needed(timeout=1_000)
    details = element.evaluate(
        """async img => {
            await Promise.race([img.decode().catch(() => {}), new Promise(r => setTimeout(r, 1000))]);
            return {url: img.currentSrc, alt: img.alt,
                    pixels: img.naturalWidth * img.naturalHeight};
        }""",
        timeout=1_000,
    )
    if not 0 < details["pixels"] <= MAX_IMAGE_PIXELS:
        return None
    response = images.get(urldefrag(details["url"])[0])
    if (
        response is None
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        return None
    policy.check(response.url)
    peer = response.server_addr()
    if peer is not None and not _is_public_ip(peer["ipAddress"]):
        return None
    if not 0 <= response.request.sizes()["responseBodySize"] <= budget:
        return None
    data = response.body()
    mime_type = _image_type(response)
    valid_signature = data.startswith(RASTER_SIGNATURES[mime_type])
    if mime_type == "image/webp":
        valid_signature = valid_signature and data[8:12] == b"WEBP"
    if len(data) > budget or not valid_signature:
        return None
    alt = " ".join(details["alt"].split())[:180]
    return PageVisual(data=data, mime_type=mime_type, label=alt or "Embedded image")


def _collect_visuals(
    page: Page, images: dict[str, Response], policy: _BrowserURLPolicy
) -> list[PageVisual]:
    main = page.locator('main:visible, [role="main"]:visible, article:visible').first
    visuals = (main if main.count() else page.locator("body")).locator(VISUAL_SELECTOR)
    selected: list[PageVisual] = []
    seen: set[bytes] = set()
    remaining = MAX_TOTAL_BYTES
    for element in visuals.all()[:MAX_CANDIDATES]:
        if len(selected) >= MAX_VISUALS or remaining <= 0:
            break
        budget = min(MAX_VISUAL_BYTES, remaining)
        try:
            box = element.bounding_box(timeout=1_000)
            if box is None or box["width"] < 80 or box["height"] < 50:
                continue
            if element.evaluate("el => el.localName", timeout=1_000) == "img":
                visual = _original_image(element, images, policy, budget)
            elif box["width"] <= 1600 and box["height"] <= 1600:
                screenshot = element.screenshot(type="png", scale="css", timeout=2_000)
                visual = PageVisual(
                    data=screenshot, mime_type="image/png", label="Rendered visual"
                )
            else:
                continue
        except (PlaywrightError, ValueError):
            continue
        if (
            visual is not None
            and len(visual.data) <= budget
            and visual.data not in seen
        ):
            selected.append(visual)
            seen.add(visual.data)
            remaining -= len(visual.data)
    return selected


def _fetch_visual_context_sync(url: str) -> VisualContext:
    policy = _BrowserURLPolicy()
    policy.check(url)
    images: dict[str, Response] = {}

    def prepare(page: Page) -> None:
        policy.attach(page)
        page.on("response", lambda response: _track_image(page, response, images))

    with open_browser_page(url, prepare=prepare, service_workers="block") as (
        page,
        challenged,
    ):
        policy.check(page.url)
        context = extract_browser_context(page, challenged)
        visuals = _collect_visuals(page, images, policy)
        if page.url != context.url or not (context.content or visuals):
            raise FetchError()
        # A visual result needs no signed image URL or query string to be useful.
        source = urlsplit(context.url)
        context.url = urlunsplit((source.scheme, source.netloc, source.path, "", ""))
        return VisualContext(context=context, visuals=visuals)


async def get_visual_context(url: str) -> VisualContext:
    return await asyncio.to_thread(_fetch_visual_context_sync, url)


# ── fast HTTP image path (no browser) ─────────────────────────────────────────

DOWNLOAD_CONCURRENCY = 8
DOWNLOAD_REQUEST_TIMEOUT = 5.0
DOWNLOAD_DEADLINE = 8.0
MAX_IMAGE_REDIRECTS = 3
MIN_IMAGE_BYTES = 1024
MIN_IMAGE_SIDE = 32
IMAGE_ACCEPT = "image/webp,image/png,image/jpeg,image/gif,*/*;q=0.5"


def _sniff_mime(data: bytes) -> str | None:
    """Detect PNG, JPEG, GIF or WebP from magic bytes. Headers are ignored."""
    for mime_type, signatures in RASTER_SIGNATURES.items():
        for signature in signatures:
            if not data.startswith(signature):
                continue
            if mime_type == "image/webp" and data[8:12] != b"WEBP":
                continue
            return mime_type
    return None


def _image_size(data: bytes, mime_type: str) -> tuple[int, int] | None:
    """Cheap width/height read for PNG, GIF and JPEG. None when unknown."""
    if mime_type == "image/png" and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    if mime_type == "image/gif" and len(data) >= 10:
        width, height = struct.unpack("<HH", data[6:10])
        return width, height
    if mime_type == "image/jpeg":
        index = 2
        while index + 9 <= len(data) and data[index] == 0xFF:
            marker = data[index + 1]
            if marker == 0xFF:
                index += 1
                continue
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", data[index + 5 : index + 9])
                return width, height
            if marker == 0xD8 or marker == 0x01 or 0xD0 <= marker <= 0xD7:
                index += 2
                continue
            (segment_length,) = struct.unpack(">H", data[index + 2 : index + 4])
            index += 2 + segment_length
    return None


def _peer_is_public(response: httpx.Response) -> bool:
    stream = response.extensions.get("network_stream")
    if stream is None:
        return False
    peer = stream.get_extra_info("server_addr")
    if not peer:
        return False
    try:
        return _is_public_ip(str(peer[0]))
    except ValueError:
        return False


async def _read_image_body(response: httpx.Response) -> bytes | None:
    declared = response.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_VISUAL_BYTES:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_VISUAL_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _download_image(
    client: httpx.AsyncClient,
    policy: _BrowserURLPolicy,
    page_url: str,
    url: str,
    cookie: str | None,
) -> PageVisual | None:
    current = url
    page = httpx.URL(page_url)
    for hop in range(MAX_IMAGE_REDIRECTS + 1):
        target = httpx.URL(current)
        address = await asyncio.to_thread(policy.public_address, str(target))
        same_origin = _same_origin(page_url, str(target))
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": IMAGE_ACCEPT,
            "Accept-Encoding": "identity",
            "Host": target.netloc.decode("ascii"),
        }
        if page.scheme != "https" or target.scheme == "https":
            headers["Referer"] = (
                str(page.copy_with(username=None, password=None, fragment=None))
                if same_origin
                else f"{page.scheme}://{page.netloc.decode('ascii')}/"
            )
        # Connect to the validated IP and verify TLS against the original host.
        request = client.build_request(
            "GET",
            target.copy_with(host=address),
            headers=headers,
            extensions={"sni_hostname": target.raw_host.decode("ascii")},
        )
        request.headers.pop("cookie", None)
        if hop == 0 and cookie and same_origin and target.scheme == "https":
            request.headers["Cookie"] = cookie
        response = await client.send(request, stream=True)
        try:
            if not _peer_is_public(response):
                return None
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    return None
                current = urljoin(current, location)
                continue
            if response.status_code != 200 or response.headers.get(
                "content-encoding", "identity"
            ) != "identity":
                return None
            data = await _read_image_body(response)
        finally:
            await response.aclose()
        break
    else:
        return None

    if data is None or len(data) < MIN_IMAGE_BYTES:
        return None
    mime_type = _sniff_mime(data)
    if mime_type is None:
        return None
    size = _image_size(data, mime_type)
    if size is not None and (min(size) < MIN_IMAGE_SIDE or size[0] * size[1] > MAX_IMAGE_PIXELS):
        return None
    return PageVisual(data=data, mime_type=mime_type, label="", source_url=url)


async def download_images(result: ContextResult) -> list[PageVisual]:
    """Download the page's images over HTTP. Never raises; partial results on deadline."""
    urls = result.image_urls[:MAX_CANDIDATES]
    if not urls:
        return []
    cookies = result._image_cookies
    alts = result._image_alts
    policy = _BrowserURLPolicy()
    semaphore = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)
    completed: dict[int, PageVisual] = {}

    async def fetch(index: int, url: str, client: httpx.AsyncClient) -> None:
        async with semaphore:
            try:
                visual = await _download_image(
                    client, policy, result.url, url, cookies.get(url)
                )
            except Exception:
                logger.debug("Image download failed.")
                return
        if visual is not None:
            completed[index] = visual

    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=DOWNLOAD_REQUEST_TIMEOUT,
            trust_env=False,
            # A connection to a shared IP must not be reused across HTTPS hosts.
            limits=httpx.Limits(max_keepalive_connections=0),
        ) as client:
            tasks = [
                asyncio.create_task(fetch(index, url, client))
                for index, url in enumerate(urls)
            ]
            _, pending = await asyncio.wait(tasks, timeout=DOWNLOAD_DEADLINE)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
    except Exception:
        logger.debug("Image download aborted.")

    visuals: list[PageVisual] = []
    seen: set[bytes] = set()
    remaining = MAX_TOTAL_BYTES
    for index in sorted(completed):
        if len(visuals) >= MAX_VISUALS:
            break
        visual = completed[index]
        if visual.data in seen or len(visual.data) > remaining:
            continue
        alt = " ".join(alts.get(urls[index], "").split())[:180]
        visuals.append(visual.model_copy(update={"label": alt or "Embedded image"}))
        seen.add(visual.data)
        remaining -= len(visual.data)
    return visuals


async def get_context_with_images(url: str) -> VisualContext:
    """Fetch the page text and its images over HTTP, without the browser for images."""
    result = await get_context(url)
    visuals = await download_images(result)
    return VisualContext(context=result, visuals=visuals)
