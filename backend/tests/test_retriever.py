from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.core.retriever import (
    MAX_HTTP_RETRIES,
    AccessDeniedError,
    AuthenticationRequiredError,
    ContextResult,
    FetchError,
    _extract_content,
    _extract_document,
    _fetch_authenticated_sync,
    extract_browser_context,
    extract_markdown,
    fetch_authenticated,
    fetch_public,
    get_context,
)


@pytest.mark.asyncio
async def test_extract_markdown():
    html = """
    <html>
        <head><title>Test Document</title></head>
        <body>
            <script>console.log('Malicious or tracker script');</script>
            <h1>Main Title</h1>
            <p>This is a paragraph with <strong>bold</strong> text.</p>
            <style>body { color: red; }</style>
        </body>
    </html>
    """
    md, title = await extract_markdown(html)
    assert "# Main Title" in md
    assert "This is a paragraph with **bold** text." in md
    assert "Malicious or tracker script" not in md
    assert "color: red;" not in md


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_success(mock_get):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.url = "https://example.com/Docs/Article?next=/login&sig=AbC"
    mock_response.headers = {"content-type": "text/html; charset=utf-8"}
    mock_response.text = "<html><body><h1>Sample Article</h1><p>Here is a detailed article with plenty of content to pass the minimum character count check.</p></body></html>"
    mock_get.return_value = mock_response

    result = await fetch_public("https://example.com/article")
    assert result is not None
    assert result.retrieval_method == "http"
    assert result.authenticated is False
    assert result.url == mock_response.url
    assert "# Sample Article" in result.content


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_unauthorized_status(mock_get):
    mock_response = MagicMock()
    mock_response.status_code = 401
    mock_get.return_value = mock_response

    result = await fetch_public("https://example.com/protected")
    assert result is None


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_forbidden_status(mock_get):
    mock_response = MagicMock()
    mock_response.status_code = 403
    mock_get.return_value = mock_response

    result = await fetch_public("https://example.com/forbidden")
    assert result is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "login_url",
    ["https://example.com/login?redirect=/protected", "https://sso.example.com/access"],
)
@patch("httpx.AsyncClient.get")
async def test_fetch_public_auth_redirect(mock_get, login_url):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.url = login_url
    mock_response.headers = {"content-type": "text/html"}
    mock_response.text = "<html><body><h1>Login</h1></body></html>"
    mock_get.return_value = mock_response

    result = await fetch_public("https://example.com/protected")
    assert result is None


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_does_not_return_same_url_login_form(mock_get):
    url = "https://example.com/Private"
    mock_get.return_value = httpx.Response(
        200,
        request=httpx.Request("GET", url),
        headers={"content-type": "text/html"},
        text="<h1>Sign in to your account</h1>"
        + "<p>Sign in to continue to the requested resource.</p>" * 5
        + '<form><input type="password"></form>',
    )

    assert await fetch_public(url) is None


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_empty_spa_shell(mock_get):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.url = "https://example.com/app"
    mock_response.headers = {"content-type": "text/html"}
    mock_response.text = "<html><body><div id='root'></div></body></html>"
    mock_get.return_value = mock_response

    result = await fetch_public("https://example.com/app")
    assert result is None


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_non_html(mock_get):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.url = "https://example.com/data.json"
    mock_response.headers = {"content-type": "application/json"}
    mock_response.text = '{"status": "ok", "message": "hello"}'
    mock_get.return_value = mock_response

    result = await fetch_public("https://example.com/data.json")
    assert result.content == '{"status": "ok", "message": "hello"}'


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_exception(mock_get, caplog):
    url = "https://user:SECRET@example.com/PRIVATE?token=SECRET#SECRET"
    mock_get.side_effect = httpx.ConnectError(f"Failed to connect to {url}")
    with caplog.at_level("INFO", logger="app.core.retriever"):
        result = await fetch_public(url)
    assert result is None
    assert "Public fetch failed" in caplog.text
    assert "SECRET" not in caplog.text
    assert "PRIVATE" not in caplog.text


@pytest.mark.asyncio
@patch("app.core.retriever._fetch_public")
@patch("app.core.retriever.fetch_authenticated")
async def test_get_context_public_branch(mock_fetch_auth, mock_fetch_public):
    from app.core.retriever import ContextResult

    mock_fetch_public.return_value = ContextResult(
        url="https://example.com",
        title=None,
        content="# Public Markdown",
        retrieval_method="http",
        authenticated=False,
    )

    result = await get_context("https://example.com")
    assert result.content == "# Public Markdown"
    mock_fetch_public.assert_called_once_with("https://example.com")
    mock_fetch_auth.assert_not_called()


@pytest.mark.asyncio
@patch("app.core.retriever._fetch_public")
@patch("app.core.retriever.fetch_authenticated")
async def test_get_context_fallback_to_authenticated(
    mock_fetch_auth, mock_fetch_public
):
    mock_fetch_public.return_value = None
    mock_fetch_auth.return_value = ContextResult(
        url="https://example.com/protected",
        title=None,
        content="# Browser Context",
        retrieval_method="browser",
        authenticated=None,
    )

    result = await get_context("https://example.com/protected")
    assert result.content == "# Browser Context"
    assert result.authenticated is None
    mock_fetch_public.assert_called_once_with("https://example.com/protected")
    mock_fetch_auth.assert_called_once_with("https://example.com/protected")


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
@patch("app.core.retriever.fetch_authenticated")
async def test_get_context_confirms_browser_success_after_public_401(
    mock_browser, mock_get
):
    url = "https://example.com/Private"
    mock_get.return_value = httpx.Response(401)
    mock_browser.return_value = ContextResult(
        url=url,
        content="Private content",
        retrieval_method="browser",
        authenticated=None,
    )

    result = await get_context(url)

    assert result.authenticated is True
    assert result.url == url


@pytest.mark.asyncio
@patch("app.core.retriever._fetch_authenticated_sync")
async def test_fetch_authenticated_thread_delegation(mock_sync_fetch):
    mock_sync_fetch.return_value = ContextResult(
        url="https://example.com/protected",
        title=None,
        content="# Auth Markdown",
        retrieval_method="browser",
        authenticated=True,
    )
    result = await fetch_authenticated("https://example.com/protected")
    assert result.content == "# Auth Markdown"
    mock_sync_fetch.assert_called_once_with("https://example.com/protected")


@pytest.fixture
def browser_page():
    with patch("app.core.retriever.sync_playwright") as playwright:
        chromium = playwright.return_value.__enter__.return_value.chromium
        context = chromium.launch_persistent_context.return_value
        page = context.new_page.return_value
        page.goto.return_value.status = 200
        page.locator.return_value.count.return_value = 0
        yield page
        context.close.assert_called_once()


def test_fetch_authenticated_sync_without_challenge_is_unverified(browser_page):
    browser_page.url = "https://example.com/Dashboard?token=AbC"
    browser_page.content.return_value = (
        "<html><body><h1>Dashboard</h1><p>Authorized user info</p></body></html>"
    )

    result = _fetch_authenticated_sync(browser_page.url)

    assert "# Dashboard" in result.content
    assert result.authenticated is None
    assert result.url == browser_page.url


def test_fetch_authenticated_sync_with_login_flow(browser_page):
    url = "https://example.com/Protected"
    browser_page.url = "https://sso.example.com/access"
    browser_page.content.return_value = (
        "<html><body><h1>Protected Course</h1><p>Welcome student!</p></body></html>"
    )

    def complete_login(*_):
        browser_page.url = url

    browser_page.wait_for_timeout.side_effect = complete_login
    result = _fetch_authenticated_sync(url)

    assert "# Protected Course" in result.content
    assert result.authenticated is True


@patch("app.core.retriever.LOGIN_POLL_ATTEMPTS", 2)
def test_fetch_authenticated_sync_rejects_lingering_same_url_login(browser_page):
    browser_page.url = "https://example.com/Protected"
    browser_page.locator.return_value.count.return_value = 1

    with pytest.raises(AuthenticationRequiredError):
        _fetch_authenticated_sync(browser_page.url)

    assert browser_page.goto.call_count == 2
    browser_page.content.assert_not_called()


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, AuthenticationRequiredError), (403, AccessDeniedError), (500, FetchError)],
)
def test_fetch_authenticated_sync_rejects_browser_error_status(
    browser_page, status, error
):
    browser_page.url = "https://example.com/Protected"
    browser_page.goto.return_value.status = status

    with pytest.raises(error) as exc:
        _fetch_authenticated_sync(browser_page.url)

    assert type(exc.value) is error
    browser_page.content.assert_not_called()


def test_fetch_authenticated_sync_rejects_denial_after_login(browser_page):
    url = "https://example.com/Protected"
    browser_page.url = "https://sso.example.com/login"

    def redirect_after_login(*_):
        browser_page.url = url
        denied = MagicMock(status=403, frame=browser_page.main_frame)
        browser_page.on.call_args.args[1](denied)

    browser_page.wait_for_timeout.side_effect = redirect_after_login

    with pytest.raises(AccessDeniedError):
        _fetch_authenticated_sync(url)

    browser_page.content.assert_not_called()


# ── new tests for pipeline fixes ──────────────────────────────────────────────


@pytest.mark.asyncio
@patch("asyncio.sleep", new_callable=AsyncMock)
@patch("httpx.AsyncClient.get")
async def test_fetch_public_retries_on_429(mock_get, mock_sleep):
    throttled = MagicMock()
    throttled.status_code = 429

    ok = MagicMock()
    ok.status_code = 200
    ok.url = "https://example.com/article"
    ok.headers = {"content-type": "text/html; charset=utf-8"}
    ok.text = (
        "<html><body><h1>Retried Article</h1>"
        "<p>Content retrieved successfully after a rate-limit retry on the first attempt. "
        "This paragraph contains enough text to pass the minimum content length threshold.</p>"
        "</body></html>"
    )

    mock_get.side_effect = [throttled, ok]

    result = await fetch_public("https://example.com/article")

    assert result is not None
    assert result.retrieval_method == "http"
    assert "# Retried Article" in result.content
    mock_sleep.assert_called_once()


@pytest.mark.asyncio
@patch("asyncio.sleep", new_callable=AsyncMock)
@patch("httpx.AsyncClient.get")
async def test_fetch_public_exhausts_429_retries(mock_get, mock_sleep):
    throttled = MagicMock()
    throttled.status_code = 429
    mock_get.return_value = throttled

    result = await fetch_public("https://example.com/throttled")

    assert result is None
    assert mock_sleep.call_count == MAX_HTTP_RETRIES - 1


@pytest.mark.asyncio
@patch("asyncio.sleep", new_callable=AsyncMock)
@patch("httpx.AsyncClient.get")
async def test_fetch_public_timeout_falls_to_browser_immediately(mock_get, mock_sleep):
    mock_get.side_effect = httpx.TimeoutException("timed out")

    result = await fetch_public("https://example.com/slow")

    assert result is None
    mock_sleep.assert_not_called()


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_pdf(mock_get):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.url = "https://example.com/report.pdf"
    mock_response.headers = {"content-type": "application/pdf"}
    mock_get.return_value = mock_response

    result = await fetch_public("https://example.com/report.pdf")

    assert result is not None
    assert "[PDF file:" in result.content
    assert result.content_type == "application/pdf"


@pytest.mark.asyncio
async def test_extract_markdown_keeps_images_in_place():
    html = """
    <html><body>
        <h1>Article With Images</h1>
        <img src="https://example.com/photo.jpg" alt="A descriptive photo">
        <p>Text content that matters.</p>
    </body></html>
    """
    md, _ = await extract_markdown(html)
    assert "![A descriptive photo](https://example.com/photo.jpg)" in md
    assert "Text content that matters." in md


@pytest.mark.asyncio
@patch("httpx.AsyncClient.get")
async def test_fetch_public_spa_marker_detection(mock_get):
    # This SPA shell has enough noscript text to pass the 100-char threshold,
    # but the id='app' marker should catch it before extraction.
    spa_html = (
        "<html><body>"
        "<div id='app'></div>"
        "<noscript>Please enable JavaScript to run this application. "
        "JavaScript is required to use all features of this site.</noscript>"
        "</body></html>"
    )
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.url = "https://example.com/spa-app"
    mock_response.headers = {"content-type": "text/html"}
    mock_response.text = spa_html
    mock_get.return_value = mock_response

    result = await fetch_public("https://example.com/spa-app")
    assert result is None


def test_extract_content_deduplication():
    html = (
        "<html><body>"
        "<h1>Shared Extraction</h1>"
        "<img src='https://x.com/img.png' alt='ignored'>"
        "<p>Both HTTP and browser paths use this function.</p>"
        "</body></html>"
    )
    md, title = _extract_content(html)
    assert "# Shared Extraction" in md
    assert "![ignored](https://x.com/img.png)" in md
    assert "Both HTTP and browser paths" in md


def _extraction(html: str, base_url: str | None = "https://example.com/docs/page"):
    return _extract_document(html, base_url)


def test_images_resolve_relative_urls_against_base_href():
    html = (
        "<html><head><base href='https://cdn.example.com/static/'></head>"
        "<body><article><h1>Diagram</h1><p>" + "Explanation text. " * 10 + "</p>"
        "<img src='flow.png' alt='Flow'></article></body></html>"
    )
    extraction = _extraction(html)
    assert extraction.image_urls == ["https://cdn.example.com/static/flow.png"]
    assert "![Flow](https://cdn.example.com/static/flow.png)" in extraction.markdown


def test_images_use_lazy_data_src_and_skip_data_uri():
    html = (
        "<html><body><article><h1>Lazy</h1><p>" + "Words here. " * 10 + "</p>"
        "<img src='data:image/gif;base64,R0lGOD' data-src='/img/a.jpg' alt='A'>"
        "<img src='data:image/gif;base64,R0lGOD' alt='Only alt'>"
        "</article></body></html>"
    )
    extraction = _extraction(html)
    assert extraction.image_urls == ["https://example.com/img/a.jpg"]
    assert "data:" not in extraction.markdown
    assert "Only alt" in extraction.markdown
    assert "![A](https://example.com/img/a.jpg)" in extraction.markdown


def test_srcset_picks_largest_candidate():
    html = (
        "<html><body><article><h1>Srcset</h1><p>" + "Body text. " * 10 + "</p>"
        "<img src='' srcset='small.png 320w, large.png 1280w, mid.png 640w' alt='S'>"
        "</article></body></html>"
    )
    extraction = _extraction(html)
    assert extraction.image_urls == ["https://example.com/docs/large.png"]


def test_tracking_pixel_is_dropped():
    html = (
        "<html><body><article><h1>Pixel</h1><p>" + "Body text. " * 10 + "</p>"
        "<img src='https://t.example.com/p.gif' width='1' height='1' alt=''>"
        "<img src='https://example.com/real.png' width='400' height='300' alt='Real'>"
        "</article></body></html>"
    )
    extraction = _extraction(html)
    assert extraction.image_urls == ["https://example.com/real.png"]
    assert "p.gif" not in extraction.markdown


def test_images_in_links_tables_and_headings_render_as_images():
    html = (
        "<html><body><article><h1>Layout</h1><p>" + "Body text. " * 10 + "</p>"
        "<p><a href='/x'><img src='link.png' alt='Linked'></a></p>"
        "<h2><img src='head.png' alt='Heading'> Title</h2>"
        "</article></body></html>"
    )
    extraction = _extraction(html)
    assert "[![Linked](https://example.com/docs/link.png)](/x)" in extraction.markdown
    assert (
        "## ![Heading](https://example.com/docs/head.png) Title" in extraction.markdown
    )


def test_image_urls_keep_document_order_and_dedupe():
    html = (
        "<html><head><title>Order</title></head><body><article><h1>Order</h1>"
        "<p>"
        + "This is a real paragraph with enough words to count as content. "
        * 4
        + "</p>"
        "<p>"
        + "This is a real paragraph with enough words to count as content. "
        * 4
        + "</p>"
        "<img src='https://example.com/b.png' alt='B'>"
        "<img src='https://example.com/a.png' alt='A'>"
        "<img src='https://example.com/b.png' alt='B again'>"
        "</article></body></html>"
    )
    extraction = _extraction(html)
    assert extraction.image_urls == [
        "https://example.com/b.png",
        "https://example.com/a.png",
    ]


def test_browser_context_keeps_images_and_private_cookies_out_of_dump():
    page = MagicMock()
    page.url = "https://example.com/dashboard"
    page.content.return_value = (
        "<html><body><article><h1>Dash</h1><p>" + "Metrics here. " * 10 + "</p>"
        "<img src='/chart.png' alt='Chart'>"
        "<img src='https://cdn.example.com/photo.png' alt='Photo'>"
        "<img src='http://example.com/other.png' alt='Other'>"
        "</article></body></html>"
    )
    page.context.cookies.return_value = [{"name": "sid", "value": "SECRET"}]

    result = extract_browser_context(page, challenged=True)

    page.context.cookies.assert_called_once_with(["https://example.com/chart.png"])
    assert result.image_urls == [
        "https://example.com/chart.png",
        "https://cdn.example.com/photo.png",
        "http://example.com/other.png",
    ]
    assert result._image_cookies == {"https://example.com/chart.png": "sid=SECRET"}
    dumped = result.model_dump_json() + str(result.model_dump())
    assert "SECRET" not in dumped
    assert "_image_cookies" not in dumped


def test_image_label_falls_back_to_figure_caption():
    from app.core.retriever import _extract_document

    body = "<p>" + "Architecture overview text for the system. " * 20 + "</p>"
    html = (
        f"<html><body><article>{body}<figure>"
        '<img src="/arch.png"><figcaption>System  architecture</figcaption>'
        f"</figure>{body}</article></body></html>"
    )
    extraction = _extract_document(html, "https://example.com/docs/")

    url = "https://example.com/arch.png"
    assert extraction.image_urls == [url]
    assert extraction.image_alts[url] == "System architecture"


def test_main_region_keeps_figures_readability_would_drop():
    """Component-based docs pages put screenshots in <figure> blocks with little text.

    Readability scored those blocks out, losing the images on real protected pages.
    """
    from app.core.retriever import _extract_document

    sections = "".join(
        f'<div class="flex flex-col"><h2>Step {n}</h2><p>{"Walk through this step carefully. " * 8}</p>'
        f'<div class="flex"><figure class="w-full"><div class="relative">'
        f'<img src="/step-{n}.png" alt="Step {n} screenshot"></div>'
        f"<figcaption>Step {n}</figcaption></figure></div></div>"
        for n in range(1, 4)
    )
    html = (
        "<html><body><nav><a href='/'>Home</a><img src='/logo.png' alt='Logo'></nav>"
        f"<main>{sections}<button>Next</button></main>"
        "<footer>Copyright</footer></body></html>"
    )
    extraction = _extract_document(html, "https://docs.example.com/submit/")

    assert extraction.image_urls == [
        f"https://docs.example.com/step-{n}.png" for n in range(1, 4)
    ]
    assert "![Step 2 screenshot](https://docs.example.com/step-2.png)" in extraction.markdown
    assert "Home" not in extraction.markdown
    assert "Copyright" not in extraction.markdown
    assert "Next" not in extraction.markdown


def test_multiple_main_regions_fall_back_to_readability():
    from bs4 import BeautifulSoup

    from app.core.retriever import _main_content

    body = "<p>" + "Content text here. " * 20 + "</p>"
    soup = BeautifulSoup(f"<article>{body}</article><article>{body}</article>", "lxml")
    assert _main_content(soup) is None


def test_nested_main_regions_use_outermost():
    """App shells nest <main> in <main>; readability then picked a hidden dropdown list."""
    from app.core.retriever import _extract_document

    options = "".join(f"<div>Category option {n}</div>" for n in range(60))
    html = (
        "<html><body><main><main><h2>Project Dashboard</h2>"
        f"<p>{'Your tasks and scores for this project. ' * 5}</p>"
        "<p>No tasks claimed yet</p></main></main>"
        f"<div role='listbox'>{options}</div></body></html>"
    )
    markdown = _extract_document(html, "https://app.example.com/tasks").markdown

    assert "Project Dashboard" in markdown
    assert "No tasks claimed yet" in markdown
    assert "Category option" not in markdown


def test_icon_sized_images_and_accordion_headings():
    """Avatars/logos are not content images; FAQ accordions keep their questions."""
    from app.core.retriever import _extract_document

    html = (
        "<html><body><main>"
        f"<p>{'Opportunities that might interest you this week. ' * 4}</p>"
        '<img src="/avatar.webp" width="20px" height="20px" alt="">'
        '<img src="/logo.png" width="24" height="24" alt="Acme">'
        '<img src="/diagram.png" width="600" height="400" alt="Flow">'
        "<h3><button aria-expanded='false'>How do payments work?</button></h3><button aria-expanded='false'>Sort by</button>"
        "<button>Claim task</button>"
        "</main></body></html>"
    )
    extraction = _extract_document(html, "https://app.example.com/")

    assert extraction.image_urls == ["https://app.example.com/diagram.png"]
    assert "Acme" in extraction.markdown
    assert "### How do payments work?" in extraction.markdown
    assert "Claim task" not in extraction.markdown
    assert "Sort by" not in extraction.markdown
