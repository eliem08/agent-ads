"""agent-ads: advertisers billed through Stripe invoices; agents earn a revenue share on the clicks they bring."""

import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from agent_ads.__main__ import main
from agent_ads.ops import _agent_earned, _owed


class FakeStripe:
    def __init__(self):
        self.calls = []

    def __call__(self, method, path, key, form=None, idempotency_key=None):
        self.calls.append((path, dict(form or {})))
        if path == "/customers":
            return {"id": "cus_acme"}
        if path == "/invoices":
            return {"id": "in_1"}
        if path.endswith("/finalize"):
            return {"amount_due": int(self.calls[-2][1]["amount"]), "status": "open"}
        return {}


class BillingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmp.name, "ads.json")
        for argv in (
            ["revshare-set", "40"],
            [
                "campaign-add",
                "Acme",
                "Acme Shoe",
                "--intents",
                "buy",
                "--keywords",
                "trail",
                "--bid",
                "5",
                "--daily-budget",
                "100",
            ],
            [
                "campaign-add",
                "Beta",
                "Beta Shoe",
                "--intents",
                "buy",
                "--keywords",
                "trail",
                "--bid",
                "4",
                "--daily-budget",
                "100",
            ],
            ["serve", "--query", "trail shoes", "--intent", "buy", "--agent", "shopbot"],
            ["serve", "--query", "trail shoes", "--intent", "buy"],
        ):
            self.cli(*argv)

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main([*argv, "--store", self.store])
        return code, out.getvalue()

    def test_share_only_for_clicks_an_agent_brought(self):
        _, out = self.cli("click", "I3")  # Acme at $4.01, shown by shopbot
        self.assertIn("billed $4.01; shopbot earns $1.60", out)
        _, out = self.cli("click", "I6")  # Beta, served without --agent: no share
        self.assertEqual(out.strip(), "billed $0.10")
        self.cli("click", "I3")  # a repeat click is free, so it earns nothing either
        self.assertEqual(_owed(self.store), {"Acme": 4.01, "Beta": 0.1})
        self.assertEqual(_agent_earned(self.store), {"shopbot": 1.6})
        self.assertIn("revenue share earned $1.60", self.cli("report")[1])
        self.assertIn("between 0 and 90", self.cli("revshare-set", "95")[1])

    def test_invoice_advertisers(self):
        self.cli("click", "I3")
        self.cli("click", "I6")
        fake = FakeStripe()
        with (
            mock.patch.dict(os.environ, {"INVOICE_STRIPE_KEY": "sk_test_x"}),
            mock.patch("agent_ads.invoicing._call", fake),
        ):
            self.assertEqual(self.cli("billing-customer", "Acme", "--email", "ap@acme.example")[0], 0)
            _, out = self.cli("invoice-send", "--min", "0.01")
            self.assertIn("invoiced Acme", out)
            self.assertIn("skip Beta", out)
            self.assertIn("Acme", self.cli("invoices")[1])
        item = next(form for path, form in fake.calls if path == "/invoiceitems")
        self.assertEqual(int(item["amount"]), round(_owed(self.store)["Acme"] * 100))


if __name__ == "__main__":
    unittest.main()
