"""Unit and CLI integration tests for buying watchlist, junk learner, eBay ranker, alerts, and digest."""

from __future__ import annotations

from email.message import EmailMessage
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from local_sales.buying import (
    BuyHistoryStore,
    EbayBrowseClient,
    JunkLearner,
    WatchItem,
    build_platform_search_urls,
    default_watchlist_examples,
    generate_deal_digest,
    ingest_ccc_rss_xml,
    ingest_email_files,
    ingest_zaps_and_captures,
    load_watchlist,
    rank_ebay_listings,
    save_watchlist,
)


REPO_ROOT = Path(__file__).resolve().parent.parent


class BuyingSuiteTests(unittest.TestCase):
    def test_watchlist_yaml_and_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            examples = default_watchlist_examples()
            yaml_path = tmp_dir / "watchlist.yaml"
            json_path = tmp_dir / "watchlist.json"
            save_watchlist(examples, yaml_path)
            save_watchlist(examples, json_path)

            loaded_yaml = load_watchlist(yaml_path)
            loaded_json = load_watchlist(json_path)

            self.assertEqual(len(loaded_yaml), 2)
            self.assertEqual(len(loaded_json), 2)
            self.assertEqual(loaded_yaml[0].amazon_asin, "B09XS7JWHH")
            self.assertEqual(loaded_yaml[0].target_price, 190.0)
            self.assertEqual(loaded_yaml[1].kind, "category")
            self.assertIn("aeron", loaded_yaml[1].must_include)

            # Also verify committed watchlist.example.yaml parses cleanly
            example_loaded = load_watchlist(REPO_ROOT / "watchlist.example.yaml")
            self.assertEqual(len(example_loaded), 2)

    def test_junk_learner_trains_on_zaps_and_restores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = BuyHistoryStore(Path(tmp) / "history.sqlite3")
            for idx in range(6):
                store.add_zap_feedback(
                    platform="facebook",
                    listing_id=f"fb_junk_{idx}",
                    title="Sony WH-1000XM5 Headphones",
                    description="Price is not $1, make me an offer or PM for price!",
                    price=1.0,
                    seller=f"bait_seller_{idx}",
                    benchmark_price=328.0,
                    label="junk",
                    reason_tag="Make Offer / Bait",
                )
            for idx in range(5):
                store.add_zap_feedback(
                    platform="facebook",
                    listing_id=f"fb_keep_{idx}",
                    title=f"Sony WH-1000XM5 Black Complete in Case #{idx}",
                    description="Gently used headphones, works great, local Arlington pickup.",
                    price=185.0,
                    seller=f"real_seller_{idx}",
                    benchmark_price=328.0,
                    label="keep",
                    reason_tag="not_junk",
                )

            learner = JunkLearner().fit(store.list_zap_feedback())
            bait_pred = learner.predict(
                {
                    "platform": "facebook",
                    "title": "Sony WH-1000XM5",
                    "description": "Make me an offer! Message for price.",
                    "price": 1.0,
                },
                benchmark_price=328.0,
            )
            good_pred = learner.predict(
                {
                    "platform": "facebook",
                    "title": "Sony WH-1000XM5 Black Complete",
                    "description": "Works great, includes USB-C cable and case, Arlington pickup.",
                    "price": 175.0,
                },
                benchmark_price=328.0,
            )

            self.assertEqual(bait_pred.tier, "auto_hide")
            self.assertGreaterEqual(bait_pred.probability, 0.85)
            self.assertTrue(bait_pred.reasons)
            self.assertEqual(good_pred.tier, "clean")
            self.assertLess(good_pred.probability, 0.55)

            exported = learner.export_js_model()
            self.assertEqual(exported["junk_count"], 6)
            self.assertEqual(exported["keep_count"], 5)
            self.assertIn("feature_weights", exported)

    def test_ebay_anti_junk_ranker_re_sorts_by_landed_cost(self) -> None:
        watch = default_watchlist_examples()[0]
        raw_summaries = [
            {
                "itemId": "v1|1001|0",
                "title": "OEM Charging Cable Only for Sony WH-1000XM5",
                "price": {"value": "9.99", "currency": "USD"},
                "shippingOptions": [{"shippingCostType": "FREE"}],
                "condition": "New",
                "seller": {"username": "parts_guy"},
                "itemWebUrl": "https://www.ebay.com/itm/1001",
            },
            {
                "itemId": "v1|1002|0",
                "title": "Sony WH-1000XM5 Empty Box Only Original Packaging",
                "price": {"value": "19.00", "currency": "USD"},
                "shippingOptions": [{"shippingCost": {"value": "5.00"}}],
                "condition": "Used",
                "itemWebUrl": "https://www.ebay.com/itm/1002",
            },
            {
                "itemId": "v1|1003|0",
                "title": "Sony WH-1000XM5 Wireless Headphones - Broken Hinge For Parts",
                "price": {"value": "85.00", "currency": "USD"},
                "shippingOptions": [{"shippingCostType": "FREE"}],
                "condition": "For parts or not working",
                "itemWebUrl": "https://www.ebay.com/itm/1003",
            },
            {
                "itemId": "v1|1004|0",
                "title": "Sony WH-1000XM5 Wireless Noise Canceling Headphones - Pick Color",
                "itemGroupType": "SELLER_DEFINED_VARIATIONS",
                "price": {"value": "18.00", "currency": "USD"},
                "itemWebUrl": "https://www.ebay.com/itm/1004",
            },
            {
                "itemId": "v1|1005|0",
                "title": "Sony WH-1000XM5 Wireless Headphones Midnight Blue Excellent",
                "price": {"value": "210.00", "currency": "USD"},
                "shippingOptions": [{"shippingCostType": "FREE"}],
                "condition": "Used",
                "seller": {"username": "trusted_audio"},
                "itemWebUrl": "https://www.ebay.com/itm/1005",
            },
            {
                "itemId": "v1|1006|0",
                "title": "Sony WH-1000XM5 Noise Canceling Headphones Black w/ Case",
                "price": {"value": "169.00", "currency": "USD"},
                "shippingOptions": [{"shippingCost": {"value": "12.00"}}],
                "condition": "Open box",
                "seller": {"username": "clean_seller"},
                "itemWebUrl": "https://www.ebay.com/itm/1006",
            },
        ]

        params = EbayBrowseClient.build_search_params(watch)
        self.assertEqual(params["sort"], "bestMatch")
        self.assertIn("price:[75.00..235.00]", params["filter"])

        ranked = rank_ebay_listings(raw_summaries, watch)
        self.assertEqual(ranked["kept_count"], 2)
        self.assertEqual(ranked["rejected_count"], 4)
        # $169 + $12 = $181.00 should rank ahead of $210.00
        self.assertEqual(ranked["listings"][0].listing_id, "v1|1006|0")
        self.assertEqual(ranked["listings"][0].landed_cost, 181.0)
        self.assertEqual(ranked["listings"][1].listing_id, "v1|1005|0")

    def test_alerts_ingest_and_digest_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            watch_items = default_watchlist_examples()
            store = BuyHistoryStore(tmp_dir / "history.sqlite3")
            store.sync_watch_items(watch_items)
            learner = JunkLearner()

            # 1. CamelCamelCamel RSS XML
            ccc_xml = """<?xml version="1.0" encoding="UTF-8"?>
            <rss version="2.0"><channel><title>CCC Watch</title>
              <item>
                <title>Sony WH-1000XM5 Headphones - $249.99</title>
                <link>https://camelcamelcamel.com/product/B09XS7JWHH</link>
                <description>Amazon price dropped to $249.99 (3rd party new $245.00).</description>
              </item>
            </channel></rss>"""
            ccc_recs = ingest_ccc_rss_xml(
                ccc_xml, store=store, watch_items=watch_items, learner=learner
            )
            self.assertEqual(len(ccc_recs), 1)
            self.assertEqual(ccc_recs[0]["watch_id"], "sony-wh-1000xm5")
            self.assertEqual(ccc_recs[0]["price"], 249.99)

            # 2. Craigslist + Freecycle .eml alerts
            cl_msg = EmailMessage()
            cl_msg["From"] = "craigslist alerts <alerts@craigslist.org>"
            cl_msg["Subject"] = "New results for: Herman Miller Aeron"
            cl_msg.set_content(
                "Herman Miller Aeron Size B Office Chair - $295 (Arlington)\n"
                "https://washingtondc.craigslist.org/nva/fuo/d/arlington-aeron/7788991122.html\n"
            )
            (tmp_dir / "cl.eml").write_bytes(cl_msg.as_bytes())

            fc_msg = EmailMessage()
            fc_msg["From"] = "Freecycle ArlingtonVA <noreply@freecycle.org>"
            fc_msg["Subject"] = "[OFFER] Herman Miller Aeron Chair (needs cylinder)"
            fc_msg.set_content(
                "Free Aeron chair in Arlington. https://www.freecycle.org/posts/99887766"
            )
            (tmp_dir / "fc.eml").write_bytes(fc_msg.as_bytes())

            email_recs = ingest_email_files(
                [tmp_dir], store=store, watch_items=watch_items, learner=learner
            )
            self.assertEqual(len(email_recs), 2)

            # 3. Userscript zap + capture JSON
            zaps_json = tmp_dir / "zaps.json"
            zaps_json.write_text(
                json.dumps(
                    {
                        "zaps": [
                            {
                                "platform": "facebook",
                                "listing_id": "fb_bait_1",
                                "title": "Sony WH-1000XM5",
                                "description": "$1 make me an offer",
                                "price": 1.0,
                                "label": "junk",
                                "reason_tag": "Make Offer / Bait",
                            }
                        ],
                        "captures": [
                            {
                                "platform": "facebook",
                                "listing_id": "fb_good_1",
                                "title": "Sony WH-1000XM5 Headphones Mint",
                                "description": "Local Arlington pickup, comes with case",
                                "price": "$175",
                                "url": "https://www.facebook.com/marketplace/item/123456789",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            sync_res = ingest_zaps_and_captures(
                zaps_json, store=store, watch_items=watch_items, learner=learner
            )
            self.assertEqual(sync_res["zaps_imported"], 1)
            self.assertEqual(sync_res["captures_imported"], 1)

            # Seed multi-week snapshot for SVG sparkline
            store.record_snapshot(
                watch_id="sony-wh-1000xm5",
                platform="ebay",
                prices=[225.0, 240.0],
                captured_at="2026-11-12T10:00:00+00:00",
            )
            store.record_snapshot(
                watch_id="sony-wh-1000xm5",
                platform="ebay",
                prices=[181.0, 210.0],
                captured_at="2026-12-03T10:00:00+00:00",
            )

            digest_path = tmp_dir / "deal_digest.html"
            generate_deal_digest(
                watch_items=watch_items,
                store=store,
                learner=learner,
                output_path=digest_path,
            )
            html_out = digest_path.read_text(encoding="utf-8")
            self.assertIn("sparkline-svg", html_out)
            self.assertIn("Alt+Z", html_out)
            self.assertIn("Sony WH-1000XM5", html_out)
            self.assertIn("$175.00", html_out)

            urls = build_platform_search_urls(watch_items[0])
            self.assertIn("camelcamelcamel.com/product/B09XS7JWHH", urls["camelcamelcamel"])
            self.assertIn("postal=22201", urls["craigslist"])

    def test_cli_watch_workflow_and_systemd_unit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wl_path = tmp_dir / "watchlist.yaml"
            db_path = tmp_dir / "buy.sqlite3"
            fixture_path = tmp_dir / "ebay_fixture.json"
            digest_path = tmp_dir / "deal_digest.html"
            scrubber_path = tmp_dir / "scrubber_sync.json"
            unit_dir = tmp_dir / "systemd_user"

            init_proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "local_sales_poster.py"),
                    "watch",
                    "init",
                    "--watchlist",
                    str(wl_path),
                    "--db",
                    str(db_path),
                    "--json",
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(init_proc.stdout)["item_count"], 2)

            fixture_path.write_text(
                json.dumps(
                    {
                        "sony-wh-1000xm5": {
                            "itemSummaries": [
                                {
                                    "itemId": "v1|2001|0",
                                    "title": "Sony WH-1000XM5 Ear Pad Replacement Cushion",
                                    "price": {"value": "14.00"},
                                    "condition": "New",
                                },
                                {
                                    "itemId": "v1|2002|0",
                                    "title": "Sony WH-1000XM5 Headphones Silver Clean",
                                    "price": {"value": "178.00"},
                                    "shippingOptions": [{"shippingCostType": "FREE"}],
                                    "condition": "Used",
                                },
                            ]
                        },
                        "herman-miller-aeron-local": {"itemSummaries": []},
                    }
                ),
                encoding="utf-8",
            )

            check_proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "local_sales_poster.py"),
                    "watch",
                    "check",
                    "--watchlist",
                    str(wl_path),
                    "--db",
                    str(db_path),
                    "--ebay-fixture",
                    str(fixture_path),
                    "--output",
                    str(digest_path),
                    "--export-scrubber",
                    str(scrubber_path),
                    "--json",
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=True,
            )
            check_out = json.loads(check_proc.stdout)
            self.assertTrue(Path(check_out["digest_html"]).is_file())
            self.assertTrue(Path(check_out["scrubber_sync_json"]).is_file())
            sony_stats = next(
                w for w in check_out["watches"] if w["watch_id"] == "sony-wh-1000xm5"
            )
            self.assertEqual(sony_stats["ebay_kept"], 1)
            self.assertEqual(sony_stats["ebay_rejected"], 1)

            sched_proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "local_sales_poster.py"),
                    "watch",
                    "schedule-unit",
                    "--watchlist",
                    str(wl_path),
                    "--output-dir",
                    str(unit_dir),
                    "--json",
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=True,
            )
            sched_out = json.loads(sched_proc.stdout)
            timer_text = Path(sched_out["timer"]).read_text(encoding="utf-8")
            self.assertIn("Persistent=true", timer_text)
            self.assertIn("OnCalendar=weekly", timer_text)


if __name__ == "__main__":
    unittest.main()
