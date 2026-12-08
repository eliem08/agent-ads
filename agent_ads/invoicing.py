"""Bill businesses through Stripe invoices for what the product's ledger says they owe (shared runtime).

  billing-customer NAME --email E   create (or reuse) the business's Stripe customer
  invoice-send [--dry-run]          invoice every customer for what they owe beyond what was already invoiced
  invoices                          every invoice sent, with its Stripe status

The ledger gives each business's total owed since the start; an invoice covers the difference between that total
and what earlier invoices covered. Stripe emails the invoice with a payment page.

Safety:
- INVOICE_STRIPE_KEY is the secret key of the account that should receive the money; it is kept apart from
  STRIPE_SECRET_KEY (the hosted server's own subscription billing).
- Every Stripe call carries an idempotency key built from the customer and their running total, so a retry after
  a timeout, or a second run, finds the invoice already made instead of billing twice.
- The amount is recorded as invoiced only once Stripe has finalised the invoice.
- Records live beside the ledger in <store>.invoices.json.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.stripe.com/v1"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class InvoiceError(ValueError):
    pass


def _call(method: str, path: str, key: str, form: dict | None = None, idempotency_key: str | None = None) -> dict:
    auth = base64.b64encode(f"{key}:".encode()).decode()
    headers = {"Authorization": f"Basic {auth}"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    req = urllib.request.Request(f"{API}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        with e:
            try:
                msg = json.loads(e.read()).get("error", {}).get("message", "")
            except ValueError:
                msg = ""
        raise InvoiceError(f"Stripe refused ({e.code}): {msg or 'no detail'}") from None
    except (urllib.error.URLError, OSError) as e:
        raise InvoiceError(f"could not reach Stripe: {e}; it is safe to run the same command again") from None


def _key(env=None) -> str:
    key = (env if env is not None else os.environ).get("INVOICE_STRIPE_KEY", "")
    if not key.startswith(("sk_", "rk_")):
        raise InvoiceError("set INVOICE_STRIPE_KEY to the secret key of the Stripe account that should be paid")
    return key


class Ledger:
    def __init__(self, store: str):
        self.path = f"{os.path.splitext(store)[0]}.invoices.json"
        try:
            with open(self.path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except FileNotFoundError:
            doc = {}
        self.customers: dict = dict(doc.get("customers", {}))
        self.invoices: list = list(doc.get("invoices", []))

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"customers": self.customers, "invoices": self.invoices}, fh, indent=2)
        os.replace(tmp, self.path)

    def covered(self, name: str, currency: str) -> int:
        return sum(i["cents"] for i in self.invoices if i["customer"] == name and i["currency"] == currency)


def add_customer(ledger: Ledger, name: str, email: str, product: str, env=None, call=None) -> str:
    if not name.strip():
        raise InvoiceError("customer name is empty")
    if not EMAIL_RE.match(email or ""):
        raise InvoiceError(f"{email!r} is not an email address")
    if name in ledger.customers:
        return ledger.customers[name]["id"]
    res = (call or _call)(
        "POST",
        "/customers",
        _key(env),
        {"name": name[:200], "email": email, "metadata[product]": product, "metadata[name]": name[:200]},
        f"{product}-customer-{name}",
    )
    if not str(res.get("id", "")).startswith("cus_"):
        raise InvoiceError(f"unexpected answer from Stripe: {str(res)[:200]}")
    ledger.customers[name] = {"id": res["id"], "email": email}
    return res["id"]


def invoice_run(
    ledger: Ledger,
    owed: dict,
    product: str,
    what: str,
    currency="usd",
    min_amount=1.0,
    days_due=14,
    dry_run=False,
    env=None,
    call=None,
) -> list[str]:
    """owed: {customer: running total owed in currency units}. Returns one line per customer."""
    if not re.fullmatch(r"[a-z]{3}", currency):
        raise InvoiceError("currency must be a three-letter code like usd")
    if not 1 <= days_due <= 90:
        raise InvoiceError("--days-due must be between 1 and 90")
    lines = []
    for name, total_amount in sorted(owed.items()):
        total = round(float(total_amount) * 100)
        due = total - ledger.covered(name, currency)
        if due < round(min_amount * 100):
            continue
        money = f"{due / 100:,.2f} {currency.upper()}"
        cust = ledger.customers.get(name)
        if not cust:
            lines.append(f"skip {name}: {money} owed, no Stripe customer (billing-customer {name} --email ...)")
            continue
        if dry_run:
            lines.append(f"would invoice {name} {money}")
            continue
        key, base = _key(env), f"{product}-invoice-{name}-{currency}-{total}"
        c = call or _call
        try:
            inv = c(
                "POST",
                "/invoices",
                key,
                {
                    "customer": cust["id"],
                    "collection_method": "send_invoice",
                    "days_until_due": str(days_due),
                    "auto_advance": "false",
                    "currency": currency,
                    "description": f"{what} ({product})",
                    "metadata[product]": product,
                    "metadata[running_total_cents]": str(total),
                },
                f"{base}-create",
            )
            c(
                "POST",
                "/invoiceitems",
                key,
                {
                    "customer": cust["id"],
                    "invoice": inv["id"],
                    "amount": str(due),
                    "currency": currency,
                    "description": f"{what}: {money}",
                },
                f"{base}-item",
            )
            fin = c("POST", f"/invoices/{inv['id']}/finalize", key, {}, f"{base}-finalize")
            if int(fin.get("amount_due", due)) != due:
                raise InvoiceError(f"Stripe's invoice is for {fin.get('amount_due')} cents, expected {due}; check it")
            c("POST", f"/invoices/{inv['id']}/send", key, {}, f"{base}-send")
        except (InvoiceError, KeyError) as e:
            lines.append(f"FAILED {name}: {money} not invoiced ({e}); safe to run again")
            continue
        ledger.invoices.append(
            {
                "customer": name,
                "invoice": inv["id"],
                "cents": due,
                "currency": currency,
                "url": fin.get("hosted_invoice_url", ""),
                "status": fin.get("status", "open"),
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        ledger.save()
        lines.append(f"invoiced {name} {money} ({inv['id']}), due in {days_due} days")
    return lines or ["nothing owed above the minimum"]


def add_commands(sub):
    p = sub.add_parser("billing-customer", help="create the business's Stripe customer, for invoices")
    p.add_argument("name")
    p.add_argument("--email", required=True, help="where Stripe sends the invoices")
    p = sub.add_parser("invoice-send", help="invoice every business for what it owes beyond earlier invoices")
    p.add_argument("--currency", default="usd")
    p.add_argument("--min", type=float, default=1.0, help="skip amounts below this")
    p.add_argument("--days-due", type=int, default=14)
    p.add_argument("--dry-run", action="store_true", help="show the invoices without creating them")
    p = sub.add_parser("invoices", help="every invoice sent and its status")
    p.add_argument("--refresh", action="store_true", help="ask Stripe for each open invoice's status")


COMMANDS = ("billing-customer", "invoice-send", "invoices")


def run_command(a, owed_fn, product: str, what: str) -> int:
    """owed_fn(store) -> {customer: running total owed}. Prints results; returns an exit code."""
    try:
        ledger = Ledger(a.store)
        if a.cmd == "billing-customer":
            cid = add_customer(ledger, a.name, a.email, product)
            ledger.save()
            print(f"{a.name}: Stripe customer {cid}; invoices go to {a.email}")
        elif a.cmd == "invoice-send":
            if not 0 <= a.min <= 1_000_000:
                raise InvoiceError("--min must be between 0 and 1000000")
            lines = invoice_run(
                ledger, owed_fn(a.store), product, what, a.currency.lower(), a.min, a.days_due, a.dry_run
            )
            for line in lines:
                print(line)
            return 1 if any(line.startswith("FAILED") for line in lines) else 0
        else:
            if a.refresh:
                key = _key()
                for inv in ledger.invoices:
                    if inv["status"] not in ("paid", "void", "uncollectible"):
                        inv["status"] = _call("GET", f"/invoices/{inv['invoice']}", key).get("status", inv["status"])
                ledger.save()
            for inv in ledger.invoices:
                print(
                    f"{inv['at'][:10]}  {inv['customer']:<20}{inv['cents'] / 100:>10,.2f} {inv['currency'].upper()}"
                    f"  {inv['status']:<8}{inv['invoice']}"
                )
            if not ledger.invoices:
                print("no invoices yet")
        return 0
    except InvoiceError as e:
        print(f"refused: {e}")
        return 1
