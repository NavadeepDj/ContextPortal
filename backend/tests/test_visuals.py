from unittest.mock import MagicMock, patch

import pytest

from app.core.visuals import (
    MAX_VISUAL_BYTES,
    VisualURLPolicyError,
    _BrowserURLPolicy,
    _collect_visuals,
    _original_image,
    _track_image,
)

PNG = b"\x89PNG\r\n\x1a\noriginal image"
IMAGE_URL = "https://cdn.example.com/image.png"


def mock_image():
    response = MagicMock()
    response.url = IMAGE_URL
    response.headers = {"content-type": "image/png"}
    response.server_addr.return_value = {"ipAddress": "93.184.216.34", "port": 443}
    response.request.sizes.return_value = {"responseBodySize": len(PNG)}
    response.body.return_value = PNG
    element = MagicMock()
    element.bounding_box.return_value = {"width": 210, "height": 120}
    element.evaluate.side_effect = [
        "img",
        {"url": IMAGE_URL, "alt": "A diagram", "pixels": 25200},
    ]
    return element, response


def test_visuals_use_original_image_and_only_capture_drawn_chart():
    page = MagicMock()
    image, response = mock_image()
    chart = MagicMock()
    chart.bounding_box.return_value = {"width": 300, "height": 200}
    chart.evaluate.return_value = "canvas"
    chart.screenshot.return_value = PNG + b" chart"
    page.locator.return_value.first.count.return_value = 1
    page.locator.return_value.first.locator.return_value.all.return_value = [
        image,
        chart,
    ]

    visuals = _collect_visuals(page, {IMAGE_URL: response}, MagicMock())

    assert [visual.data for visual in visuals] == [PNG, PNG + b" chart"]
    assert visuals[0].label == "A diagram"
    image.screenshot.assert_not_called()
    chart.screenshot.assert_called_once()


def test_original_image_with_private_peer_or_oversized_body_is_skipped():
    for peer, size in [
        ("127.0.0.1", len(PNG)),
        ("93.184.216.34", MAX_VISUAL_BYTES + 1),
    ]:
        element, response = mock_image()
        element.evaluate.side_effect = None
        element.evaluate.return_value = {"url": IMAGE_URL, "alt": "", "pixels": 25200}
        response.server_addr.return_value = {"ipAddress": peer, "port": 443}
        response.request.sizes.return_value = {"responseBodySize": size}

        assert (
            _original_image(
                element, {IMAGE_URL: response}, MagicMock(), MAX_VISUAL_BYTES
            )
            is None
        )
        response.body.assert_not_called()


def test_image_redirect_is_matched_to_embedded_url():
    page = MagicMock()
    _, response = mock_image()
    response.ok = True
    response.frame = page.main_frame
    response.request.resource_type = "image"
    response.request.url = IMAGE_URL
    response.request.redirected_from.url = "https://example.com/diagram"
    response.request.redirected_from.redirected_from = None
    images = {}

    _track_image(page, response, images)

    assert images["https://example.com/diagram"] is response
    assert images[IMAGE_URL] is response


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "::1", "169.254.169.254", "224.0.0.1", "0.0.0.0"],
)
def test_visual_policy_rejects_hosts_resolving_to_non_public_addresses(address):
    with patch(
        "socket.getaddrinfo", return_value=[(None, None, None, None, (address, 0))]
    ):
        with pytest.raises(VisualURLPolicyError, match="non-public"):
            _BrowserURLPolicy().check("https://example.com")


def test_browser_blocks_private_redirect_before_continuing_request():
    page = MagicMock()
    session = page.context.new_cdp_session.return_value
    policy = _BrowserURLPolicy()
    policy.attach(page)
    handler = session.on.call_args.args[1]
    with patch(
        "socket.getaddrinfo",
        return_value=[(None, None, None, None, ("93.184.216.34", 0))],
    ):
        handler({"requestId": "first", "request": {"url": "https://example.com"}})
        handler(
            {
                "requestId": "second",
                "redirectedRequestId": "first",
                "request": {"url": "http://127.0.0.1/"},
            }
        )

    session.send.assert_any_call("Fetch.continueRequest", {"requestId": "first"})
    session.send.assert_called_with(
        "Fetch.failRequest", {"requestId": "second", "errorReason": "BlockedByClient"}
    )


# ── download_images (HTTP path) ───────────────────────────────────────────────

import asyncio  # noqa: E402
import struct  # noqa: E402

import httpx  # noqa: E402

from app.core import visuals as visuals_module  # noqa: E402
from app.core.retriever import ContextResult  # noqa: E402
from app.core.visuals import download_images  # noqa: E402

PAGE_URL = "https://example.com/docs/page"
PUBLIC_ADDRESS = [(None, None, None, None, ("93.184.216.34", 0))]
PRIVATE_ADDRESS = [(None, None, None, None, ("10.0.0.5", 0))]


def png_bytes(width: int = 100, height: int = 100, size: int = 2048) -> bytes:
    header = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x06\x00\x00\x00"
    )
    return header + b"\x00" * max(0, size - len(header))


def make_result(urls, cookies=None, alts=None):
    result = ContextResult(
        url=PAGE_URL,
        content="# Page",
        retrieval_method="http",
        authenticated=False,
        image_urls=list(urls),
    )
    result._image_cookies = cookies or {}
    result._image_alts = alts or {}
    return result


def image_client(handler, monkeypatch):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def factory(**kwargs):
        return real_client(transport=transport, **kwargs)

    monkeypatch.setattr(visuals_module.httpx, "AsyncClient", factory)


def original_url(request):
    return f"{request.url.scheme}://{request.headers['host']}{request.url.path}"


@pytest.fixture
def public_dns():
    with patch("socket.getaddrinfo", return_value=PUBLIC_ADDRESS):
        with patch("app.core.visuals._peer_is_public", return_value=True):
            yield


async def test_download_images_happy_path_png(monkeypatch, public_dns):
    body = png_bytes()

    def handler(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "cdn.example.com"
        assert request.extensions["sni_hostname"] == "cdn.example.com"
        return httpx.Response(
            200, content=body, headers={"content-type": "application/octet-stream"}
        )

    image_client(handler, monkeypatch)
    url = "https://cdn.example.com/flow.png"
    result = make_result([url], alts={url: "Flow diagram"})

    visuals = await download_images(result)

    assert len(visuals) == 1
    assert visuals[0].mime_type == "image/png"
    assert visuals[0].label == "Flow diagram"
    assert visuals[0].source_url == url
    assert visuals[0].data == body


async def test_download_images_blocks_private_ip(monkeypatch):
    seen = []

    def handler(request):
        seen.append(original_url(request))
        return httpx.Response(200, content=png_bytes())

    image_client(handler, monkeypatch)
    with patch("socket.getaddrinfo", return_value=PRIVATE_ADDRESS):
        visuals = await download_images(
            make_result(["https://internal.example.com/a.png"])
        )

    assert visuals == []
    assert seen == []


async def test_download_images_blocks_redirect_to_private_ip(monkeypatch):
    seen = []

    def handler(request):
        seen.append(original_url(request))
        return httpx.Response(
            302, headers={"location": "https://intranet.example.com/secret.png"}
        )

    def resolve(host, *args, **kwargs):
        return PUBLIC_ADDRESS if host == "cdn.example.com" else PRIVATE_ADDRESS

    image_client(handler, monkeypatch)
    with (
        patch("socket.getaddrinfo", side_effect=resolve),
        patch("app.core.visuals._peer_is_public", return_value=True),
    ):
        visuals = await download_images(make_result(["https://cdn.example.com/r.png"]))

    assert visuals == []
    assert seen == ["https://cdn.example.com/r.png"]


async def test_download_images_rejects_oversized_body(monkeypatch, public_dns):
    def handler(request):
        return httpx.Response(200, content=png_bytes(size=MAX_VISUAL_BYTES + 1))

    image_client(handler, monkeypatch)
    visuals = await download_images(make_result(["https://cdn.example.com/big.png"]))

    assert visuals == []


async def test_download_images_skips_svg_html_and_non_images(monkeypatch, public_dns):
    bodies = {
        "https://cdn.example.com/a.svg": b"<svg xmlns='http://www.w3.org/2000/svg'>"
        + b" " * 2048
        + b"</svg>",
        "https://cdn.example.com/b.html": b"<html>" + b"x" * 2048,
        "https://cdn.example.com/c.png": png_bytes(),
    }

    def handler(request):
        return httpx.Response(200, content=bodies[original_url(request)])

    image_client(handler, monkeypatch)
    visuals = await download_images(make_result(list(bodies)))

    assert [visual.source_url for visual in visuals] == [
        "https://cdn.example.com/c.png"
    ]


async def test_download_images_sends_cookie_only_on_first_hop_for_its_url(
    monkeypatch, public_dns
):
    first = "https://example.com/a.png"
    second = "https://cdn.example.com/b.png"
    moved = "https://example.com/moved.png"
    cookie_headers = []

    def handler(request):
        url = original_url(request)
        cookie_headers.append((url, request.headers.get("cookie")))
        if url == first:
            return httpx.Response(
                302, headers={"location": "/moved.png", "set-cookie": "sid=other; Path=/"}
            )
        if url == second:
            assert request.headers["referer"] == "https://example.com/"
            return httpx.Response(200, content=png_bytes(size=3000))
        return httpx.Response(200, content=png_bytes())

    image_client(handler, monkeypatch)
    result = make_result(
        [first, second], cookies={first: "sid=SECRET", second: "sid=OTHER"}
    )

    visuals = await download_images(result)

    assert len(visuals) == 2
    # Requests run concurrently, so compare as a set rather than by order.
    assert len(cookie_headers) == 3
    assert set(cookie_headers) == {
        (first, "sid=SECRET"),
        (moved, None),
        (second, None),
    }


async def test_download_images_overall_deadline_keeps_partial_results(
    monkeypatch, public_dns
):
    monkeypatch.setattr(visuals_module, "DOWNLOAD_DEADLINE", 0.2)
    fast = "https://cdn.example.com/fast.png"
    slow = "https://cdn.example.com/slow.png"

    async def handler(request):
        if original_url(request) == slow:
            await asyncio.sleep(5)
        return httpx.Response(200, content=png_bytes())

    image_client(handler, monkeypatch)
    visuals = await download_images(make_result([fast, slow]))

    assert [visual.source_url for visual in visuals] == [fast]


async def test_download_images_failures_never_raise(monkeypatch, public_dns):
    def handler(request):
        raise httpx.ConnectError("boom")

    image_client(handler, monkeypatch)
    visuals = await download_images(make_result(["https://cdn.example.com/x.png"]))

    assert visuals == []


async def test_download_images_dedupes_identical_bytes(monkeypatch, public_dns):
    body = png_bytes()

    def handler(request):
        return httpx.Response(200, content=body)

    image_client(handler, monkeypatch)
    visuals = await download_images(
        make_result(["https://cdn.example.com/1.png", "https://cdn.example.com/2.png"])
    )

    assert len(visuals) == 1
