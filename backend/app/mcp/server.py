import asyncio
import logging
from base64 import b64encode

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ContentBlock, ImageContent, TextContent

from app.core.retriever import ContextResult, FetchError
from app.core.search import format_results_as_markdown, search
from app.core.security import validate_url_policy
from app.core.visuals import (
    VisualContext,
    VisualURLPolicyError,
    get_context_with_images,
    get_visual_context,
)

# Initialize the MCP Server
mcp = MCPServer(
    "ContextPortal",
    instructions=(
        "ContextPortal retrieves web content for AI agents — including "
        "pages behind login walls, SSO portals, and authenticated dashboards.\n"
        "\n"
        "EFFICIENT USAGE (aim for 1–2 tool calls total):\n"
        "• Know the URL? → call fetch_context directly. One call. Done.\n"
        "• fetch_context also returns the page's images (diagrams, flowcharts, photos) "
        "alongside the text when they can be downloaded.\n"
        "• Need charts or canvas/SVG visuals rendered in the page, or fetch_context "
        "returned no images? → call fetch_visual_context for the page URL.\n"
        "• Don't know the URL? → call search_context ONCE with a simple, "
        "natural query, pick the best URL from results, then call "
        "fetch_context on it. Two calls. Done.\n"
        "\n"
        "AVOID THESE COMMON MISTAKES:\n"
        "• Multiple search attempts — one well-phrased query is enough. "
        "If the first search reveals the domain, try fetch_context on it "
        "directly instead of searching again.\n"
        "• Fetching help articles or documentation ABOUT a site when your "
        "goal is the site itself (e.g. don't fetch a support article "
        "about a dashboard — fetch the dashboard).\n"
        "• Any preparation before calling these tools (reading source code, "
        "env files, configs, etc.) — just call the tools.\n"
    ),
)


def _format_context(result: ContextResult) -> str:
    return (
        f"# {result.title or 'Untitled Document'}\n"
        f"**Source URL**: {result.url}\n"
        f"**Retrieval Method**: {result.retrieval_method} (Authenticated: {result.authentication_label})\n"
        f"---\n\n"
        f"{result.content}"
    )


@mcp.tool()
async def fetch_context(url: str) -> CallToolResult:
    """Fetch clean markdown content and the page's images from any URL.

    Returns the page text as Markdown, plus the page's images (diagrams,
    flowcharts, photos) as PNG, JPEG, GIF, or WebP blocks when they can be
    downloaded. Images keep their place in the Markdown and are listed with
    their source URLs.

    Handles authentication automatically using the user's saved browser
    session — works on SSO-protected portals, login-walled dashboards,
    and internal tools without any extra setup.

    WHEN TO USE:
    • You have a URL → call this directly. This is the most common case.
    • You got a URL from search_context → call this to get full page content.

    The URL may redirect (e.g. a base domain to a dashboard). The content
    from the final destination is returned.

    If sign-in is needed, the tool reports authentication_required. If the
    site refuses access, it reports access_denied. Browser results can show
    Unverified when the page loaded without an observable sign-in challenge.

    For charts or canvas/SVG visuals rendered in the page, or when no images
    were returned, use fetch_visual_context instead.
    """
    if not url:
        raise ValueError("url is required")

    try:
        # Enforce security policy before any retrieval
        validate_url_policy(url)
    except ValueError as e:
        # Return a formatted error message so the agent understands why it was blocked.
        # Returning a string prefixed with 'Error:' is a common pattern for LLMs
        # when we can't directly override the is_error flag in the high-level API.
        return _text_result(f"Error: {str(e)}")

    # Delegate entirely to the retrieval orchestrator
    try:
        visual_context = await get_context_with_images(url)
    except FetchError as exc:
        raise ToolError(f"{exc.code}: {exc}") from None
    except Exception:
        error = FetchError()
        raise ToolError(f"{error.code}: {error}") from None

    return _context_result(visual_context)


def _text_result(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)])


def _context_result(visual_context: VisualContext) -> CallToolResult:
    """Markdown first, then an image list and one labeled image block per visual."""
    content: list[ContentBlock] = [
        TextContent(type="text", text=_format_context(visual_context.context))
    ]
    visuals = visual_context.visuals
    if visuals:
        content.append(
            TextContent(
                type="text",
                text=f"Images attached: {len(visuals)}. Listed in order below.",
            )
        )
    for index, visual in enumerate(visuals, start=1):
        source = visual.source_url or visual_context.context.url
        content.append(
            TextContent(
                type="text",
                text=f"Image {index} — {visual.label} ({source})",
            )
        )
        content.append(
            ImageContent(
                type="image",
                data=b64encode(visual.data).decode("ascii"),
                mime_type=visual.mime_type,
            )
        )
    return CallToolResult(content=content)


@mcp.tool()
async def fetch_visual_context(url: str) -> CallToolResult:
    """Fetch Markdown and up to six images or charts from one page URL.

    Use when the user asks about embedded images, diagrams, or charts. Uses the
    saved Chrome session, including for protected pages. Returns original
    PNG, JPEG, GIF, and WebP images and PNG captures of rendered charts.
    Image interpretation requires a client and model with vision support.
    """
    try:
        validate_url_policy(url)
    except ValueError as exc:
        raise ToolError(f"url_policy: {exc}") from None

    try:
        result = await get_visual_context(url)
    except VisualURLPolicyError as exc:
        raise ToolError(f"url_policy: {exc}") from None
    except FetchError as exc:
        raise ToolError(f"{exc.code}: {exc}") from None
    except Exception:
        error = FetchError()
        raise ToolError(f"{error.code}: {error}") from None

    markdown = _format_context(result.context)
    if not result.visuals:
        markdown += "\n\nNo supported visuals were captured."
    content: list[ContentBlock] = [TextContent(type="text", text=markdown)]
    for index, visual in enumerate(result.visuals, start=1):
        content.append(TextContent(type="text", text=f"Image {index} — {visual.label}"))
        content.append(
            ImageContent(
                type="image",
                data=b64encode(visual.data).decode("ascii"),
                mime_type=visual.mime_type,
            )
        )
    return CallToolResult(content=content)


@mcp.tool()
async def search_context(
    query: str,
    engine: str = "google",
    num_results: int = 5,
) -> str:
    """Search the web using SerpApi and return structured results with URLs.

    Use this ONLY when you don't already know the target URL.
    After getting results, call fetch_context with the best URL — don't
    keep searching.

    SEARCH TIPS:
    • Start with simple, natural queries (e.g. "Notion API docs",
      "Jira dashboard login"). One search is usually enough.
    • If the first search reveals a domain, try fetch_context on it
      directly instead of refining the search query.
    • Avoid complex boolean operators or site: queries on the first attempt.

    Supported engines: google, google_scholar, google_news, google_maps,
    google_shopping, google_jobs, youtube, bing, and 100+ more.

    Example workflow:
    1. search_context("Handshake AI projects") -> find relevant URLs
    2. fetch_context("https://ai.joinhandshake.com/...") -> get full page
    """
    if not query:
        raise ValueError("query is required")

    if not query.strip():
        return "Error: Search query cannot be empty."

    try:
        response = await asyncio.to_thread(search, query, engine, num_results)
        return format_results_as_markdown(response)
    except ValueError as e:
        return f"Error: {str(e)}"
    except Exception as e:
        return f"Error performing search: {str(e)}"


def main() -> None:
    """Run the MCP server over STDIO transport."""
    # HTTPX INFO logs include complete request URLs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # MCPServer provides a synchronous run method that handles asyncio internally
    mcp.run()


if __name__ == "__main__":
    main()
