"""Operating commands: run the ad server against a persistent store (also served by the web app).

Spend is a ledger: `report` shows what each advertiser owes, `invoice-send` bills it through Stripe, and
agents that show ads earn a revenue share of each billed click, paid out through Stripe Connect (payout-send). Daily budgets reset by themselves when the
date changes, and impressions older than a week are dropped so the store stays small.
"""

import itertools
import json
import os
from dataclasses import asdict
from datetime import date, timedelta

from . import connect, invoicing
from .core import SLOTS, AdServer, Campaign, _passes, relevance

OPS = (
    "campaign-add",
    "campaign-pause",
    "serve",
    "click",
    "convert",
    "report",
    "revshare-set",
    "affiliate-add",
    *invoicing.COMMANDS,
    *connect.COMMANDS,
)
KEEP_DAYS = 7


class AdsError(ValueError):
    pass


def load(path: str, today: date | None = None) -> AdServer:
    today = today or date.today()
    srv = AdServer()
    srv.paused, srv.billed = set(), {}
    srv.agent_earned, srv.revshare, srv.affiliates = {}, 0.0, {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        srv.day = today.isoformat()
        return srv
    if not isinstance(doc, dict) or "campaigns" not in doc:
        raise AdsError(f"{path}: not an agent-ads store")
    for k, v in doc["campaigns"].items():
        v["intents"], v["keywords"] = set(v["intents"]), set(v["keywords"])
        srv.campaigns[k] = Campaign(**v)
    cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
    srv.impressions = {k: v for k, v in doc.get("impressions", {}).items() if v.get("day", "") >= cutoff}
    srv.paused = set(doc.get("paused", []))
    srv.billed = dict(doc.get("billed", {}))  # lifetime, unlike Campaign.spent which resets daily
    srv.agent_earned = dict(doc.get("agent_earned", {}))  # lifetime revenue share per agent
    srv.revshare = float(doc.get("revshare", 0.0))
    srv.affiliates = dict(doc.get("affiliates", {}))  # offers from affiliate networks: fill empty slots, never billed
    srv._ids = itertools.count(int(doc.get("next_id", 1)))
    srv.day = doc.get("day", today.isoformat())
    if srv.day != today.isoformat():  # a new day: budgets refill
        srv.reset_day()
        srv.day = today.isoformat()
    return srv


def save(srv: AdServer, path: str):
    next_id = next(srv._ids)
    srv._ids = itertools.count(next_id)
    campaigns = {}
    for k, c in srv.campaigns.items():
        campaigns[k] = {**asdict(c), "intents": sorted(c.intents), "keywords": sorted(c.keywords)}
    doc = {
        "campaigns": campaigns,
        "impressions": srv.impressions,
        "paused": sorted(srv.paused),
        "billed": srv.billed,
        "agent_earned": getattr(srv, "agent_earned", {}),
        "revshare": getattr(srv, "revshare", 0.0),
        "affiliates": getattr(srv, "affiliates", {}),
        "next_id": next_id,
        "day": srv.day,
    }
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
    os.replace(tmp, path)


def pairs(items, what: str) -> dict:
    """["price=120", "brand=acme"] -> {"price": 120.0, "brand": "acme"}"""
    out = {}
    for item in items or []:
        k, sep, v = item.partition("=")
        if not sep or not k.strip():
            raise AdsError(f"{what} must look like name=value, got {item!r}")
        try:
            out[k.strip()] = float(v)
        except ValueError:
            out[k.strip()] = v.strip()
    return out


def add_ops(sub):
    store = os.environ.get("AGENT_ADS_STORE", "ads.json")
    p = sub.add_parser("campaign-add", help="an advertiser buys sponsored placement for an offer")
    p.add_argument("advertiser")
    p.add_argument("offer")
    p.add_argument("--intents", nargs="+", required=True, help="e.g. buy compare")
    p.add_argument("--keywords", nargs="+", required=True)
    p.add_argument("--bid", type=float, required=True, help="max cost per click, USD")
    p.add_argument("--daily-budget", type=float, required=True)
    p.add_argument("--quality", type=float, default=0.7, help="0-1, from your review of the offer")
    p.add_argument("--attr", action="append", default=[], help="offer attribute, e.g. price=120 (repeatable)")
    sub.add_parser("campaign-pause", help="stop serving a campaign").add_argument("campaign_id")
    p = sub.add_parser("serve", help="an agent asks for sponsored results for a user query (prints JSON)")
    p.add_argument("--query", required=True)
    p.add_argument("--intent", required=True)
    p.add_argument("--constraint", action="append", default=[], help="user constraint, e.g. max_price=150")
    p.add_argument("--organic", nargs="*", default=[], help="the agent's own unpaid picks, kept apart")
    p.add_argument("--agent", default="", help="the agent showing the ads: it earns the revenue share on clicks")
    sub.add_parser("click", help="the user chose a sponsored result: bill the click").add_argument("impression_id")
    p = sub.add_parser("convert", help="the click led to a purchase")
    p.add_argument("impression_id")
    p.add_argument("--value", type=float, required=True)
    sub.add_parser("report", help="impressions, clicks, spend and return per campaign")
    p = sub.add_parser("affiliate-add", help="an affiliate-network offer that fills slots no paid campaign wins")
    p.add_argument("network", help="e.g. Amazon Associates, Impact, CJ")
    p.add_argument("offer")
    p.add_argument("--url", required=True, help="your affiliate link (https)")
    p.add_argument("--commission-pct", type=float, required=True, help="what the network pays on a sale, in %%")
    p.add_argument("--intents", nargs="+", required=True)
    p.add_argument("--keywords", nargs="+", required=True)
    p.add_argument("--attr", action="append", default=[], help="offer attribute, e.g. price=120 (repeatable)")
    p = sub.add_parser("revshare-set", help="share of each billed click paid to the agent that showed the ad")
    p.add_argument("percent", type=float)
    invoicing.add_commands(sub)
    connect.add_commands(sub)
    for name in OPS:
        sub.choices[name].add_argument("--store", default=store)


def run_ops(a) -> int:
    if a.cmd in invoicing.COMMANDS:
        return invoicing.run_command(a, _owed, "agent-ads", "Sponsored clicks")
    if a.cmd in connect.COMMANDS:
        return connect.run_command(a, _agent_earned, "agent-ads")
    try:
        srv = load(a.store)
        if a.cmd == "revshare-set":
            if not 0 <= a.percent <= 90:
                raise AdsError("the revenue share must be between 0 and 90 percent")
            srv.revshare = a.percent / 100
            save(srv, a.store)
            print(f"agents that show an ad now earn {a.percent:g}% of each billed click")
            return 0
        _run(srv, a)
        save(srv, a.store)
        return 0
    except ValueError as e:  # AdsError and the engine's own validation
        print(f"refused: {e}")
        return 1


def _imp(srv: AdServer, imp_id: str) -> dict:
    if imp_id not in srv.impressions:
        raise AdsError(f"no impression {imp_id!r} (impressions expire after {KEEP_DAYS} days)")
    return srv.impressions[imp_id]


def _run(srv: AdServer, a):
    c = a.cmd
    if c == "campaign-add":
        camp = srv.add(
            a.advertiser, a.offer, a.intents, a.keywords, a.bid, a.daily_budget, a.quality, **pairs(a.attr, "attr")
        )
        print(f"{camp.campaign_id}: {camp.advertiser} bids ${camp.bid:.2f}/click, ${camp.daily_budget:.2f}/day")
    elif c == "campaign-pause":
        if a.campaign_id not in srv.campaigns:
            raise AdsError(f"no campaign {a.campaign_id!r}")
        srv.paused.add(a.campaign_id)
        print(f"{a.campaign_id} paused")
    elif c == "serve":
        live = srv.campaigns
        srv.campaigns = {k: v for k, v in live.items() if k not in srv.paused}
        try:
            result = srv.auction(a.query, a.intent, pairs(a.constraint, "constraint"), a.organic)
        finally:
            srv.campaigns = live
        _fill_with_affiliates(srv, result, a.query, a.intent, pairs(a.constraint, "constraint"))
        agent = a.agent.strip()[:60]
        for w in result["sponsored"]:
            srv.impressions[w["impression_id"]]["day"] = srv.day
            if agent:
                srv.impressions[w["impression_id"]]["agent"] = agent
        print(json.dumps(result, indent=2))
    elif c == "affiliate-add":
        url = a.url.strip()
        if not url.startswith("https://") or len(url) > 2000:
            raise AdsError("--url must be an https affiliate link")
        if not 0 < a.commission_pct <= 90:
            raise AdsError("--commission-pct must be between 0 and 90")
        aid = f"AF{len(srv.affiliates) + 1}"
        srv.affiliates[aid] = {
            "network": a.network.strip()[:60],
            "offer": a.offer.strip()[:200],
            "url": url,
            "commission_pct": a.commission_pct,
            "intents": sorted(set(a.intents)),
            "keywords": sorted(set(a.keywords)),
            "attributes": pairs(a.attr, "--attr"),
            "shown": 0,
            "clicks": 0,
            "conversions": 0,
            "commission": 0.0,
        }
        print(f"{aid}: {a.offer} via {a.network}, {a.commission_pct:g}% commission; shown when no paid ad wins a slot")
    elif c == "click" and _imp(srv, a.impression_id).get("affiliate"):
        imp = _imp(srv, a.impression_id)
        af = srv.affiliates[imp["affiliate"]]
        if not imp.get("clicked"):
            imp["clicked"] = True
            af["clicks"] += 1
        print(f"affiliate click, not billed: send the user to {af['url']}")
    elif c == "convert" and _imp(srv, a.impression_id).get("affiliate"):
        imp = _imp(srv, a.impression_id)
        if not imp.get("clicked") or imp.get("converted"):
            raise AdsError("a conversion needs one click first, and counts once")
        if not 0 <= a.value <= 1_000_000:
            raise AdsError("conversion value must be between 0 and 1000000")
        af = srv.affiliates[imp["affiliate"]]
        imp["converted"] = True
        earned = round(a.value * af["commission_pct"] / 100, 2)
        af["conversions"] += 1
        af["commission"] = round(af["commission"] + earned, 2)
        print(f"affiliate sale of ${a.value:,.2f}: about ${earned:,.2f} commission, paid by {af['network']}")
    elif c == "click":
        imp = _imp(srv, a.impression_id)
        cid = imp["campaign"]
        charge = srv.click(a.impression_id)
        srv.billed[cid] = round(srv.billed.get(cid, 0.0) + charge, 2)
        share = round(charge * srv.revshare, 4) if imp.get("agent") else 0.0
        if share:
            srv.agent_earned[imp["agent"]] = round(srv.agent_earned.get(imp["agent"], 0.0) + share, 4)
        print(f"billed ${charge:.2f}" + (f"; {imp['agent']} earns ${share:.2f}" if share else ""))
    elif c == "convert":
        _imp(srv, a.impression_id)
        srv.convert(a.impression_id, a.value)
        print(f"conversion of ${a.value:,.2f} recorded")
    else:
        print(
            f"{'campaign':<9}{'advertiser':<18}{'impr':>6}{'clicks':>7}{'today':>8}{'billed':>9}{'conv':>6}{'ROAS':>7}"
        )
        for r in srv.report():
            billed = srv.billed.get(r["campaign"], 0.0)
            roas = f"{srv.campaigns[r['campaign']].revenue / billed:.1f}x" if billed else "-"
            state = " (paused)" if r["campaign"] in srv.paused else ""
            print(
                f"{r['campaign']:<9}{r['advertiser']:<18}{r['impressions']:>6}{r['clicks']:>7}"
                f"{r['spend']:>8.2f}{billed:>9.2f}{r['conversions']:>6}{roas:>7}{state}"
            )
        if not srv.campaigns:
            print("no campaigns yet")
        for aid, af in srv.affiliates.items():
            print(
                f"affiliate {aid:<5}{af['network'][:16]:<18}{af['shown']:>6}{af['clicks']:>7}  "
                f"{af['conversions']} sales, about ${af['commission']:,.2f} commission (paid by the network)"
            )
        for agent, amount in sorted(srv.agent_earned.items()):
            print(f"agent {agent:<20} revenue share earned ${amount:,.2f}")


def _owed(store: str) -> dict:
    """Running total each advertiser owes: every click ever billed to their campaigns."""
    srv = load(store)
    owed: dict = {}
    for cid, amount in srv.billed.items():
        c = srv.campaigns.get(cid)
        if c and amount > 0:
            owed[c.advertiser] = round(owed.get(c.advertiser, 0.0) + amount, 2)
    return owed


def _agent_earned(store: str) -> dict:
    """Running total of revenue share each agent has earned (the ledger only ever adds to it)."""
    return {a: round(v, 2) for a, v in load(store).agent_earned.items() if v > 0}


def _fill_with_affiliates(srv: AdServer, result: dict, query: str, intent: str, constraints: dict):
    """Slots no paid campaign won go to the most relevant affiliate offers, clearly labelled, never billed."""
    free = SLOTS - len(result["sponsored"])
    if free <= 0 or not srv.affiliates:
        return
    ranked = []
    for aid, af in srv.affiliates.items():
        probe = Campaign(
            aid,
            af["network"],
            af["offer"],
            set(af["intents"]),
            set(af["keywords"]),
            0.01,
            1.0,
            attributes=af["attributes"],
        )
        rel = relevance(probe, query, intent)
        if rel >= 0.35 and _passes(probe, constraints):
            ranked.append((rel, aid))
    for rel, aid in sorted(ranked, reverse=True)[:free]:
        af = srv.affiliates[aid]
        imp_id = f"I{next(srv._ids)}"
        srv.impressions[imp_id] = {"affiliate": aid, "cpc": 0.0}
        af["shown"] += 1
        result["sponsored"].append(
            {
                "impression_id": imp_id,
                "sponsored": True,
                "label": f"Affiliate link via {af['network']}",
                "offer": af["offer"],
                "url": af["url"],
                "cpc": 0.0,
                "relevance": rel,
            }
        )
        result["organic"] = [o for o in result["organic"] if o != af["offer"]]
    if result["sponsored"]:
        result["disclosure"] = "Results marked sponsored are paid placements; affiliate links may earn us a commission."
