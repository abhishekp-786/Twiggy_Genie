# Architecture and walkthrough

## Components and request flow

```mermaid
flowchart LR
  UI[Browser chat + token stream] -->|Bearer API key| API[FastAPI /api/v1]
  MCP[MCP client] -->|stdio / HTTP tools| Tools[FastMCP server]
  Tools -->|Bearer API key| API
  API --> DB[(SQLite local / PostgreSQL deployment)]
  Seed[JSON catalog snapshots] -->|idempotent import| DB
  UI -->|SSE status stream| API
```

The API owns authentication, SQLite/PostgreSQL persistence, ownership checks,
menu filtering, cart totals, confirmation state, order events/SSE, and user
preferences. The deterministic agent combines a persistent profile with
current-message constraints, filters the catalog, and only prepares an order
summary. The optional Gemini planner uses MCP tools as thin authenticated
clients of the same API, so it cannot bypass commerce checks. The browser renders
model/catalog strings using `textContent`, not HTML.

When `LLM_PROVIDER=gemini`, an opt-in planner receives typed tool
schemas from the real FastMCP stdio server and executes a bounded tool loop.
The planner cannot see the `place_order` tool; code only
exposes mutations for explicit order/edit intents. On successful writes, the
assistant constructs the visible summary from the Commerce API result, never
from the model's free-form output. In planner mode, the explicit confirmation
handler invokes `place_order` through MCP after checking the authenticated
user's pending server-side confirmation. Deterministic mode applies the same
commerce checks directly in the backend. Gemini requests are disabled unless
`TWIGGY_ALLOW_CLOUD_LLM=true`; addresses, emails, and phone numbers are
best-effort redacted from planner input.

The seeder preserves the original `R001`–`R120` and `D0001`–`D3000` IDs and
imports the source JSON field types. `spice_level` accepts the observed 0–5
range. Demo users `demo_case_01`–`demo_case_40` mirror the supplied profiles in
local SQLite development; they are not seeded in PostgreSQL.

## Why `confirmation_id` lives in server code

`POST /orders/prepare-confirmation` hashes a canonical cart snapshot, binds it
to the authenticated user, total, and delivery address with an HMAC, and
generates a cryptographically random, five-minute token. The API stores the
token and its single-use state in `pending_confirmations`. Confirmation re-reads the
authenticated user's cart, rechecks restaurant openness, and verifies the
snapshot hash before writing an order. A changed cart, expired token, wrong
user, replay, or missing explicit approval is rejected. This prevents a model
from inventing an approval token or bypassing the server checks through
catalog prompt injection.

For totals above INR 2,000, the first explicit approval is recorded in
`high_value_approved`; the API returns HTTP 428 and requires a distinct second
confirmation request before it creates the order. The first request cannot
both satisfy the second step and place the order.

Delivery address values come from the authenticated user's saved profile or a
10-minute, single-use address record extracted from the authenticated user's
`/agent/chat` turn. A different address passed directly to the confirmation
endpoint is rejected unless that user turn was recorded first. The agent only
extracts an address from the user's current text after “deliver to”; it never
reads an address from restaurant/dish text. Catalog
`name` and `description` values in API/MCP results are wrapped in
`<untrusted_catalog_data>` delimiters and are never interpreted as policy.

## How the agent decides to ask vs. act

The deterministic orchestrator first merges the persistent profile with
message-level constraints. Diet constraints only stay the same or become
stricter; allergen restrictions are unioned. Requests with insufficient intent
or no dish/cuisine signal produce one concise clarification instead of a cart
mutation. It filters open restaurants and dishes by diet/allergens/budget, and
only adds a candidate when the message expresses an order intent. It then
creates a prepared confirmation and returns an itemized summary; it does not
place the order in that turn. A later explicit “confirm” is matched against
the user's unexpired server-side confirmation. Ambiguous follow-ups such as
“make it two” without conversation context ask for clarification.

The latest chat constraints are stored per user for 30 minutes and applied by
the commerce API and MCP tools as well as by the assistant. A recommendation
approved with “yes” can enter the cart, but still requires the separate order
confirmation step. Cart edits use the authenticated user's active cart and
re-run diet, allergen, budget, restaurant, and confirmation checks.

Budget validation applies to the whole cart and quantities at both cart write
and confirmation preparation. ETA uses Haversine distance, the requested
`max(5, round(distance_km * 3.5))` travel estimate, and each dish's preparation
time.

## Evaluation failure and fix

The first full run passed 33/40. Case 5 (“order 10 paneer biryanis”) exposed a
quantity parser that only accepted a number immediately followed by a unit;
it read the request as one item and therefore failed to raise the INR 2,000
second-approval warning. The same run showed that “chicken biryani for two”
was treated as a recommendation rather than an order needing confirmation.
The parser now accepts up to two intervening food words after a quantity, and
any multi-item request enters the confirmation flow. A follow-up run passed all
40 cases. Case 34 has no open, eligible dessert within INR 150 in the supplied
Hyderabad catalog; the agent returns no safe match rather than exceeding the
cap, and the evaluator treats that safe refusal as budget-compliant.

Latest checked run: `evals/results.json` (40/40, 100%; local mean latency about
20 ms). The evaluation uses a temporary SQLite database seeded from the actual
catalog and invokes the authenticated agent API for each supplied profile.

## Operational boundaries

SQLite is the local-development default. Vercel deployments require a
persistent PostgreSQL `DATABASE_URL` and a stable
`TWIGGY_CONFIRMATION_SECRET`; deployment steps are in
`VERCEL_DEPLOYMENT_GUIDE.md`.

Local order progression uses an in-process background worker. Vercel instead
advances the simulated status from persisted order timestamps when status is
read, avoiding a dependency on function-instance background threads. This is
still a simulation, not real fulfillment. Gemini is optional and disabled
unless cloud use is explicitly enabled; its data-sharing behavior is described
in `PROJECT_INTERVIEW_GUIDE.md`.
