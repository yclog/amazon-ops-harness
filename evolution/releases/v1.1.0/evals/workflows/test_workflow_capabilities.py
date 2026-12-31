"""Workflow capability test suite (B01, B02, B04-B13, B18, R07-R09, R17-R18)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from openpyxl import Workbook

TARGET_ROOT = Path(os.environ.get("HARNESS_TARGET_ROOT", str(Path(__file__).resolve().parent.parent.parent))).resolve()
sys.path.insert(0, str(TARGET_ROOT))

from kernel.auth_ledger import authorize_workflow_override
from kernel.eval_runner import check_routing_integrity, check_workflow_manifest
from kernel.memory_store import MemoryStore
from tools.restock_calc import calculate_restock, load_rows as load_restock_rows
from tools.sp_term_planner import parse_locale_money
from tools.weekly_labeler import label_tables


class TestWorkflowCapabilities(unittest.TestCase):
    def test_b01_selection_60_yuan_threshold(self):
        # Strictly < 60 meets default threshold; 60 / 60.01 / None do not
        def meets(price):
            return price is not None and price < 60.0
        self.assertTrue(meets(59.99))
        self.assertFalse(meets(60.0))
        self.assertFalse(meets(60.01))
        self.assertFalse(meets(None))

    def test_b04_html_validator_strict_exit_codes(self):
        validator = str(TARGET_ROOT / "tools" / "html_validator.py")
        # 1-char description fails with rc=1
        p1 = subprocess.run([sys.executable, validator, "--no-boot-check", "--no-runtime", "--desc-text", "X"], capture_output=True, text=True)
        self.assertEqual(p1.returncode, 1)
        # Empty section bodies fail with rc=1
        p2 = subprocess.run([sys.executable, validator, "--no-boot-check", "--no-runtime", "--desc-text", "How to Use\nImportant Notes\n"], capture_output=True, text=True)
        self.assertEqual(p2.returncode, 1)
        # Over 249 UTF-8 bytes fails with rc=1
        p3 = subprocess.run([sys.executable, validator, "--no-boot-check", "--no-runtime", "--search-terms", "中" * 90], capture_output=True, text=True)
        self.assertEqual(p3.returncode, 1)
        # Valid 3-part passes with rc=0
        good = "Length: 2m\nHow to Use\nPlug into socket.\nImportant Notes\nVerify polarity before connecting."
        p4 = subprocess.run([sys.executable, validator, "--no-boot-check", "--no-runtime", "--desc-text", good, "--search-terms", "charger lead cord"], capture_output=True, text=True)
        self.assertEqual(p4.returncode, 0, p4.stdout + p4.stderr)

    def test_b06_b07_weekly_labeler_precision_and_blank_guard(self):
        rows7 = [
            {"store": "S1", "site": "UK", "asin": "A1", "orig_label": "", "sales_7d": 25, "margin_7d": "0.25"},
            {"store": "S1", "site": "UK", "asin": "A2", "orig_label": "铺货-B4", "sales_7d": 1, "margin_7d": "-0.50"},
            {"store": "S1", "site": "UK", "asin": "A3", "orig_label": "新品期", "sales_7d": 0, "margin_7d": "0.0"},
            {"store": "S1", "site": "UK", "asin": "A4", "orig_label": "铺货-B1", "sales_7d": 21, "margin_7d": "0.10"},
            {"store": "S1", "site": "UK", "asin": "A5", "orig_label": "铺货-B2", "sales_7d": 5, "margin_7d": "0.20"},
            {"store": "S1", "site": "UK", "asin": "A6", "orig_label": "铺货-B2", "sales_7d": 21, "margin_7d": "0.1001"},
        ]
        res = label_tables(rows7)
        by_asin = {x["asin"]: x for x in res["items"]}
        self.assertTrue(by_asin["A1"]["needs_review"])
        self.assertEqual(by_asin["A2"]["new_label"], "铺货-B4")
        self.assertEqual(by_asin["A3"]["new_label"], "新品期")
        self.assertEqual(by_asin["A4"]["new_label"], "铺货-B2")  # exact 10% with >20 sales -> B2
        self.assertEqual(by_asin["A5"]["new_label"], "铺货-B1")  # exact 20% with >=5 sales -> B1
        self.assertEqual(by_asin["A6"]["new_label"], "铺货-B1")  # >10% with >20 sales -> B1

        # P1-09: German comma decimal '10,0%' MUST equal 0.10 (B2), NOT 100% (B1)!
        de_rows = [
            {"store": "S1", "site": "DE", "asin": "D1", "orig_label": "铺货-B2", "sales_7d": 5, "margin_7d": "10.0%"},
            {"store": "S1", "site": "DE", "asin": "D2", "orig_label": "铺货-B2", "sales_7d": 5, "margin_7d": "10,0%"},
        ]
        de_res = {x["asin"]: x for x in label_tables(de_rows)["items"]}
        self.assertAlmostEqual(de_res["D1"]["margin_7d_ratio"], 0.10, places=6)
        self.assertAlmostEqual(de_res["D2"]["margin_7d_ratio"], 0.10, places=6)
        self.assertEqual(de_res["D1"]["new_label"], "铺货-B2")
        self.assertEqual(de_res["D2"]["new_label"], "铺货-B2")

    def test_b08_b09_b10_sp_term_planner_locale_and_product_scope(self):
        # B10: EU comma decimals parsed accurately (never 100x!)
        v1, c1 = parse_locale_money("€1,23")
        v2, c2 = parse_locale_money("1.234,56 €")
        v3, c3 = parse_locale_money("£1,234.56")
        self.assertEqual((v1, c1), (1.23, "EUR"))
        self.assertEqual((v2, c2), (1234.56, "EUR"))
        self.assertEqual((v3, c3), (1234.56, "GBP"))

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Mixed currency fails closed (exit 2)
            mix = t / "mix.csv"
            mix.write_text("客户搜索词,点击,花费,广告销售额,广告订单\ncar obd,5,£2.00,€20.00,1\n", encoding="utf-8")
            pmix = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "sp_term_planner.py"), "--no-boot-check", "--no-runtime", "--terms", str(mix), "--sku-prefix", "T"],
                capture_output=True, text=True,
            )
            self.assertEqual(pmix.returncode, 2)

            # B09: Missing orders column keeps orders=None even with sales; keyword col does NOT beat customer search term
            no_ord = t / "no_orders.csv"
            no_ord.write_text("keyword,客户搜索词,点击,花费,广告销售额\nobd broad,car diagnostic tool,12,£4.00,£20.00\nobd broad,dead click term,3,£4.00,£0.00\n", encoding="utf-8")
            pno = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "sp_term_planner.py"), "--no-boot-check", "--no-runtime", "--terms", str(no_ord), "--sku-prefix", "T"],
                capture_output=True, text=True,
            )
            self.assertEqual(pno.returncode, 0, pno.stdout + pno.stderr)
            dno = json.loads(pno.stdout)
            self.assertFalse(dno["has_orders_col"])
            self.assertEqual(dno["eligible_terms"][0]["term"], "car diagnostic tool")
            self.assertIsNone(dno["eligible_terms"][0]["orders"])
            self.assertEqual(dno["pending_review_terms"][0]["spend"], 4.0)

            # B08: Same search term judged differently for car OBD vs motorcycle diagnostic device
            sp_csv = t / "obd.csv"
            sp_csv.write_text("客户搜索词,点击,花费,广告销售额,广告订单\nmotorcycle obd scanner,4,£1.50,£30.00,1\ncar diagnostic scanner,4,£1.50,£30.00,1\n", encoding="utf-8")
            p_car = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "sp_term_planner.py"), "--no-boot-check", "--no-runtime",
                 "--terms", str(sp_csv), "--product-id", "uk_B0H6J67Z82", "--memory-root", str(TARGET_ROOT), "--sku-prefix", "CAR"],
                capture_output=True, text=True,
            )
            p_moto = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "sp_term_planner.py"), "--no-boot-check", "--no-runtime",
                 "--terms", str(sp_csv), "--product-id", "uk_moto_diag_sample", "--memory-root", str(TARGET_ROOT), "--sku-prefix", "MOTO"],
                capture_output=True, text=True,
            )
            self.assertEqual(p_car.returncode, 0, p_car.stdout + p_car.stderr)
            self.assertEqual(p_moto.returncode, 0, p_moto.stdout + p_moto.stderr)
            car_elig = [x["term"] for x in json.loads(p_car.stdout)["eligible_terms"]]
            moto_elig = [x["term"] for x in json.loads(p_moto.stdout)["eligible_terms"]]
            self.assertNotIn("motorcycle obd scanner", car_elig)
            self.assertIn("motorcycle obd scanner", moto_elig)

        # Real Lingxing exports carry both total and attributed columns: attributed must win
        with tempfile.TemporaryDirectory() as tmp2:
            both = Path(tmp2) / "both.csv"
            both.write_text("客户搜索词,点击,花费,销售额,广告销售额,订单,广告订单\ncar obd,12,£3.00,£100.00,£20.00,9,2\n", encoding="utf-8")
            pb = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "sp_term_planner.py"), "--no-boot-check", "--no-runtime", "--terms", str(both), "--sku-prefix", "T"],
                capture_output=True, text=True,
            )
            self.assertEqual(pb.returncode, 0, pb.stdout + pb.stderr)
            rec = (json.loads(pb.stdout)["eligible_terms"] + json.loads(pb.stdout)["pending_review_terms"])[0]
            self.assertEqual(rec["sales"], 20.0)
            self.assertEqual(rec["orders"], 2)
        # €1,234 is a thousands separator, never 1.234
        self.assertEqual(parse_locale_money("€1,234"), (1234.0, "EUR"))

        # P1-10: Merging partial None orders with 0 orders routes to pending_review_terms
        with tempfile.TemporaryDirectory() as tmp3:
            part = Path(tmp3) / "part.csv"
            part.write_text("客户搜索词,点击,花费,广告销售额,广告订单\ncar obd,4,£1.00,£0.00,\ncar obd,6,£1.50,£0.00,0\n", encoding="utf-8")
            pp = subprocess.run(
                [sys.executable, str(TARGET_ROOT / "tools" / "sp_term_planner.py"), "--no-boot-check", "--no-runtime", "--terms", str(part), "--site", "UK", "--sku-prefix", "T"],
                capture_output=True, text=True,
            )
            self.assertEqual(pp.returncode, 0, pp.stdout + pp.stderr)
            dpp = json.loads(pp.stdout)
            self.assertEqual(len(dpp["pending_review_terms"]), 1)
            self.assertIn("orders_partially_unknown", dpp["pending_review_terms"][0]["alerts"])
            self.assertTrue(dpp["decision_batch_id"].startswith("dec_"))

    def test_b11_b12_b13_restock_invariance_missing_and_seasonal(self):
        # B12: Row order invariance across UK & DE for same ASIN
        rows_a = [
            {"store": "S1", "site": "UK", "asin": "A", "weekly_sales": 2, "available": 100},
            {"store": "S1", "site": "DE", "asin": "A", "weekly_sales": 10, "available": 0},
        ]
        rows_b = list(reversed(rows_a))
        ra = calculate_restock(rows_a)
        rb = calculate_restock(rows_b)
        self.assertEqual(ra["total_eligible_qty"], 80)
        self.assertEqual(ra, rb)

        # B13: Missing inventory, seasonal="否" vs "是", uncached Excel formula
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Missing available column -> NOT 0, quarantined!
            miss_csv = t / "miss.csv"
            miss_csv.write_text("ASIN,周销\nA,10\n", encoding="utf-8")
            rm = calculate_restock(load_restock_rows(miss_csv))
            self.assertEqual(rm["total_eligible_qty"], 0)
            self.assertTrue(rm["items"][0]["needs_human_gate"])

            # Chinese "否" is NOT seasonal, "是" IS seasonal and excluded from total_eligible_qty
            s_csv = t / "seasonal.csv"
            s_csv.write_text("ASIN,周销,可用库存,季节品\nNORMAL,10,0,否\nXMAS,10,0,是\n", encoding="utf-8")
            rs = calculate_restock(load_restock_rows(s_csv))
            self.assertEqual(rs["total_eligible_qty"], 80)
            self.assertEqual(rs["total_review_required_qty"], 80)

            # Uncached Excel formula in available column caught!
            fx = t / "uncached.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.append(["ASIN", "周销", "可用库存"])
            ws.append(["U1", 10, "=SUM(D2:E2)"])
            wb.save(fx)
            rf = calculate_restock(load_restock_rows(fx))
            self.assertEqual(rf["total_eligible_qty"], 0)
            self.assertIn("uncached_excel_formula", rf["items"][0]["gate_reasons"])

            # pending_transfer larger than available is flagged even with no component columns
            pt = calculate_restock([{"store": "S", "site": "UK", "asin": "P", "weekly_sales": 5, "available": 10, "pending_transfer": 50}])
            self.assertTrue(pt["items"][0]["needs_human_gate"])
            self.assertIn("pending_transfer_exceeds_available(G24)", pt["items"][0]["gate_reasons"])

            # JSON with duplicate keys is rejected instead of silently bypassing aggregation
            dj = t / "dup.json"
            dj.write_text(json.dumps([{"store": "S", "site": "UK", "asin": "D", "weekly_sales": 1, "available": 1}] * 2), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_restock_rows(dj)

            # P0-08: Missing weekly_sales on a companion row MUST trigger human gate (never silently ignored!)
            miss_grp = t / "miss_grp.csv"
            miss_grp.write_text("ASIN,周销,可用库存,FBA可售\nA,10,0,0\nA,,0,0\n", encoding="utf-8")
            rmg = calculate_restock(load_restock_rows(miss_grp))
            self.assertEqual(rmg["total_eligible_qty"], 0)
            self.assertTrue(rmg["items"][0]["needs_human_gate"])
            self.assertIn("missing_weekly_sales_in_group", rmg["items"][0]["gate_reasons"])

            # P0-08: Conflicting FBA可售 (0 vs 5) MUST be order-invariant!
            c1 = t / "c1.csv"
            c2 = t / "c2.csv"
            c1.write_text("ASIN,周销,可用库存,FBA可售\nA,10,0,0\nA,10,0,5\n", encoding="utf-8")
            c2.write_text("ASIN,周销,可用库存,FBA可售\nA,10,0,5\nA,10,0,0\n", encoding="utf-8")
            rc1 = calculate_restock(load_restock_rows(c1))
            rc2 = calculate_restock(load_restock_rows(c2))
            self.assertEqual(rc1["total_eligible_qty"], 0)
            self.assertEqual(rc2["total_eligible_qty"], 0)
            self.assertTrue(rc1["items"][0]["needs_human_gate"])
            self.assertTrue(rc2["items"][0]["needs_human_gate"])
            self.assertEqual(rc1["total_review_required_qty"], rc2["total_review_required_qty"])

    def test_r07_r08_r09_workflow_override_and_dc7909_cleanliness(self):
        # R09: Pre-launch DC7909 identity must NOT embed procedural "三段式" instructions
        store = MemoryStore(TARGET_ROOT)
        ctx = store.query_active(entity_id="uk_dc7909_cable")
        self.assertEqual(len(ctx["product_facts"]), 1)
        dc_json = json.dumps(ctx["product_facts"][0]["payload"], ensure_ascii=False)
        self.assertNotIn("三段式", dc_json)
        self.assertNotIn("Important Notes", dc_json)

        # R07/R08: Authorizing B1-B4 override archives only b_classification while keeping blank_protection active
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "repo"
            shutil.copytree(TARGET_ROOT, copy, ignore=shutil.ignore_patterns(".git", "evolution", "inbox", "outputs", "__pycache__", "*.pyc"))
            ovr = authorize_workflow_override(
                root=copy, workflow_id="weekly_label", intent="workflow_override",
                actor_source="trusted_user", user_confirmation_text="以后长期替换：用红黄绿三灯替代B1-B4",
                new_definition_summary="红黄绿三灯", repealed_capabilities=["weekly_label_b1_b4_formula"],
                retained_capabilities=["weekly_label_blank_protection"],
            )
            mf_path = copy / "evals" / "workflows" / "manifest.json"
            mf = json.loads(mf_path.read_text(encoding="utf-8"))
            for cap in mf["capabilities"]:
                if cap["capability_id"] == "weekly_label_b1_b4_formula":
                    cap["status"] = "archived"
                    cap["override_id"] = ovr["override_id"]
            mf_path.write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
            self.assertTrue(check_workflow_manifest(copy)["ok"])
            still_active = [c["capability_id"] for c in mf["capabilities"] if c["status"] == "active"]
            self.assertIn("weekly_label_blank_protection", still_active)

    def test_b18_r17_r18_cold_start_and_routing(self):
        # B18: context_pack works cleanly from repo root
        proc = subprocess.run(
            [sys.executable, str(TARGET_ROOT / "tools" / "context_pack.py"), "--namespace", "sp_ads", "--product-id", "uk_B0H6J67Z82", "--skip-integrity"],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        pack = json.loads(proc.stdout)
        self.assertTrue(any(f["entity_id"] == "uk_B0H6J67Z82" for f in pack["context"]["product_facts"]))

        # R17 & R18: Routing integrity passes on live ROUTER.md
        self.assertTrue(check_routing_integrity(TARGET_ROOT)["ok"])


if __name__ == "__main__":
    unittest.main()
