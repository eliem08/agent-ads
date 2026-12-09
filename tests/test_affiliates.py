"""Affiliate offers fill slots no paid campaign wins: labelled, never billed, commission estimated on a sale."""

import contextlib
import io
import json
import os
import tempfile
import unittest

from agent_ads.__main__ import main
from agent_ads.ops import _owed


class AffiliateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmp.name, "ads.json")
        self.cli(
            "affiliate-add",
            "Impact",
            "Trail Runner X",
            "--url",
            "https://network.example/aff/1",
            "--commission-pct",
            "8",
            "--intents",
            "buy",
            "--keywords",
            "trail",
            "running",
            "--attr",
            "price=110",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main([*argv, "--store", self.store])
        return code, out.getvalue()

    def serve(self, *extra):
        return json.loads(self.cli("serve", "--query", "trail running shoes", "--intent", "buy", *extra)[1])

    def test_fills_empty_slot_labelled_and_not_billed(self):
        res = self.serve()
        (ad,) = res["sponsored"]
        self.assertEqual(ad["label"], "Affiliate link via Impact")
        self.assertIn("commission", res["disclosure"])
        self.assertIn("not billed", self.cli("click", ad["impression_id"])[1])
        self.assertIn("about $8.80 commission", self.cli("convert", ad["impression_id"], "--value", "110")[1])
        self.assertIn("counts once", self.cli("convert", ad["impression_id"], "--value", "110")[1])
        self.assertEqual(_owed(self.store), {})  # nobody is invoiced for affiliate clicks

    def test_paid_campaigns_come_first_and_constraints_hold(self):
        self.cli(
            "campaign-add",
            "Acme",
            "Acme Shoe",
            "--intents",
            "buy",
            "--keywords",
            "trail",
            "running",
            "--bid",
            "2",
            "--daily-budget",
            "50",
        )
        res = self.serve()
        self.assertEqual([ad["label"] for ad in res["sponsored"]], ["Sponsored by Acme", "Affiliate link via Impact"])
        self.assertEqual(self.serve("--constraint", "max_price=100")["sponsored"][0]["label"], "Sponsored by Acme")
        self.assertEqual(len(self.serve("--constraint", "max_price=100")["sponsored"]), 1)  # 110 > 100: left out
        self.assertIn(
            "https affiliate link",
            self.cli(
                "affiliate-add",
                "X",
                "Y",
                "--url",
                "http://x",
                "--commission-pct",
                "5",
                "--intents",
                "buy",
                "--keywords",
                "a",
            )[1],
        )


if __name__ == "__main__":
    unittest.main()
