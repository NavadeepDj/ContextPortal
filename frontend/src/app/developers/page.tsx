import type { Metadata } from "next";
import type { ReactNode } from "react";
import { ArrowUpRight } from "lucide-react";
import { Footer } from "@/components/footer";
import { Navbar } from "@/components/navbar";
import { CodeExample } from "./code-example";

const repository = "https://github.com/NavadeepDj/ContextPortal";

export const metadata: Metadata = {
  title: "Developer guide | ContextPortal",
  description:
    "Install ContextPortal, connect it to an MCP client, fetch protected pages and charts, and run the project locally.",
};

const sections = {
  install: { id: "install", title: "Install and sign in" },
  mcpSetup: { id: "mcp-setup", title: "Connect an MCP client" },
  mcpTools: { id: "mcp-tools", title: "MCP tools" },
  httpApi: { id: "http-api", title: "Local HTTP API" },
  contribute: { id: "contribute", title: "Contribute" },
} as const;

const tools = [
  {
    name: "fetch_context(url)",
    description:
      "Get Markdown from a public or protected page. With the inline-image update, images stay in place in the Markdown and up to six PNG, JPEG, GIF, or WebP files are attached.",
  },
  {
    name: "fetch_visual_context(url)",
    description:
      "Get Markdown and up to six visuals. Embedded PNG, JPEG, GIF, and WebP images are returned as original files. Canvas and inline SVG charts are captured individually. Use a vision-capable MCP client and model to interpret them.",
  },
  {
    name: "search_context(query)",
    description:
      "Find candidate page URLs through SerpApi. Set SERPAPI_API_KEY in the environment of the MCP server process, then fetch the result you need.",
  },
];

function InlineCode({ children }: { children: ReactNode }) {
  return <code className="rounded bg-zinc-800/70 px-1.5 py-0.5 text-[0.86em] text-zinc-100">{children}</code>;
}

function GuideSection({
  section,
  children,
}: {
  section: (typeof sections)[keyof typeof sections];
  children: ReactNode;
}) {
  return (
    <section id={section.id} className="scroll-mt-24 border-b border-zinc-800 pb-10 last:border-0 last:pb-0 sm:pb-12">
      <h2 className="mb-4 text-2xl font-semibold tracking-tight text-white sm:text-[1.7rem]">
        {section.title}
      </h2>
      {children}
    </section>
  );
}

export default function DevelopersPage() {
  return (
    <div className="flex min-h-screen flex-col">
      <Navbar />
      <main className="mx-auto w-full max-w-7xl flex-1 px-5 pb-16 sm:px-8 sm:pb-24">
        <div className="border-b border-zinc-800 pb-8 pt-12 sm:pb-10 sm:pt-16 lg:pl-[15.5rem]">
          <h1 className="text-4xl font-semibold tracking-tight text-white sm:text-5xl">
            Developer guide
          </h1>
          <p className="mt-4 max-w-xl text-base leading-7 text-zinc-400 sm:text-lg">
            Connect ContextPortal to your agent, fetch page text and visuals, or run the project from source.
          </p>
        </div>

        <div className="mt-8 grid gap-9 lg:grid-cols-[13rem_minmax(0,46rem)] lg:gap-10">
          <aside className="self-start lg:sticky lg:top-24">
            <nav aria-label="On this page" className="rounded-xl border border-zinc-800 p-4 lg:rounded-none lg:border-0 lg:p-0">
              <p className="mb-3 text-xs font-medium uppercase tracking-wider text-zinc-500">On this page</p>
              <ul className="flex flex-wrap gap-x-4 gap-y-2 text-sm lg:flex-col lg:gap-1 lg:border-l lg:border-zinc-800 lg:pl-3">
                {Object.values(sections).map(({ id, title }) => (
                  <li key={id}>
                    <a
                      href={`#${id}`}
                      className="block rounded-md px-2 py-1.5 text-zinc-300 hover:bg-zinc-900 hover:text-blue-300 focus-visible:outline-2 focus-visible:outline-blue-400"
                    >
                      {title}
                    </a>
                  </li>
                ))}
              </ul>
            </nav>
          </aside>

          <article className="min-w-0 space-y-10 text-sm leading-6 text-zinc-400 sm:space-y-12 sm:text-base sm:leading-7">
            <GuideSection section={sections.install}>
              <p>
                Install with uv and use Python 3.12 or later. Install Google Chrome to fetch pages that require a browser session.
              </p>
              <CodeExample label="Install ContextPortal" code={`uv tool install contextportal
contextportal --version`} />
              <p className="mt-4">
                Run <InlineCode>contextportal login</InlineCode> to open the dedicated Chrome window, sign in to your site, and close the window when you&apos;re done. ContextPortal reuses that profile for protected pages.
              </p>
              <CodeExample label="Try a CLI fetch" code={`contextportal fetch "https://example.com"`} />
            </GuideSection>

            <GuideSection section={sections.mcpSetup}>
              <p>
                Use the preview to see which client settings ContextPortal would change.
              </p>
              <CodeExample label="Preview client setup" code="contextportal setup --dry-run" />
              <p className="mt-4">Apply the changes, check the result, then reconnect or restart the client.</p>
              <CodeExample label="Apply and check setup" code={`contextportal setup
contextportal doctor`} />
              <p className="mt-4">
                If you configure your client by hand, the server command is <InlineCode>contextportal mcp</InlineCode> over stdio. Clients that use an <InlineCode>mcpServers</InlineCode> object can add this entry to their existing settings.
              </p>
              <CodeExample label="Manual MCP configuration" code={`{
  "mcpServers": {
    "context-portal": {
      "command": "contextportal",
      "args": ["mcp"]
    }
  }
}`} />
            </GuideSection>

            <GuideSection section={sections.mcpTools}>
              <dl className="divide-y divide-zinc-800 rounded-xl border border-zinc-800 bg-zinc-900/30">
                {tools.map(({ name, description }) => (
                  <div key={name} className="px-4 py-4 sm:px-5">
                    <dt><InlineCode>{name}</InlineCode></dt>
                    <dd className="mt-2 text-sm leading-6">{description}</dd>
                  </div>
                ))}
              </dl>
              <p className="mt-4">
                Inline image attachments in <InlineCode>fetch_context</InlineCode> require a build from{" "}
                <a
                  href={`${repository}/blob/main/docs/images-in-fetch-context.md`}
                  className="text-blue-300 underline underline-offset-4 hover:text-blue-200"
                >
                  GitHub main
                </a>{" "}
                that includes the update. PyPI version 0.6.0 provides <InlineCode>fetch_visual_context</InlineCode> for page images and canvas or SVG charts.
              </p>
              <CodeExample
                label="Try inline image retrieval"
                code="Use fetch_context to read <page URL> and explain the attached diagram."
              />
              <p className="mt-3">
                If a fetch reports <InlineCode>authentication_required</InlineCode>, sign in again with <InlineCode>contextportal login</InlineCode>. For <InlineCode>access_denied</InlineCode>, check that the signed-in account has permission to open the page.
              </p>
            </GuideSection>

            <GuideSection section={sections.httpApi}>
              <p>
                For local scripts, the FastAPI backend exposes <InlineCode>GET /c</InlineCode> and returns Markdown. Run it from a checkout and keep it bound to localhost because it can use your saved browser session.
              </p>
              <CodeExample label="Start the local API" code={`cd backend
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --no-access-log`} />
              <CodeExample label="Fetch over HTTP" code={`curl --get --data-urlencode "url=https://example.com" http://127.0.0.1:8000/c`} />
              <p className="mt-4 text-sm leading-6">
                In Windows PowerShell, use <InlineCode>curl.exe</InlineCode>. The API returns HTTP 401 for sign-in required and 403 for access denied. Access logging is disabled so requested URLs stay out of Uvicorn&apos;s logs.
              </p>
            </GuideSection>

            <GuideSection section={sections.contribute}>
              <p>Clone the repository and run the backend checks before opening a pull request.</p>
              <CodeExample label="Run the backend checks" code={`git clone https://github.com/NavadeepDj/ContextPortal
cd ContextPortal/backend
uv sync --extra dev
uv run pytest -q
uv run ruff check app/ tests/
uv run mypy app/ tests/`} />
              <p className="mt-4">To work on this website, use Node.js 20.9 or later and pnpm. Start from the repository root.</p>
              <CodeExample label="Run the website locally" code={`cd frontend
pnpm install --frozen-lockfile
pnpm dev`} />
              <ul className="mt-5 flex flex-wrap gap-x-5 gap-y-2 text-sm">
                {[
                  { href: repository, label: "Source code" },
                  { href: `${repository}/issues`, label: "Issues" },
                  { href: `${repository}/releases`, label: "Release notes" },
                ].map(({ href, label }) => (
                  <li key={label}>
                    <a href={href} className="inline-flex items-center gap-1 rounded-sm text-blue-300 hover:underline focus-visible:outline-2 focus-visible:outline-blue-400">
                      {label}<ArrowUpRight className="size-3.5" aria-hidden="true" />
                    </a>
                  </li>
                ))}
              </ul>
            </GuideSection>
          </article>
        </div>
      </main>
      <Footer />
    </div>
  );
}
