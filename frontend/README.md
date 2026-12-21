# ContextPortal website

The Next.js site contains the landing page at `/` and the developer guide at `/developers`. The guide covers CLI installation, MCP setup, visual retrieval, the local HTTP API, and repository checks.

## Run locally

Use Node.js 20.9 or later. From the repository root, run the pinned pnpm version declared in `frontend/package.json`.

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

Open the [local developer guide](http://localhost:3000/developers). Edit [the guide route](src/app/developers/page.tsx) to update the examples.

## Check changes

```bash
pnpm lint
pnpm build
```

The production build prerenders both routes. The Python backend can be run separately using the [local API guide](../docs/api-usage.md).
