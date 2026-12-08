"""Shared Stripe invoicing runtime (copied by _tools/invoicing_kit.py; no network: Stripe is faked)."""

import os
import tempfile
import unittest
from unittest import mock

from agent_ads.invoicing import InvoiceError, Ledger, add_customer, invoice_run

ENV = {"INVOICE_STRIPE_KEY": "sk_test_x"}


class FakeStripe:
    def __init__(self, fail_on=None, amount_due=None):
        self.calls, self.fail_on, self.amount_due = [], fail_on, amount_due

    def __call__(self, method, path, key, form=None, idempotency_key=None):
        self.calls.append((method, path, dict(form or {}), idempotency_key))
        if self.fail_on and self.fail_on in path:
            raise InvoiceError("Stripe refused (500): boom")
        if path == "/customers":
            return {"id": "cus_test1"}
        if path == "/invoices":
            return {"id": "in_test1"}
        if path.endswith("/finalize"):
            item = next(c for c in self.calls if c[1] == "/invoiceitems")
            due = self.amount_due if self.amount_due is not None else int(item[2]["amount"])
            return {"id": "in_test1", "amount_due": due, "status": "open", "hosted_invoice_url": "https://inv"}
        return {"id": "x"}


class InvoicingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(os.path.join(self.tmp.name, "store.json"))
        self.net = mock.patch("urllib.request.urlopen", side_effect=AssertionError("no network"))
        self.net.start()

    def tearDown(self):
        self.net.stop()
        self.tmp.cleanup()

    def test_invoice_the_difference_once(self):
        fake = FakeStripe()
        add_customer(self.ledger, "acme", "ap@acme.example", "demo", env=ENV, call=fake)
        lines = invoice_run(self.ledger, {"acme": 125.5, "beta": 40}, "demo", "Usage", env=ENV, call=fake)
        self.assertEqual(lines[0], "invoiced acme 125.50 USD (in_test1), due in 14 days")
        self.assertIn("skip beta: 40.00 USD owed, no Stripe customer", lines[1])
        paths = [c[1] for c in fake.calls]
        self.assertEqual(
            paths,
            ["/customers", "/invoices", "/invoiceitems", "/invoices/in_test1/finalize", "/invoices/in_test1/send"],
        )
        create = fake.calls[1][2]
        self.assertEqual((create["collection_method"], create["auto_advance"]), ("send_invoice", "false"))
        self.assertEqual(fake.calls[2][2]["amount"], "12550")
        self.assertTrue(all(c[3].startswith("demo-") for c in fake.calls))
        again = invoice_run(self.ledger, {"acme": 125.5}, "demo", "Usage", env=ENV, call=fake)
        self.assertEqual(again, ["nothing owed above the minimum"])
        more = FakeStripe()
        invoice_run(self.ledger, {"acme": 200}, "demo", "Usage", env=ENV, call=more)
        self.assertEqual(more.calls[1][2]["amount"], "7450")  # only what the first invoice did not cover

    def test_failures_record_nothing_and_retry_is_the_same_request(self):
        add_customer(self.ledger, "acme", "ap@acme.example", "demo", env=ENV, call=FakeStripe())
        broken = FakeStripe(fail_on="/send")
        self.assertIn("FAILED acme", invoice_run(self.ledger, {"acme": 50}, "demo", "Usage", env=ENV, call=broken)[0])
        self.assertEqual(self.ledger.invoices, [])
        retry = FakeStripe()
        invoice_run(self.ledger, {"acme": 50}, "demo", "Usage", env=ENV, call=retry)
        self.assertEqual([c[3] for c in broken.calls[:3]], [c[3] for c in retry.calls[:3]])  # same idempotency keys
        self.assertEqual(len(self.ledger.invoices), 1)
        odd = FakeStripe(amount_due=1)
        line = invoice_run(self.ledger, {"acme": 80}, "demo", "Usage", env=ENV, call=odd)[0]
        self.assertIn("expected 3000", line)

    def test_refusals(self):
        fake = FakeStripe()
        with self.assertRaisesRegex(InvoiceError, "not an email"):
            add_customer(self.ledger, "acme", "nope", "demo", env=ENV, call=fake)
        with self.assertRaisesRegex(InvoiceError, "INVOICE_STRIPE_KEY"):
            add_customer(self.ledger, "acme", "a@b.example", "demo", env={}, call=fake)
        self.ledger.customers["acme"] = {"id": "cus_1", "email": "a@b.example"}
        self.assertEqual(
            invoice_run(self.ledger, {"acme": 9}, "demo", "Usage", dry_run=True, env={}, call=fake),
            ["would invoice acme 9.00 USD"],
        )
        with self.assertRaisesRegex(InvoiceError, "days-due"):
            invoice_run(self.ledger, {"acme": 9}, "demo", "Usage", days_due=0, env=ENV, call=fake)
        self.assertEqual(fake.calls, [])


if __name__ == "__main__":
    unittest.main()
