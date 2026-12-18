# TravelSearch

An **event-driven, 4-stage Claude agent pipeline** that watches specific routes
for award/fare deals and pushes an actionable Discord digest — booking link,
step-by-step point-transfer instructions, and a one-page neighborhood itinerary.

Each stage is a real Claude **tool-calling agent** (built on the Anthropic SDK
Tool Runner), not a chatbot. The agents reason and choose which tools to call;
the **tools do the deterministic work** (DB math, API calls, numeric guardrails)
so money/points decisions never rest on free-form LLM arithmetic. Stages pass
typed Pydantic models to each other, and every handoff is logged to SQLite.

```
Watcher ──FlightDeal──▶ Strategist ──AwardStrategy──▶ Concierge ──Itinerary──▶ Alerter ──▶ Discord
Seats.aero +            transfer-partner             web_search + geocode     webhook
SQLite baselines        ruleset + point math         + live FX; clustering
```

| Stage | Role | Data source |
|------|------|-------------|
| 1 — Watcher | Award monitor; fires only on a real mileage drop or new saver seat | Seats.aero + SQLite baselines |
| 1b — Cash Watcher | Cash-fare monitor; fires at/below a target price or on a real drop | Travelpayouts + SQLite baselines |
| 2 — Strategist | Cheapest points path incl. active transfer bonuses & sweet spots | `data/transfer_partners.yaml` |
| 3 — Concierge | Neighborhood-clustered itinerary + daily budgets in local & USD | web search + Nominatim + open.er-api (keyless) |
| 4 — Alerter | Deduped, actionable digest (award or cash) | Discord webhook |

### Only use the points you actually hold

Set `owned_currencies` in `config.yaml` to the transferable-point currencies you
have. The Watcher then only searches award programs you can reach, and the
Strategist only recommends transfers you can make. With a single Chase Sapphire
Preferred:

```yaml
owned_currencies: [chase_ur]
```

→ award search is limited to ANA, United, Virgin Atlantic and Aeroplan (Chase UR
partners), and every booking step is a Chase transfer.

### Cash fares

Enable cash monitoring per route under `cash:` (see `config.example.yaml`). It
checks paid fares via Travelpayouts and pings Discord when a fare is at/below
your `max_price_usd` or drops below its historical baseline — with a Google
Flights booking link and the same itinerary. Needs a free Travelpayouts token
(below).

## Use it from your phone (the connector)

TravelSearch can run as an **MCP connector** so you just chat with Claude on your
phone or desktop — no terminal. Your Claude app is the "brain" that calls these
free tools, so **no paid API key is needed**.

1. **Deploy** the server to a free host (see `Dockerfile` / `render.yaml`). You
   get a public URL like `https://travelsearch-xxx.onrender.com`.
2. Set a `CONNECTOR_TOKEN` (any long random string) on the host.
3. In Claude **web or desktop**: Settings → Connectors → Add custom connector →
   paste `https://<your-url>/mcp`, and add an `Authorization: Bearer <CONNECTOR_TOKEN>`
   header. It **syncs to the mobile app** automatically (you can't add connectors
   on mobile, only use them).
4. On your phone, just chat: *"find me a cheap flight to Tokyo in March."* Claude
   calls the connector, which runs the search, narrates what each agent did, and
   DMs you the result on Discord.

First time, Claude will walk you through onboarding questions and save your
profile, so later searches are tailored. Rename your agents anytime ("call Scout
'Radar'"). Run the server locally with `travelsearch serve`.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

cp config.example.yaml config.yaml   # edit routes, balances, thresholds
cp .env.example .env                  # add your keys
```

### Credentials

- **Claude API** — prefer the browser sign-in: run `ant auth login` in your own
  terminal (a Claude Console account, separate from claude.ai; no key to create).
  The zero-arg client picks it up automatically. Or set `ANTHROPIC_API_KEY` in
  `.env`.
- **`SEATS_AERO_API_KEY`** — Seats.aero Partner API key (award monitoring).
- **`TRAVELPAYOUTS_TOKEN`** — free Travelpayouts/Aviasales Data API token
  (cash-fare monitoring); sign up at https://www.travelpayouts.com, connect the
  Aviasales program, and copy the token from your profile. Only needed if you
  enable `cash:` on a route.
- **`DISCORD_WEBHOOK_URL`** — a Discord incoming webhook (Stage 4). Create it in
  your server: **Edit Channel → Integrations → Webhooks → New Webhook → Copy
  URL**. It posts to that channel; no username needed.

FX rates and geocoding are keyless.

## Usage

```bash
travelsearch init-db                 # create the SQLite schema
travelsearch ask "business class to Tokyo in March under 80k Chase points, 6 days"
travelsearch once                    # one full sweep across all configured routes
travelsearch once --route NYC-TYO    # one route, prints the digest
travelsearch watch                   # run now, then on a cron schedule
travelsearch watch --cron "0 */4 * * *"
travelsearch test-alert              # send a sample Discord alert
```

### Just ask

`travelsearch ask "<plain English>"` lets you search on the spot without editing
config. A Claude intake agent parses your request into a structured query
(origin/destination airports, cabin, dates, points or price ceiling, trip
length), then runs the pipeline on it immediately and prints the result.

```bash
travelsearch ask "cheap economy to Lisbon this fall under $500"
travelsearch ask "first class to Tokyo in April, max 120k points, stay in Ginza"
```

It still respects `owned_currencies`, so award results only use programs you can
reach. The parse step needs the Claude API (`ANTHROPIC_API_KEY` or
`ant auth login`); the deal data comes from the same providers as everything
else. Things it finds here are one-off — to monitor a route continuously, add it
to `config.yaml` and use `watch`.

### Offline mode (no keys, no API calls)

Set `TRAVELSEARCH_MOCK=1` (or pass `--no-llm`) to run the **deterministic path**
with mocked flight data — the whole pipeline runs end-to-end offline and the
Discord step prints to the console instead of posting. Great for development and
CI.

```bash
TRAVELSEARCH_MOCK=1 travelsearch once --route NYC-TYO
```

The deterministic path and the Claude-agent path share the same underlying tool
logic, so offline runs exercise the real guardrail, point math, FX, and
dedupe — only the orchestration (LLM vs. fixed sequence) differs.

## Scheduling in production

`travelsearch watch` uses an in-process APScheduler cron (default: every 6
hours). To run it from the OS instead, schedule `travelsearch once`:

- **macOS launchd / cron:** `0 */6 * * * /path/to/.venv/bin/travelsearch once`

## How the Watcher guardrail works

For each option the Watcher compares against the SQLite baseline (the cheapest
miles ever seen for that route/program/cabin) *before* recording the new
observation. It emits a `FlightDeal` only when:

- miles drop at least `thresholds.drop_pct` below baseline (**price_drop**), or
- a saver seat is available for a program/cabin not seen before (**new_saver_seat**),

and the cash surcharge is within `thresholds.max_surcharge_usd`.

## Configuration

- `config.yaml` — routes, date windows, cabins, point balances, thresholds,
  neighborhoods, trip length.
- `data/transfer_partners.yaml` — transferable-currency → airline ruleset with
  ratios, alliances, low-surcharge flags, and dated transfer bonuses.
- `data/seed_pois.yaml` — offline fallback POIs for the deterministic Concierge.

## Tests

```bash
pytest           # guardrail, point math, FX, dedupe, offline end-to-end
```

## Project layout

```
src/travelsearch/
  config.py      models.py    db.py       llm.py       context.py
  providers/     seats_aero.py  fx.py  places.py  discord.py
  agents/        watcher.py  strategist.py  concierge.py  alerter.py
  pipeline.py    scheduler.py   run.py
```
