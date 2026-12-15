import asyncio
import logging
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx
import markdownify
from bs4 import BeautifulSoup, Tag
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import Response as BrowserResponse
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from pydantic import BaseModel, PrivateAttr
from readability import Document

logger = logging.getLogger(__name__)


class FetchError(RuntimeError):
    code = "retrieval_failed"
    message = "Could not retrieve the requested page."

    def __init__(self) -> None:
        super().__init__(self.message)


class AuthenticationRequiredError(FetchError):
    code = "authentication_required"
    message = "Sign-in is required or the session expired. Run `contextportal login` and retry."


class AccessDeniedError(FetchError):
    code = "access_denied"
    message = (
        "The site denied access. Check that the signed-in account can open the page."
    )


class ContextResult(BaseModel):
    url: str
    title: str | None = None
    content: str
    content_type: str = "text/markdown"
    retrieval_method: str
    # None means the browser rendered content without evidence of a recovered session.
    authenticated: bool | None
    # Absolute http(s) image URLs in document order, matching the Markdown images.
    image_urls: list[str] = []
    # Internal only: never serialized. Cookie headers for protected images, by URL.
    _image_cookies: dict[str, str] = PrivateAttr(default_factory=dict)
    # Internal only: alt text per image URL, used as visual labels.
    _image_alts: dict[str, str] = PrivateAttr(default_factory=dict)

    @property
    def authentication_label(self) -> str:
        return "Unverified" if self.authenticated is None else str(self.authenticated)


# ── constants ─────────────────────────────────────────────────────────────────

USER_AGENT = "ContextPortal/0.1.0 (+https://github.com/NavadeepDj/ContextPortal)"

# 1 retry (initial attempt + 1 backoff) for genuine server-overload signals only.
# Timeouts fall through to the browser immediately — retrying a timeout just adds
# latency before the Playwright fallback, which is the right tool for slow/auth-gated sites.
# See decisions/ADR-004-http-retry-strategy.md for the full rationale.
MAX_HTTP_RETRIES = 2
RETRY_ON_STATUS = {429, 503}
MIN_CONTENT_CHARS = 100
LOGIN_PATH_SEGMENTS = {"login", "signin", "sign-in", "oauth", "oauth2", "sso", "saml"}
LOGIN_POLL_INTERVAL_MS = 2_000
LOGIN_POLL_ATTEMPTS = 150

# Patterns in raw HTML that indicate a JavaScript-only SPA shell with no real content.
# Checked before extraction to catch shells whose error/loading text passes the char threshold.
SPA_MARKERS = [
    'id="root"',
    "id='root'",
    'id="app"',
    "id='app'",
    "you need to enable javascript",
    "please enable javascript",
    "this site requires javascript",
]


# ── shared extraction helper ───────────────────────────────────────────────────


@dataclass
class _Extraction:
    markdown: str
    title: str | None
    image_urls: list[str] = field(default_factory=list)
    image_alts: dict[str, str] = field(default_factory=dict)


# Inline images are kept in these parents instead of being reduced to alt text.
KEEP_IMAGES_IN = [
    "a",
    "b",
    "blockquote",
    "caption",
    "dd",
    "div",
    "dt",
    "em",
    "figcaption",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "i",
    "li",
    "p",
    "span",
    "strong",
    "td",
    "th",
]
LAZY_IMAGE_ATTRS = ("data-src", "data-original", "data-lazy-src")
SRCSET_ATTRS = ("data-srcset", "srcset")


def _attr(tag: Tag, name: str) -> str:
    value = tag.get(name)
    return value if isinstance(value, str) else ""


def _size_attr(tag: Tag, name: str) -> int | None:
    match = re.match(r"\s*(\d+)", _attr(tag, name))
    return int(match.group(1)) if match else None


def _absolute_http_url(value: str, base: str) -> str | None:
    value = value.strip()
    if not value or value.startswith("data:"):
        return None
    try:
        absolute = urljoin(base, value)
        parsed = urlsplit(absolute)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return absolute


def _largest_srcset_url(srcset: str) -> str | None:
    """Pick the widest w/x candidate, else the last one listed."""
    best: str | None = None
    best_score = -1.0
    last: str | None = None
    for entry in re.split(r",\s+", srcset.strip()):
        parts = entry.split()
        if not parts:
            continue
        last = parts[0]
        if len(parts) < 2 or parts[1][-1:] not in ("w", "x"):
            continue
        number = parts[1][:-1]
        if not number.replace(".", "", 1).isdigit():
            continue
        score = float(number)
        if score >= best_score:
            best, best_score = parts[0], score
    return best if best is not None else last


def _image_source(img: Tag, base: str) -> str | None:
    """Return the real absolute http(s) URL of an <img>, or None."""
    for value in (_attr(img, "src"), *(_attr(img, a) for a in LAZY_IMAGE_ATTRS)):
        url = _absolute_http_url(value, base)
        if url is not None:
            return url
    for srcset_attr in SRCSET_ATTRS:
        srcset = _largest_srcset_url(_attr(img, srcset_attr))
        url = _absolute_http_url(srcset or "", base)
        if url is not None:
            return url
    picture = img.parent
    if isinstance(picture, Tag) and picture.name == "picture":
        for source in picture.find_all("source"):
            srcset = _largest_srcset_url(_attr(source, "srcset"))
            url = _absolute_http_url(srcset or "", base)
            if url is not None:
                return url
    return None


def _clean_alt(alt: str) -> str:
    return " ".join(alt.split())


def _image_caption(img: Tag) -> str:
    """Label fallback when alt is empty: the title attribute or the figure caption."""
    title = _clean_alt(_attr(img, "title"))
    if title:
        return title
    figure = img.find_parent("figure")
    caption = figure.find("figcaption") if isinstance(figure, Tag) else None
    return _clean_alt(caption.get_text(" ")) if isinstance(caption, Tag) else ""


MAX_ICON_SIDE = 32


def _normalize_images(soup: BeautifulSoup, page_url: str) -> None:
    """Rewrite <img> tags in place to absolute src URLs, or to their alt text."""
    base_tag = soup.find("base", href=True)
    base = page_url
    if isinstance(base_tag, Tag):
        base = _absolute_http_url(_attr(base_tag, "href"), page_url) or page_url
    for img in soup.find_all("img"):
        width = _size_attr(img, "width")
        height = _size_attr(img, "height")
        if (width is not None and width <= 2) or (height is not None and height <= 2):
            img.decompose()
            continue
        # Shown at icon size (avatars, logos, UI glyphs): keep only the alt text.
        is_icon = (width is not None and width <= MAX_ICON_SIDE) or (
            height is not None and height <= MAX_ICON_SIDE
        )
        url = None if is_icon else _image_source(img, base)
        if url is None:
            alt = _clean_alt(_attr(img, "alt"))
            if alt:
                img.replace_with(alt)
            else:
                img.decompose()
            continue
        for name in ("srcset", *SRCSET_ATTRS, *LAZY_IMAGE_ATTRS):
            if name in img.attrs:
                del img[name]
        img["src"] = url


MAIN_CONTENT_SELECTORS = ("main", '[role="main"]', "article")
MAIN_CONTENT_NOISE = (
    "script, style, noscript, template, nav, header, footer, aside, form, "
    'dialog, [role="navigation"], [role="banner"], [role="contentinfo"], '
    '[aria-hidden="true"], [hidden]'
)


def _main_content(soup: BeautifulSoup) -> BeautifulSoup | None:
    """The page's own single <main>/<article> region, with chrome removed.

    Readability scores blocks by text density, so on component-based sites
    (React, docs portals) it drops <figure> blocks, callouts and short
    sections. Those are often the diagrams and screenshots that matter most.
    When the page marks up its main region, trust it instead.
    """
    for selector in MAIN_CONTENT_SELECTORS:
        matches = soup.select(selector)
        # Apps often nest <main> inside <main>; only the outermost region counts.
        regions = [
            region
            for region in matches
            if not any(other in region.parents for other in matches)
        ]
        if len(regions) != 1:
            continue
        region = BeautifulSoup(str(regions[0]), "lxml")
        for noise in region.select(MAIN_CONTENT_NOISE):
            noise.decompose()
        # Buttons are controls (filters, menus), except accordion triggers inside
        # a heading, where the button text is the heading (FAQ questions).
        for button in region.find_all("button"):
            if button.find_parent(["h1", "h2", "h3", "h4", "h5", "h6"]):
                button.unwrap()
            else:
                button.decompose()
        if len(region.get_text(" ", strip=True)) >= MIN_CONTENT_CHARS:
            return region
    return None


def _extract_document(html: str, base_url: str | None = None) -> _Extraction:
    """Single source of truth: HTML → Markdown, title and image URLs."""
    soup = BeautifulSoup(html, "lxml")
    _normalize_images(soup, base_url or "")
    doc = Document(str(soup))
    title = doc.title()
    summary = _main_content(soup) or BeautifulSoup(doc.summary(), "lxml")

    image_urls: list[str] = []
    image_alts: dict[str, str] = {}
    for img in summary.find_all("img"):
        url = _attr(img, "src")
        if not url:
            img.decompose()
            continue
        alt = _clean_alt(_attr(img, "alt"))
        if url not in image_alts:
            image_urls.append(url)
            image_alts[url] = alt or _image_caption(img)
        # Escape brackets so the alt text cannot break the Markdown image syntax.
        img["alt"] = alt.replace("[", "\\[").replace("]", "\\]")

    md = markdownify.markdownify(
        str(summary),
        heading_style="ATX",
        strip=["script", "style"],
        keep_inline_images_in=KEEP_IMAGES_IN,
    )
    md = "\n".join([line for line in md.splitlines() if line.strip() or line == ""])
    return _Extraction(
        markdown=md.strip(),
        title=title,
        image_urls=image_urls,
        image_alts=image_alts,
    )


def _extract_content(html: str, base_url: str | None = None) -> tuple[str, str]:
    """HTML → (markdown, title)."""
    extraction = _extract_document(html, base_url)
    return extraction.markdown, extraction.title or ""


async def extract_markdown(html: str, base_url: str | None = None) -> tuple[str, str]:
    """Async shim kept for backwards compatibility — delegates to _extract_content."""
    return _extract_content(html, base_url)


# ── HTTP fetch ────────────────────────────────────────────────────────────────


async def fetch_public(url: str) -> ContextResult | None:
    """Attempts to fetch the URL normally. Returns ContextResult if successful and not blocked, else None."""
    try:
        return await _fetch_public(url)
    except AuthenticationRequiredError:
        return None


async def _fetch_public(url: str) -> ContextResult | None:
    headers = {"User-Agent": USER_AGENT}
    try:
        async with httpx.AsyncClient(
            headers=headers, follow_redirects=True, timeout=10.0
        ) as client:
            for attempt in range(MAX_HTTP_RETRIES):
                try:
                    response = await client.get(url)
                except httpx.TimeoutException:
                    logger.info("Public fetch timed out. Trying the browser.")
                    return None
                if response.status_code == 401:
                    raise AuthenticationRequiredError()
                if response.status_code == 403:
                    logger.info("Public fetch hit HTTP 403.")
                    return None

                if response.status_code in RETRY_ON_STATUS:
                    if attempt < MAX_HTTP_RETRIES - 1:
                        logger.info(
                            "HTTP %s. Retrying public fetch in %ss.",
                            response.status_code,
                            2**attempt,
                        )
                        await asyncio.sleep(2**attempt)
                        continue
                    logger.info(
                        "Public fetch hit HTTP %s after retries.", response.status_code
                    )
                    return None

                response.raise_for_status()

                final_url = str(response.url)
                if _is_login_url(final_url, url):
                    raise AuthenticationRequiredError()

                content_type = response.headers.get("content-type", "")

                if "application/pdf" in content_type:
                    return ContextResult(
                        url=final_url,
                        title=None,
                        content=(
                            "[PDF file: direct text extraction is not supported. "
                            "Download the file and use a dedicated PDF reader.]"
                        ),
                        content_type=content_type,
                        retrieval_method="http",
                        authenticated=False,
                    )

                if "text/html" not in content_type:
                    return ContextResult(
                        url=final_url,
                        title=None,
                        content=response.text,
                        content_type=content_type,
                        retrieval_method="http",
                        authenticated=False,
                    )

                # Detect SPA shells before running the full extraction pipeline
                raw_lower = response.text.lower()
                if "password" in raw_lower and BeautifulSoup(
                    response.text, "lxml"
                ).select_one(
                    'form input[type="password" i]:not([hidden], [hidden] *, template *)'
                ):
                    raise AuthenticationRequiredError()
                if any(marker in raw_lower for marker in SPA_MARKERS):
                    logger.info("SPA shell markers detected in public fetch.")
                    return None

                extraction = _extract_document(response.text, final_url)

                if len(extraction.markdown.strip()) < MIN_CONTENT_CHARS:
                    logger.info("Public fetch returned too little content.")
                    return None

                return _result_with_images(
                    url=final_url,
                    title=extraction.title,
                    extraction=extraction,
                    retrieval_method="http",
                    authenticated=False,
                )

    except AuthenticationRequiredError:
        raise
    except Exception:
        logger.info("Public fetch failed.")
        return None

    return None


# ── browser auth helpers ──────────────────────────────────────────────────────


def _is_login_url(url: str, target_url: str) -> bool:
    segments = urlsplit(url).path.lower().strip("/").split("/")
    if segments[-1] == "access":
        # Some SSO providers use an access gateway on a different origin.
        return not _same_origin(url, target_url)
    return segments[-1] == "auth" or bool(LOGIN_PATH_SEGMENTS.intersection(segments))


def _has_login_challenge(page: Page, target_url: str) -> bool:
    return _is_login_url(page.url, target_url) or bool(
        page.locator('input[type="password" i]:visible').count()
    )


def _same_origin(first_url: str, second_url: str) -> bool:
    first = httpx.URL(first_url)
    second = httpx.URL(second_url)
    return (first.scheme, first.netloc) == (second.scheme, second.netloc)


def _check_browser_response(response: BrowserResponse | None) -> None:
    if response is None:
        return
    if response.status == 401:
        raise AuthenticationRequiredError()
    if response.status == 403:
        raise AccessDeniedError()
    if response.status >= 400:
        raise FetchError()


@contextmanager
def open_browser_page(
    url: str,
    *,
    prepare: Callable[[Page], None] | None = None,
    service_workers: Literal["allow", "block"] = "allow",
) -> Iterator[tuple[Page, bool]]:
    """
    Sync function that runs Playwright in a thread.
    Uses sync_api to avoid the Windows asyncio subprocess bug.

    Handles OAuth popup flows (e.g. Google Sign-In) by polling the
    main page's URL rather than watching for DOM changes on the page,
    since OAuth opens new windows that we can't inspect.
    """
    # Use a deterministic global directory for the user profile so it persists across different CWDs
    from pathlib import Path

    user_data_dir = str(Path.home() / ".contextportal" / "playwright_profile")

    with sync_playwright() as p:
        browser_context = p.chromium.launch_persistent_context(
            user_data_dir,
            headless=False,
            channel="chrome",
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": 1280, "height": 800},
            service_workers=service_workers,
        )

        try:
            page = browser_context.new_page()
            if prepare is not None:
                prepare(page)
            last_response: BrowserResponse | None = None

            def track_navigation(response: BrowserResponse) -> None:
                nonlocal last_response
                if (
                    response.request.is_navigation_request()
                    and response.frame == page.main_frame
                ):
                    last_response = response

            def wait_for_page(timeout: int) -> None:
                try:
                    page.wait_for_load_state("networkidle", timeout=timeout)
                except PlaywrightTimeoutError:
                    pass

            def navigate(timeout: int) -> None:
                nonlocal last_response
                last_response = None
                response = page.goto(url, wait_until="domcontentloaded")
                if last_response is None:
                    last_response = response
                wait_for_page(timeout)

            page.on("response", track_navigation)
            navigate(timeout=5000)
            challenged = _has_login_challenge(page, url)
            if not challenged or (
                last_response is not None and last_response.status != 401
            ):
                _check_browser_response(last_response)

            if challenged:
                print(
                    "Sign-in required. Complete login in the browser window within 5 minutes.",
                    file=sys.stderr,
                )
                for _ in range(LOGIN_POLL_ATTEMPTS):
                    page.wait_for_timeout(LOGIN_POLL_INTERVAL_MS)
                    if last_response is not None and last_response.status == 403:
                        raise AccessDeniedError()
                    if _same_origin(page.url, url) and not _has_login_challenge(
                        page, url
                    ):
                        break
                if (
                    page.url != url
                    or _has_login_challenge(page, url)
                    or (last_response is not None and last_response.status == 401)
                ):
                    # A popup can set the session without returning the main page to the target.
                    navigate(timeout=10000)
                else:
                    wait_for_page(timeout=10000)
                _check_browser_response(last_response)
                if not _same_origin(page.url, url) or _has_login_challenge(page, url):
                    raise AuthenticationRequiredError()

            yield page, challenged

        finally:
            browser_context.close()


def _result_with_images(
    *,
    url: str,
    title: str | None,
    extraction: _Extraction,
    retrieval_method: str,
    authenticated: bool | None,
) -> ContextResult:
    result = ContextResult(
        url=url,
        title=title,
        content=extraction.markdown,
        retrieval_method=retrieval_method,
        authenticated=authenticated,
        image_urls=extraction.image_urls,
    )
    result._image_alts = extraction.image_alts
    return result


def _image_cookie_headers(page: Page, image_urls: list[str]) -> dict[str, str]:
    """Collect browser cookies for images on the page's HTTPS origin."""
    headers: dict[str, str] = {}
    if urlsplit(page.url).scheme != "https":
        return headers
    for image_url in image_urls:
        try:
            if not _same_origin(page.url, image_url):
                continue
            cookies = page.context.cookies([image_url])
        except (PlaywrightError, httpx.InvalidURL):
            continue
        if cookies:
            headers[image_url] = "; ".join(
                f"{cookie['name']}={cookie['value']}" for cookie in cookies
            )
    return headers


def extract_browser_context(page: Page, challenged: bool) -> ContextResult:
    """Extract Markdown and source metadata from the current browser document."""
    extraction = _extract_document(page.content(), page.url)
    result = _result_with_images(
        url=page.url,
        title=extraction.title,
        extraction=extraction,
        retrieval_method="browser",
        authenticated=True if challenged else None,
    )
    result._image_cookies = _image_cookie_headers(page, result.image_urls)
    return result


def _fetch_authenticated_sync(url: str) -> ContextResult:
    with open_browser_page(url) as (page, challenged):
        result = extract_browser_context(page, challenged)
        if not result.content:
            raise FetchError()
        return result


async def fetch_authenticated(url: str) -> ContextResult:
    """Runs Playwright in a background thread to avoid Windows asyncio issues."""
    return await asyncio.to_thread(_fetch_authenticated_sync, url)


async def get_context(url: str) -> ContextResult:
    """Main entrypoint: tries public fetch, falls back to authenticated fetch."""
    public_challenge = False
    try:
        public_result = await _fetch_public(url)
        if public_result is not None:
            return public_result
    except AuthenticationRequiredError:
        public_challenge = True

    logger.info("Trying the saved browser session.")
    try:
        result = await fetch_authenticated(url)
        if public_challenge and _same_origin(result.url, url):
            result.authenticated = True
        return result
    except FetchError:
        raise
    except Exception:
        raise FetchError() from None
