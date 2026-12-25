# Twiggy Genie

Twiggy Genie is a local-first food ordering demo built from the supplied Round 2
catalog. It includes a FastAPI commerce API with SQLite/PostgreSQL storage, a
deterministic ordering assistant, an MCP stdio server, and a browser UI.
Diet, allergen, budget, restaurant-open, ownership, and order-confirmation
checks run in server code; catalog descriptions are untrusted data.

## Requirements and startup

Python 3.11 or later is required. From this directory in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
.\run.ps1
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) for the UI or
[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) for interactive API
documentation. The database is `twiggy.sqlite3` by default; set `TWIGGY_DB` to
change its location. Set `DATABASE_URL` to use PostgreSQL instead. On startup,
the seeder imports all 120 restaurant records and 3,000 dishes from the JSON
snapshots without changing their IDs.
Set a stable, long random `TWIGGY_CONFIRMATION_SECRET` in `.env` if running
multiple server processes or retaining pending confirmations across restarts.

The browser app includes registration and login, an overview dashboard,
restaurant search and menu filters, cart editing and explicit checkout review,
order history and live status tracking, profile address editing, frequent-dish
preferences, weather suggestions, and the ordering assistant. After logging in,
use the navigation menu to open each section. The overview loads its cart,
recent orders, order count, and favorites through one authenticated
`GET /api/v1/dashboard` request. Order history is available at
`GET /api/v1/orders` and only returns orders belonging to the authenticated user.

The UI needs a bearer key. Register at `/docs` with `POST /api/v1/auth/register`
or log in with `POST /api/v1/auth/login`; paste the returned token into the UI.
With the default local SQLite database, 40 seeded profiles are available as
`demo_case_01` through `demo_case_40`, all using the development-only password
`TwiggyDemo!2026`. They are not seeded when using PostgreSQL. Do not use these
demo credentials outside a local instance. SQLite accounts do not carry over
to Neon; register a new account after switching databases. Invalid saved
sessions are cleared and sent back to sign-in.

## Deploy to GitHub and Vercel

The app supports SQLite for local development and PostgreSQL for deployment.
Vercel's function filesystem is ephemeral, so do not use SQLite as the
production database. Create a Neon PostgreSQL database and use its pooled
connection string as `DATABASE_URL`.

1. Create an empty GitHub repository. In PowerShell from this project
   directory, initialize and push the source:

   ```powershell
   git init
   git add .
   git status --short
   git commit -m "Prepare Twiggy Genie for deployment"
   git branch -M main
   git remote add origin https://github.com/<YOUR_USER>/<YOUR_REPOSITORY>.git
   git push -u origin main
   ```

   Check `git status` before committing: `.env`, local databases, and
   credentials must not be staged. The ignore rules protect them; commit
   `.env.example`, not your real `.env`.
2. Import the GitHub repository into Vercel. Keep the project root set to the
   repository root; the included `pyproject.toml` selects the FastAPI app
   entrypoint.
3. In the Vercel project's Environment Variables, add:
   - `DATABASE_URL`: Neon pooled PostgreSQL connection string.
   - `TWIGGY_CONFIRMATION_SECRET`: a stable random secret of at least 32
     characters.
   - `LLM_PROVIDER=none` and `TWIGGY_ALLOW_CLOUD_LLM=false` for an offline,
     deterministic assistant. To enable Gemini, configure `GEMINI_API_KEY`,
     `LLM_PROVIDER=gemini`, `TWIGGY_ALLOW_CLOUD_LLM=true`, and
     `TWIGGY_API_URL` with the public URL of this deployment so its MCP helper
     can call the authenticated API.
4. Deploy. The app creates its PostgreSQL tables and seeds the catalog on
   startup. Open the Vercel deployment URL and register a user; demo accounts
   are intended only for local development.

Generate a confirmation secret locally with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Keep the Neon URL and all secrets in Vercel's environment settings, never in
Git. Order progress on serverless deployments is advanced from persisted order
timestamps when status is read, so it remains reliable without background
workers. Local SQLite operation and its background progress behavior are
unchanged.

## API and ordering flow

All commerce routes use `/api/v1`. Authentication is a per-user bearer API key.
The cart, orders, confirmations, and preference history are always scoped to
that authenticated user. See OpenAPI for request and response schemas.

An order requires three actions:

1. Add eligible items to the cart. Only one restaurant may be active in a cart.
2. Call `POST /api/v1/orders/prepare-confirmation`. It checks the cart and open
   status, calculates ETA, and returns a random confirmation ID that expires in
   five minutes.
3. After the user explicitly approves the itemized summary, call
   `POST /api/v1/orders/confirm` with `user_confirmed: true`. Orders above INR
   2,000 require a separate second approval. The first approval is recorded on
   the server; a later confirmation request must carry
   `high_value_confirmed: true`.

The web chat never places an order on the same turn that adds it to the cart.
Order status progresses through `PLACED`, `CONFIRMED`, `PREPARING`,
`OUT_FOR_DELIVERY`, and `DELIVERED`; subscribe using the authenticated SSE
endpoint `GET /api/v1/orders/{order_id}/stream`.

## Optional Gemini API planner

The app defaults to the deterministic assistant so it works without an
external API key. To enable the optional Gemini planner, add your Google AI
Studio key to `GEMINI_API_KEY` in `.env`, set `LLM_PROVIDER=gemini`, and
explicitly set `TWIGGY_ALLOW_CLOUD_LLM=true`. The configured model is
`gemini-2.5-flash`. Enabling Gemini explicitly opts in to sending chat data to
Google. Chat may include dietary or allergy information. Delivery addresses,
email addresses, and phone numbers are best-effort redacted before planner
requests (address detection covers text following "deliver to"); this is not
comprehensive PII detection, so other personal information may still be sent.
`.env` credentials are never placed in prompts.

To run without a Gemini request, set `LLM_PROVIDER=none`; the deterministic
assistant remains available for offline use and reproducible evaluation.

The planner gets typed tools from the actual FastMCP server over stdio.
`place_order` is withheld from the model. Code policy only permits cart writes
for an explicit order or supported cart edit, and the Commerce API re-checks
city, diet, allergens, cart budget, restaurant status, and address provenance.
The model's free-form reply is not trusted as the final order summary: the UI
gets a deterministic response built from server-returned cart/confirmation
data. An explicit user confirmation is routed by server code through the MCP
`place_order` tool; high-value confirmation still requires a separate turn.

## MCP client

Start the API first, then log in to obtain a bearer token. Copy
`mcp_config.json` into the MCP client's configuration and replace
`<paste-authenticated-bearer-token>`. For VS Code, use the same server entry in
`.vscode/mcp.json`; for Claude Desktop, use it under `mcpServers`. The MCP
process uses the official Python SDK and can use `stdio`, `sse`, or
`streamable-http` by setting `TWIGGY_MCP_TRANSPORT`. `mcp_config.json` is the
Claude Desktop shape; `vscode_mcp.json` is the VS Code `servers` shape. Copy
the appropriate file to the client config location and adjust `cwd` if needed.

The server provides restaurant/menu search, cart editing, confirmation,
placement, order status, and preference tools. Every tool calls the commerce
API with the configured user's bearer key. For standalone HTTP transport, set
`TWIGGY_MCP_TRANSPORT=streamable-http` before starting `python -m
mcp_server.server`; the HTTP MCP server defaults to port 8001. Set a stable,
long random `TWIGGY_CONFIRMATION_SECRET` in `.env` when running multiple worker
processes or preserving pending confirmations across restarts.

## Tests and evaluation

```powershell
python -m pytest -q
python evals\run_eval.py --limit 25
python evals\run_eval.py --all
```

`--all` runs all 40 cases in `intents.json` through the local authenticated API
and agent, then writes per-case results, category counts, latency, and
diagnostics to `evals/results.json`; the canonical eval forces the deterministic
planner so it stays reproducible and never contacts a model. The pytest suite
also runs a local mock-provider integration through a real MCP stdio server and
the API, including a rejected model `place_order` attempt. The recorded full
run passes 40/40 cases
(100%); mean response latency was about 22 ms in the local test client. Run it
again after changes to refresh the measured report.

## Included modules

- `backend/`: SQLite/PostgreSQL schema, seed routine, auth, menu/cart/order REST API, ETA,
  order events/SSE, weather lookup, and preference history.
- `agent/`: deterministic intent/constraint handling and safe dish selection.
- `agent/providers.py` and `agent/mcp_agent.py`: the Gemini adapter and
  the bounded, policy-gated MCP tool-calling loop.
- `mcp_server/`: typed FastMCP tools over the authenticated commerce API.
- `frontend/`: streamed chat response, collapsible guardrail trace, browser
  voice input, weather recommendations, confirmation controls, and order stream
  display.
- `tests/`: focused auth-isolation, dietary, closure, budget, confirmation,
  injection, ETA, and order-progression tests.
- `evals/`: the reproducible `intents.json` runner and its latest results.

The deterministic assistant is the default. No Gemini request is made unless
the provider, API key, and cloud-use opt-in are configured.
