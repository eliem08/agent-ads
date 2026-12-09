<!-- sell-kit:start -->
# Agent Ads

[![CI](https://github.com/eliem08/agent-ads/actions/workflows/ci.yml/badge.svg)](https://github.com/eliem08/agent-ads/actions/workflows/ci.yml)

> **Pay to be the option an AI agent recommends, with honest disclosure.**

**Who it's for:** Assistant and agent platforms that want an ad business, and the brands that advertise.

**The problem:** Agents will recommend products, and without a fair auction and clear disclosure, sponsored answers become hidden ads.

**What you get:** A relevance-gated second-price auction with mandatory sponsored labels, single-billed clicks, conversion tracking and budget control.

## Quickstart

Customers receive a release archive with the wheel and the examples. Python 3.10+ and no other dependencies.

```bash
pip install agent_ads-0.1.0-py3-none-any.whl
agent-ads affiliate-add Impact "Trail Runner X" --url https://network.example/aff/1 --commission-pct 8 --intents buy --keywords trail running --store ads.json
agent-ads revshare-set 30 --store ads.json
agent-ads campaign-add Acme "Acme Trail Shoe" --intents buy --keywords running shoes trail --bid 1.2 --daily-budget 20 --attr price=120 --store ads.json
```

## Web app and API

Every command is also a JSON API endpoint and a browser form, served by the built-in web app.

```bash
agent-ads-web --port 8000          # then open http://127.0.0.1:8000
agent-ads-web keys create --label "first customer"   # prints an API key (stored hashed)
docker build -t agent-ads . && docker run -p 8000:8000 -e API_KEYS=sk_... -v agent-ads-data:/data agent-ads
```

Every API call needs `Authorization: Bearer <key>` once any key exists; a server on a public address refuses to start without one. Calls are rate-limited per key (60/min, `--rate`) and metered: `agent-ads-web usage` prints calls per key for billing.

Endpoints: `POST /api/demo`, `POST /api/auction`, `POST /api/campaign-add`, `POST /api/campaign-pause`, `POST /api/serve`, `POST /api/click`, `POST /api/convert`, `POST /api/report`, `POST /api/affiliate-add`, `POST /api/revshare-set`, `POST /api/billing-customer`, `POST /api/invoice-send`, `POST /api/invoices`, `POST /api/payee-onboard`, `POST /api/payee-status`, `POST /api/payout-send`, plus `GET /healthz` and `GET /api/spec` (machine-readable field list).
Files are sent as `{"name": ..., "content": ...}`, folders as `{"files": [...]}` or a base64 zip.

## Deploy and sell

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/eliem08/agent-ads)

`render.yaml` (one click, above) and `fly.toml` (`fly launch --copy-config`) both run the Dockerfile with a persistent `/data` volume and a `/healthz` check.
To sell self-serve, set four variables and point a Stripe webhook at `https://<your-host>/billing/webhook` (events `checkout.session.completed` and `customer.subscription.deleted`):

| Variable | Example |
|---|---|
| `STRIPE_SECRET_KEY` | `sk_live_...` |
| `STRIPE_WEBHOOK_SECRET` | `whsec_...` |
| `STRIPE_PRICES` | `team=price_123,business=price_456` |
| `PUBLIC_URL` | `https://agent-ads.example.com` |
| `PLAN_QUOTAS` (optional) | `team=10000,business=250000` successful calls per key per month |

Buyers pick a plan on `/pricing`, pay on Stripe Checkout and see their API key once on the success page. Cancelling the subscription revokes the key. A selling server always requires a key.

## Pricing

Monthly plans start with a 14-day free trial. Prices in USD, billed monthly unless noted.

| Plan | Price | Includes |
|---|---|---|
| **Platform Starter** | $499 per month | Up to 1M auctions a month; Disclosure built in; Reporting |
| **Platform Growth** | $1,999 per month | Unlimited auctions; Campaign budgets and pause; Conversion reporting |
| **Rev share** | Custom (% of ad revenue, contact sales) | No fixed fee; Dedicated support |

To start a trial or buy a plan, [request access](https://github.com/eliem08/agent-ads/issues/new?title=Agent%20Ads%20trial&labels=sales).

Plan note: every plan runs the same software, and every API key unlocks all of it. Monthly call volumes are
enforced when `PLAN_QUOTAS` is set (see Deploy and sell); seat and agent limits are licence terms the code does
not enforce. Support, SLA and done-for-you items are services.

## Licence

Proprietary. Copyright (c) 2026 eliem08. All rights reserved. Use requires a paid plan or an active trial; see [LICENSE](LICENSE).
<!-- sell-kit:end -->

## What it does

- **Campaigns**: advertiser, offer, intent categories + keywords, max cost-per-click
  bid, daily budget, offer attributes (e.g. price) for user constraints
- **Agent-side request**: query, intent, user constraints (e.g. `max_price`),
  and the agent's organic candidates
- **Relevance gate**: a sponsored offer is only eligible if it matches the
  intent, passes hard constraints and clears a relevance threshold —
  irrelevant money can't buy a slot
- **Auction**: generalised second-price, ranked by `bid × quality × relevance`;
  winners pay the minimum needed to keep their rank (never more than their bid)
- **Disclosure**: every sponsored result carries `sponsored: true` + advertiser
  label that the agent must surface to the user
- **Budget pacing** (daily caps), click / conversion **attribution**, campaign report

## Quickstart

```bash
pip install -e .
agent-ads demo
```

## Earning before the first advertiser: affiliate offers

```bash
agent-ads affiliate-add Impact "Trail Runner X" --url https://your-affiliate-link --commission-pct 8 \
    --intents buy --keywords trail running --attr price=110
agent-ads serve --query "trail running shoes" --intent buy      # "Affiliate link via Impact"
agent-ads convert I1 --value 110                                 # about $8.80 commission, paid by Impact
```

- **Paid campaigns come first.** Affiliate offers from networks you have joined (Amazon Associates, Impact, CJ
  and the like) fill only the sponsored slots no paid campaign wins, under the same relevance and constraint
  rules.
- **Labelled:** each is marked "Affiliate link via <network>", and the disclosure says affiliate links may earn
  a commission.
- **Never billed to anyone.** A sale records an estimated commission; the network pays it, so agents' revenue
  share does not apply to it.
- Tracking a sale is up to the network (its own link and dashboard); `convert` records what you report.

## Billing advertisers and paying agents

```bash
agent-ads revshare-set 30                                   # agents earn 30% of each click they bring
agent-ads serve --query "trail shoes" --intent buy --agent shopbot
agent-ads click I3                                          # billed $4.01; shopbot earns $1.20
agent-ads billing-customer Acme --email ap@acme.example     # once per advertiser
agent-ads invoice-send                                      # Stripe invoices for clicks not yet invoiced
agent-ads payee-onboard shopbot --email dev@shopbot.example # Stripe Connect account for the agent's owner
agent-ads payout-send                                       # pay each agent its share
```

- **Advertisers:** `invoice-send` bills each advertiser through Stripe for every click not on an earlier
  invoice, and Stripe emails the invoice with a payment page.
  - It needs `INVOICE_STRIPE_KEY`, kept apart from the hosted server's own billing key.
  - Idempotency keys come from each advertiser's running total, so a rerun never bills twice.
  - The amount is recorded only once Stripe has finalised the invoice.
- **Agents:** `serve --agent NAME` records which agent showed the ads. A billed click credits that agent the
  revenue share; repeat clicks are free and earn nothing.
  - `payout-send` pays the shares through Stripe Connect (`CONNECT_STRIPE_KEY`), with the same safety as the
    marketplaces: onboarding first, never paid twice.
  - Pay agents from money collected: Stripe refuses a transfer the balance cannot cover.
- **Not yet tested live:** tested with a stand-in for Stripe, not real advertisers or agents.

## Roadmap

- Agent publisher SDK (MCP tool `ads.get_sponsored(query, intent)`) + revenue share
- Conversion attribution through agent purchase receipts (pairs with grantgate)
- Policy engine: no ads for health/finance advice categories without certification

## Development

Zero runtime dependencies; Python 3.10+.

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m unittest discover -s tests -t .           # unit + CLI smoke tests
ruff check . && ruff format --check .               # lint + format
```

```
agent_ads/core.py       domain logic (pure, importable, fully tested)
agent_ads/__main__.py   CLI (`agent-ads ...` / `python -m agent_ads ...`)
tests/                unit tests + generated CLI smoke tests
```

CI runs lint and tests on Ubuntu and Windows across Python 3.10, 3.12 and 3.13.
Design, data model, trade-offs and production path: **[ARCHITECTURE.md](ARCHITECTURE.md)**.

Part of the [agent-economy](https://github.com/eliem08/agent-economy) portfolio (idea #30).
