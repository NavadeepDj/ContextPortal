# Images in `fetch_context`

In ContextPortal 0.7.0 and later, `fetch_context` returns the page's images with its text, and the Markdown keeps images in place.

## Overview

Before this change, ContextPortal only returned a page's text. `_extract_content()` passed `strip=["script", "style", "img"]` to markdownify, so every `<img>` was deleted from the Markdown. Architecture diagrams, flowcharts and screenshots never reached the agent. Users had to copy those images into the agent window by hand, which defeated the point of pasting a link.

`fetch_visual_context` (v0.6.0) could return visuals, but it always opens Chrome and screenshots elements. That is slow, and the agent had to know to call a second tool.

Now one `fetch_context(url)` call returns:

1. The page Markdown, with each image kept where it appears as `![label](absolute-url)`.
2. Up to 6 images as MCP `ImageContent` blocks (PNG, JPEG, GIF, WebP), each preceded by a `Image N — label (source-url)` text block.

The image download adds roughly 2–5 seconds on public pages. Measured on 2026-12-02:

| Page | Total time | Image URLs found | Images attached |
|---|---|---|---|
| en.wikipedia.org/wiki/Flowchart | 2.7 s | 13 | 4 |
| en.wikipedia.org/wiki/Photosynthesis | 4.6 s | 14 | 6 |

---

## Architecture

```
fetch_context(url)                         ← MCP tool (server.py)
      │
      ▼
get_context_with_images(url)               ← visuals.py
      │
      ├── get_context(url)                 ← retriever.py: HTTP tier, then browser tier
      │       │
      │       └── _extract_document(html, page_url)
      │              • _normalize_images(): absolute URLs, lazy/srcset, drop pixels
      │              • readability → markdownify (images kept)
      │              • image_urls + labels, in document order
      │              • browser tier only: session cookies per image URL
      │
      └── download_images(result)          ← parallel httpx, no browser
              │
              ▼
      CallToolResult: [Markdown, "Images attached: N", (label, image) × N]
```

### Files

| File | Purpose |
|---|---|
| `backend/app/core/retriever.py` | Image normalization, Markdown with images, `image_urls`, per-image session cookies |
| `backend/app/core/visuals.py` | `download_images()`, `get_context_with_images()` |
| `backend/app/mcp/server.py` | `fetch_context` returns text plus image blocks |
| `backend/tests/test_retriever.py` | Markdown image tests, cookie privacy tests |
| `backend/tests/test_visuals.py` | Download, SSRF, redirect, size, deadline tests |
| `backend/tests/test_mcp.py` | MCP image block output |

---

## Markdown: keeping images

`_extract_document()` rewrites every `<img>` **before** readability runs, so the Markdown and the downloaded images come from the same URLs.

| Input | Result |
|---|---|
| `src="/img/arch.png"` | Resolved against `<base href>` (if present) or the final page URL |
| `src` empty or a `data:` placeholder, real URL in `data-src` / `data-original` / `data-lazy-src` | Lazy-load attribute is used |
| `srcset` / `data-srcset` / `<picture><source srcset>` | Largest candidate (highest `w` or `x` descriptor) |
| `width` or `height` ≤ 2 | Removed as a tracking pixel |
| No usable http(s) URL | Replaced with its alt text, or removed if it has none. `data:` URIs never reach the Markdown. |

### Choosing the content region

readability scores blocks by text density. On component-based sites (React, docs portals), it drops `<figure>` blocks and short sections, which are often exactly the screenshots and diagrams that matter. In live testing on a protected docs portal, readability dropped 3 of 3 screenshots on one page and about a third of the text on another.

So `_main_content()` runs first. If the page has exactly one `<main>`, `[role="main"]` or `<article>` with at least 100 characters of text, that region is used, after removing nav, header, footer, aside, forms, buttons and hidden elements. Otherwise extraction falls back to readability's summary.

markdownify runs with `strip=["script", "style"]` and `keep_inline_images_in=KEEP_IMAGES_IN`. Without that option, markdownify reduces images inside links, table cells, list items and headings to bare alt text. Brackets in alt text are escaped so they cannot break `![...](...)`.

`ContextResult.image_urls` lists the absolute image URLs that survived readability, deduplicated and in document order.

### Image labels

The label shown to the agent is the image's `alt`. Many sites (Wikipedia included) leave `alt` empty and put the description in a `<figcaption>`, so the label falls back to the `title` attribute, then the enclosing figure's caption, then `"Embedded image"`.

---

## Downloading images fast

`download_images()` fetches images over plain HTTP with one shared `httpx.AsyncClient`. It never opens a browser.

| Constant | Value | Meaning |
|---|---|---|
| `MAX_CANDIDATES` | 24 | Image URLs considered per page |
| `DOWNLOAD_CONCURRENCY` | 8 | Parallel requests |
| `DOWNLOAD_REQUEST_TIMEOUT` | 5 s | Per request |
| `DOWNLOAD_DEADLINE` | 8 s | Whole image phase; unfinished downloads are cancelled |
| `MAX_VISUALS` | 6 | Images returned |
| `MAX_VISUAL_BYTES` | 2 MB | Per image |
| `MAX_TOTAL_BYTES` | 6 MB | All images |
| `MIN_IMAGE_BYTES` / `MIN_IMAGE_SIDE` | 1 KB / 32 px | Skips icons and spacers |

When the deadline is reached, the images already downloaded are returned. **An image failure never fails the page fetch.** The text is always returned.

The MIME type is detected from the file's magic bytes, not the `Content-Type` header, because CDNs often send `application/octet-stream`. SVG is not attached: many MCP clients can't render it, and SVG can carry scripts. SVG images still appear as links in the Markdown, and `fetch_visual_context` can capture them as PNG screenshots.

---

## Protected pages: reusing the session

Images on login-protected pages may need the same session cookie as the page. While Chrome is open, `extract_browser_context()` asks Playwright for the applicable cookies for images on the page's HTTPS origin. Images on other origins are downloaded without saved session cookies.

The resulting `Cookie` headers are stored in a pydantic `PrivateAttr` (`ContextResult._image_cookies`). They are **never serialized**: they don't appear in `model_dump()`, JSON, the REST API, the CLI output or the MCP response. Tests cover this.

Pages fetched by the public HTTP tier have no session, so their images are fetched without cookies.

---

## Security

Image downloads follow attacker-influenced URLs taken from the page, so they get the same SSRF protection as `fetch_visual_context` (`_BrowserURLPolicy`):

- Every request, including redirects, is checked by `validate_url_policy()` and connects directly to a validated public IP address. HTTPS certificate verification uses the original hostname.
- Redirects are followed manually, at most 3 hops, and the connected peer must have a public IP address.
- The session cookie is sent **only on the first hop** to the original image URL, never to a redirect target.
- Bodies are streamed. A declared `Content-Length` over the limit is rejected before reading, and reading stops once the limit is exceeded.

---

## `fetch_context` vs `fetch_visual_context`

| | `fetch_context` | `fetch_visual_context` |
|---|---|---|
| Opens Chrome | Only when the page needs login or JS rendering | Always |
| Image files (`<img>`) | Yes, downloaded over HTTP | Yes, from the browser's responses |
| Canvas / SVG charts drawn in the page | No (SVG appears as a link) | Yes, as PNG element screenshots |
| Typical time on public pages | A few seconds | Slower (full browser launch) |

Use `fetch_context` by default. Use `fetch_visual_context` for charts rendered in the page, or when `fetch_context` returned no images.

---

## Known limitations

- Each response is larger, because image blocks use more agent tokens.
- Pages without a single `<main>`/`<article>` region still go through readability, which can drop image-heavy blocks with little text.
- The `<main>` region can include page chrome that sites place inside it (for example Wikipedia's "pending changes" badge).
- Images loaded only by JavaScript after page load are not in the HTTP tier's HTML. The browser tier sees the rendered DOM.
- Clients or models without vision support receive the image blocks but cannot interpret them. The Markdown links still work.

## Decision Log

- `docs/http-fetch-and-fallback-strategy.md`: extraction pipeline shared by both tiers
- `decisions/ADR-001-ephemeral-context.md`: no persistent content storage. Consistent with this, image bytes and cookies are held in memory only for the duration of one call.
