"""Prospective comparison of the existing selection and affordable alternatives."""
import csv
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from zoneinfo import ZoneInfo

EXPERIMENT = "EXP-2026-12-07"
REGISTERED_AT = datetime.fromisoformat("2026-12-07T01:09:01+09:00")
FIRST_WEEK = REGISTERED_AT.date().isoformat()
ARMS = {"original": "従来方式", "affordable": "資金・損失上限内から選ぶ方式"}
CAPITAL = Decimal(1000000)
BASE = "hypothetical_base"
STRESS = "hypothetical_stress"
JST = ZoneInfo("Asia/Tokyo")


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def fits_limits(row, shares, cost_model=BASE):
    entry, stop = (Decimal(row[k]) for k in ("entry_limit", "stop_price"))
    buy = entry * shares
    sell = stop * shares
    # Reserve the fee and slippage separately, rounded up to whole yen.
    slip = Decimal("0.001") if cost_model == BASE else Decimal("0.0025")

    def reserve(amount):
        return sum((amount * rate).to_integral_value(rounding=ROUND_CEILING) for rate in (Decimal("0.001"), slip))

    entry_cost, exit_cost = reserve(buy), reserve(sell)
    return buy + entry_cost <= 250000 and buy - sell + entry_cost + exit_cost <= 5000


def ranked_codes(pool, count, *, affordable):
    eligible = []
    sectors = Counter()
    for row in sorted(pool, key=lambda r: int(r["priority"])):
        if len(eligible) >= count:
            break
        if sectors[row["sector"]] < 2 and (not affordable or fits_limits(row, int(row["lot_size"]))):
            eligible.append(row["stock_code"])
            sectors[row["sector"]] += 1
    return eligible


def registrations(root):
    recs = read(root / "history/recommendations.csv")
    universe = {(r["screening_date"], r["stock_code"]): r for r in read(root / "history/universe.csv")}
    manifest = {r["path"] for r in read(root / "data/manifest.csv")}
    runs = {}
    for row in read(root / "history/selection_runs.csv"):
        day = row["screening_date"]
        registered = datetime.fromisoformat(row["registered_at"])
        if (day < FIRST_WEEK or day in runs or registered.utcoffset() is None
                or registered < REGISTERED_AT or registered.astimezone(JST).date().isoformat() != day):
            raise ValueError(f"Invalid screening registration: {day}")
        if row["status"] == "incomplete":
            runs[day] = None
            continue
        path = f"data/{day}/selection_pool.csv"
        if row["status"] != "registered" or path not in manifest:
            raise ValueError(f"Missing registered selection pool: {day}")
        with (root / path).open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fields = {"priority", "stock_code", "sector", "lot_size", "entry_limit", "stop_price", "target_price", "terms_file"}
            if not fields.issubset(reader.fieldnames or []):
                raise ValueError(f"Missing selection pool columns: {day}")
            pool = list(reader)
        codes = [r["stock_code"] for r in pool]
        priorities = sorted(int(r["priority"]) for r in pool)
        if len(set(codes)) != len(codes) or priorities != list(range(1, len(pool) + 1)):
            raise ValueError(f"Duplicate or missing ranks in selection pool: {day}")
        for item in pool:
            record = universe.get((day, item["stock_code"]))
            stop, entry, target = (Decimal(item[k]) for k in ("stop_price", "entry_limit", "target_price"))
            if (item["terms_file"] not in manifest or not item["terms_file"].startswith(f"data/{day}/")
                    or not record or record["hard_exclusion"] or record["sector"] != item["sector"]
                    or not 0 < stop < entry < target or int(item["lot_size"]) <= 0):
                raise ValueError(f"Invalid selection pool candidate: {day} {item['stock_code']}")
        selected = sorted((r for r in recs if r["recommendation_date"] == day), key=lambda r: int(r["rank"]))
        indexed = {r["stock_code"]: r for r in pool}
        for rec in selected:
            candidate = indexed.get(rec["stock_code"])
            if not candidate or any(Decimal(candidate[field]) != Decimal(rec[original_field])
                                    for field, original_field in (("entry_limit","entry_high"), ("stop_price","stop_price"), ("target_price","target1"))):
                raise ValueError(f"Selection pool differs from original recommendation: {day} {rec['stock_code']}")
        original = [r["stock_code"] for r in selected]
        if len(original) > 5 or ranked_codes(pool, len(original), affordable=False) != original:
            raise ValueError(f"Original order does not match preregistered ranking: {day}")
        runs[day] = {"original": original, "affordable": ranked_codes(pool, len(original), affordable=True)}
    for report in (root / "reports/screening").glob("????-??-??.md"):
        if report.stem >= FIRST_WEEK and report.stem not in runs:
            raise ValueError(f"Missing weekly selection comparison: {report.stem}")
    return runs


def validate_accounts(root, plans, trades, navs):
    runs = registrations(root)
    stamps = {r["screening_date"]: datetime.fromisoformat(r["registered_at"])
              for r in read(root / "history/selection_runs.csv")}
    pools = {day: {r["stock_code"]: r for r in read(root / "data" / day / "selection_pool.csv")}
             for day, picks in runs.items() if picks is not None}
    by_id = {r["plan_id"]: r for r in plans}
    for plan in plans:
        arm, day, code = (plan[k] for k in ("strategy_id", "recommendation_date", "stock_code"))
        if arm not in ARMS and not plan["plan_id"].startswith(EXPERIMENT + "-"):
            continue
        if (not plan["plan_id"].startswith(EXPERIMENT + "-") or not runs.get(day)
                or code not in runs[day].get(arm, []) or plan["protocol_id"] != "EP-1"
                or plan["order_date"] <= min(runs) or plan["cost_model_id"] not in (BASE, STRESS)
                or datetime.fromisoformat(plan["created_at"]) < stamps[day]):
            raise ValueError(f"Plan without matching prospective selection: {plan['plan_id']}")
        row = pools[day][code]
        shares = int(plan["shares"])
        if (int(plan["lot_size"]) != int(row["lot_size"]) or shares <= 0 or shares % int(row["lot_size"])
                or any(Decimal(plan[k]) != Decimal(row[k]) for k in ("entry_limit", "stop_price", "target_price"))
                or not fits_limits(row, shares, plan["cost_model_id"])):
            raise ValueError(f"Comparison plan exceeds frozen terms: {plan['plan_id']}")
    for trade in trades:
        plan = by_id.get(trade["plan_id"], {})
        if trade["strategy_id"] in ARMS or plan.get("strategy_id") in ARMS:
            if any(trade[k] != plan.get(k) for k in ("strategy_id", "stock_code", "recommendation_date", "cost_model_id", "protocol_id")):
                raise ValueError(f"Comparison trade differs from plan: {trade['trade_id']}")
    for row in navs:
        if row["experiment_id"] != EXPERIMENT and row["strategy_id"] not in ARMS:
            continue
        if (row["experiment_id"] != EXPERIMENT or row["strategy_id"] not in ARMS or not runs
                or row["date"] < min(runs) or row["protocol_id"] != "EP-1"
                or row["cost_model_id"] not in (BASE, STRESS) or Decimal(row["initial_capital_jpy"]) != CAPITAL):
            raise ValueError("Invalid comparison NAV identity or baseline")
        if row["date"] == min(runs) and row["audit_status"] == "verified":
            if (Decimal(row["cash_jpy"]) != CAPITAL or Decimal(row["market_value_jpy"]) != 0
                    or Decimal(row["dividend_receivable_jpy"]) != 0):
                raise ValueError("Initial comparison NAV must be entirely in cash")


def paired_performance(runs, navs, holidays):
    """Only compare equally funded accounts on a common verified valuation date."""
    if not runs:
        return "初回スクリーニング待ち", None
    if all(r is None for r in runs.values()):
        return "選定データを確認中", None
    start = min(runs)
    rows = [r for r in navs if r["experiment_id"] == EXPERIMENT and r["cost_model_id"] == BASE]
    if not rows:
        return "初回の評価待ち", None
    end = max(r["date"] for r in rows)
    verified = {(r["strategy_id"], r["date"]): r for r in rows if r["audit_status"] == "verified"}
    if end <= start:
        return "両方式の評価待ち", None
    sessions = [start]
    day = date.fromisoformat(start)
    last = date.fromisoformat(end)
    years = {int(h[:4]) for h in holidays}
    if any(year not in years for year in range(day.year, last.year + 1)):
        return "営業日カレンダーを確認中", None
    while day < last:
        day += timedelta(days=1)
        if day.weekday() < 5 and day.isoformat() not in holidays:
            sessions.append(day.isoformat())
    if sessions[-1] != end:
        return "評価日の確認中", None
    result = {}
    for arm in ARMS:
        if any((arm, d) not in verified for d in sessions):
            return "日次残高を照合中", None
        values = [Decimal(verified[arm, d]["nav_jpy"]) for d in sessions]
        if values[0] != CAPITAL:
            raise ValueError("Comparison accounts must start with the same capital")
        peak = CAPITAL
        drawdown = Decimal(0)
        for value in values:
            peak = max(peak, value)
            drawdown = min(drawdown, (value / peak - 1) * 100)
        result[arm] = (values[-1], drawdown)
    return end, result


if __name__ == "__main__":
    from argparse import ArgumentParser
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    day = parser.parse_args().date
    runs = registrations(Path(__file__).resolve().parents[1])
    if day not in runs:
        parser.exit(1, f"{day} の事前登録がありません。\n")
    if runs[day] is None:
        print("調査未完了")
    else:
        for arm, codes in runs[day].items():
            print(ARMS[arm], "、".join(codes) or "見送り")
