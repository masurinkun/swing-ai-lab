import csv
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from build_site import SiteBuilder
from selection_comparison import ARMS, BASE, STRESS, EXPERIMENT, fits_limits, paired_performance, ranked_codes, registrations


def write(root, filename, columns, records):
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns.split(","))
        writer.writerows(records)


class ComparisonTests(unittest.TestCase):
    def test_one_lot_reserves_cash_and_round_trip_costs(self):
        def fits(entry, stop):
            return fits_limits({"entry_limit": entry, "stop_price": stop}, 100)
        self.assertFalse(fits("2500", "2490"))
        self.assertFalse(fits("1000", "950"))
        self.assertTrue(fits("1000", "956"))
        self.assertFalse(fits_limits({"entry_limit": "1000", "stop_price": "956"}, 100, STRESS))

    def test_shared_candidates_sector_limit_and_no_pick_weeks(self):
        pool = [dict(priority=i, stock_code=str(i), sector=sector, entry_limit="1000",
                     stop_price="975", lot_size="100") for i, sector in enumerate(["銀行", "銀行", "銀行", "電機"], 1)]
        for affordable in (True, False):
            self.assertEqual(ranked_codes(pool, 3, affordable=affordable), ["1", "2", "4"])
            self.assertEqual(ranked_codes(pool, 0, affordable=affordable), [])
        pool[0]["entry_limit"] = "2500"
        self.assertEqual(ranked_codes(pool, 3, affordable=True), ["2", "3", "4"])

    def test_selection_and_published_comparison(self):
        day = "2026-12-07"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pool = f"data/{day}/selection_pool.csv"
            terms = f"data/{day}/conditions.md"
            (root / pool).parent.mkdir(parents=True)
            (root / terms).write_text("Frozen terms")
            write(root, "data/manifest.csv", "path", [(pool,), (terms,)])
            write(root, "history/selection_runs.csv", "screening_date,registered_at,status",
                  [(day, day + "T08:00:00+09:00", "registered")])
            write(root, "history/universe.csv", "screening_date,stock_code,hard_exclusion,sector",
                  [(day, code, "", "銀行") for code in ("X", "Y")])
            write(root, pool, "priority,stock_code,sector,lot_size,entry_limit,stop_price,target_price,terms_file",
                  [(1, "X", "銀行", 100, 3000, 2950, 3150, terms), (2, "Y", "銀行", 100, 1000, 970, 1100, terms)])
            write(root, "history/recommendations.csv", "recommendation_date,rank,stock_code,entry_high,stop_price,target1",
                  [(day, 1, "X", 3000, 2950, 3150)])
            self.assertEqual(registrations(root)[day], {"original": ["X"], "affordable": ["Y"]})
            write(root, "data/jpx_holidays_2026.csv", "date", [("2026-11-23",)])
            cols = "date,experiment_id,strategy_id,cost_model_id,audit_status,nav_jpy"
            navs = [(day, EXPERIMENT, arm, BASE, "verified", 1000000) for arm in ARMS]
            navs += [("2026-12-08", EXPERIMENT, "original", BASE, "verified", 1000000),
                     ("2026-12-08", EXPERIMENT, "affordable", BASE, "verified", 1003010)]
            write(root, "history/portfolio_daily.csv", cols, navs)
            with patch("build_site.ROOT", root):
                builder = SiteBuilder(root / "out")
                page = builder.selection_comparison()
                self.assertIn("資金・損失上限内から選ぶ方式が 3,010円", page)
                self.assertIn("+0.30%", page)
                write(root, "history/portfolio_daily.csv", cols, navs[:-1])
                self.assertIn("日次残高を照合中", builder.selection_comparison())

    def test_missing_days_unverified_and_other_experiments_never_decide_winner(self):
        day = "2026-12-07"
        runs = {day: {"original": [], "affordable": []}}
        holidays = {"2026-11-23"}
        empty = {"date":day, "experiment_id":EXPERIMENT, "cost_model_id":BASE,
                 "audit_status":"verified", "nav_jpy":"1000000"}
        rows = [dict(empty, strategy_id=arm) for arm in ARMS]
        for arm in ARMS:
            rows.append(dict(empty, strategy_id=arm, date="2026-12-09", nav_jpy="999000"))
        self.assertIsNone(paired_performance(runs, rows, holidays)[1])
        for arm in ARMS:
            rows.append(dict(empty, strategy_id=arm, date="2026-12-08"))
        rows[-1]["audit_status"] = "unverified"
        self.assertIsNone(paired_performance(runs, rows, holidays)[1])
        rows[-1]["audit_status"] = "verified"
        rows.append(dict(rows[-1], experiment_id="unrelated", date="2026-12-14", nav_jpy="2000000"))
        end, outcome = paired_performance(runs, rows, holidays)
        self.assertEqual(end, "2026-12-09")
        self.assertEqual(outcome["original"], (Decimal(999000), Decimal("-0.1")))
        self.assertEqual(outcome["original"], outcome["affordable"])
        self.assertIsNone(paired_performance({}, rows, holidays)[1])
