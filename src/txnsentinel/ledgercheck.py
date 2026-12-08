"""ledgercheck - integrity checks for general-ledger and accounts-payable extracts.

Runs recurring audit tests over a CSV of postings (entry_id, date, amount and,
where present, time, vendor, invoice_no, entered_by, approved_by):

* Benford first-digit test: chi-square statistic and mean absolute deviation
  (MAD), graded with Nigrini's first-digit bands (close conformity < 0.006,
  acceptable 0.006-0.012, marginally acceptable 0.012-0.015, nonconformity
  above 0.015);
* duplicate payments: same vendor and amount within N days, and the same
  vendor and invoice number posted more than once;
* round-number amounts (exact multiples of a unit, default 1000);
* postings on weekends and outside business hours;
* segregation of duties: entries approved by the person who entered them.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from datetime import date, datetime, time
from typing import Dict, List, Optional, Sequence, Tuple

BENFORD = [math.log10(1 + 1 / d) for d in range(1, 10)]
MAD_BANDS = [(0.006, "close conformity"), (0.012, "acceptable conformity"),
             (0.015, "marginally acceptable conformity")]
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def first_digit(value: float) -> Optional[int]:
    """Leading significant digit of a non-zero number, else None."""
    if value == 0 or not math.isfinite(value):
        return None
    return int(f"{abs(value):.6e}"[0])


def chi2_sf_even(statistic: float, df: int) -> float:
    """Upper-tail probability of a chi-square statistic for an even df."""
    half = statistic / 2.0
    term, total = 1.0, 1.0
    for k in range(1, df // 2):
        term *= half / k
        total += term
    return min(1.0, math.exp(-half) * total)


def benford_test(amounts: Sequence[float], min_amount: float = 10.0) -> Dict:
    """First-digit test of amounts whose absolute value is at least ``min_amount``."""
    digits = [first_digit(a) for a in amounts if abs(a) >= min_amount]
    digits = [d for d in digits if d is not None]
    n = len(digits)
    if n == 0:
        raise ValueError(f"no amounts >= {min_amount} for the Benford test")
    counts = [digits.count(d) for d in range(1, 10)]
    observed = [c / n for c in counts]
    chi2 = sum((c - n * e) ** 2 / (n * e) for c, e in zip(counts, BENFORD))
    mad = sum(abs(o - e) for o, e in zip(observed, BENFORD)) / 9
    conformity = next((label for limit, label in MAD_BANDS if mad < limit), "nonconformity")
    result = {"n": n, "counts": counts, "observed": observed, "expected": BENFORD,
              "chi_square": chi2, "df": 8, "p_value": chi2_sf_even(chi2, 8),
              "mad": mad, "conformity": conformity}
    if n < 300:
        result["note"] = "fewer than 300 amounts: treat the MAD band with caution"
    return result


def _parse_time(text: str) -> Optional[time]:
    text = text.strip()
    return time.fromisoformat(text) if text else None


def read_ledger(path: str) -> Tuple[List[Dict], List[str]]:
    """Read ledger entries and the list of column names found in the file."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        columns = [c.strip() for c in reader.fieldnames or []]
        missing = [c for c in ("entry_id", "date", "amount") if c not in columns]
        if missing:
            raise ValueError(f"missing required columns in {path}: {missing}")
        entries = []
        for line, raw in enumerate(reader, start=2):
            row = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
            try:
                stamp = row["date"].replace("T", " ")
                posted = date.fromisoformat(stamp[:10])
                clock = _parse_time(row.get("time", "") or stamp[11:])
                amount = float(row["amount"].replace(",", "").replace("$", ""))
            except ValueError as exc:
                raise ValueError(f"{path} line {line}: {exc}") from None
            entries.append({**row, "date": posted, "time": clock, "amount": amount})
    return entries, columns


def _finding(entry: Dict, detail: str) -> Dict:
    return {"entry_id": entry["entry_id"], "date": entry["date"].isoformat(),
            "vendor": entry.get("vendor", ""), "amount": entry["amount"], "detail": detail}


def _norm(text: Optional[str]) -> str:
    return " ".join((text or "").split()).casefold()


def duplicate_amounts(entries: Sequence[Dict], days: int = 7) -> List[Dict]:
    """Later entries with the same vendor and amount as one within ``days`` days."""
    groups: Dict[Tuple[str, int], List[Dict]] = {}
    for e in entries:
        if _norm(e.get("vendor")) and e["amount"] != 0:
            groups.setdefault((_norm(e.get("vendor")), round(e["amount"] * 100)), []).append(e)
    found = []
    for group in groups.values():
        group.sort(key=lambda e: e["date"])
        for prev, cur in zip(group, group[1:]):
            gap = (cur["date"] - prev["date"]).days
            if gap <= days:
                when = "same day" if gap == 0 else f"{gap} day{'s' if gap > 1 else ''} earlier"
                found.append(_finding(cur, f"same vendor and amount as {prev['entry_id']} "
                                           f"({when})"))
    return found


def duplicate_invoices(entries: Sequence[Dict]) -> List[Dict]:
    """Every repeat of a vendor + invoice number pair after its first posting."""
    first: Dict[Tuple[str, str], Dict] = {}
    found = []
    for e in sorted(entries, key=lambda e: e["date"]):
        key = (_norm(e.get("vendor")), _norm(e.get("invoice_no")))
        if not key[0] or not key[1]:
            continue
        if key in first:
            found.append(_finding(e, f"invoice {e['invoice_no']} already posted as "
                                     f"{first[key]['entry_id']}"))
        else:
            first[key] = e
    return found


def round_amounts(entries: Sequence[Dict], unit: float = 1000.0) -> List[Dict]:
    """Entries whose amount is a non-zero exact multiple of ``unit``."""
    cents = round(unit * 100)
    return [_finding(e, f"exact multiple of {unit:g}") for e in entries
            if e["amount"] != 0 and round(abs(e["amount"]) * 100) % cents == 0]


def weekend_postings(entries: Sequence[Dict]) -> List[Dict]:
    return [_finding(e, f"posted on a {DAY_NAMES[e['date'].weekday()]}")
            for e in entries if e["date"].weekday() >= 5]


def after_hours_postings(entries: Sequence[Dict], start: time = time(8),
                         end: time = time(18)) -> List[Dict]:
    return [_finding(e, f"posted at {e['time'].strftime('%H:%M')}, outside "
                        f"{start.strftime('%H:%M')}-{end.strftime('%H:%M')}")
            for e in entries if e["time"] is not None and not start <= e["time"] < end]


def self_approvals(entries: Sequence[Dict]) -> List[Dict]:
    return [_finding(e, f"entered and approved by {e['entered_by']}") for e in entries
            if _norm(e.get("entered_by")) and _norm(e.get("entered_by")) == _norm(e.get("approved_by"))]


def run_checks(entries: Sequence[Dict], columns: Sequence[str], dup_days: int = 7,
               round_unit: float = 1000.0, hours: Tuple[time, time] = (time(8), time(18)),
               min_amount: float = 10.0) -> Dict:
    """Run every check whose columns are present and return a report."""
    has = set(columns)
    has.discard("time")  # times may also come from the date column
    if any(e["time"] is not None for e in entries):
        has.add("time")
    plan = [
        ("duplicate_amount", f"same vendor and amount within {dup_days} days", {"vendor"},
         lambda: duplicate_amounts(entries, dup_days)),
        ("duplicate_invoice", "same vendor and invoice number", {"vendor", "invoice_no"},
         lambda: duplicate_invoices(entries)),
        ("round_amount", f"exact multiples of {round_unit:g}", set(),
         lambda: round_amounts(entries, round_unit)),
        ("weekend", "posted on Saturday or Sunday", set(), lambda: weekend_postings(entries)),
        ("after_hours", f"posted outside {hours[0].strftime('%H:%M')}-"
                        f"{hours[1].strftime('%H:%M')}", {"time"},
         lambda: after_hours_postings(entries, *hours)),
        ("self_approval", "entered_by equals approved_by", {"entered_by", "approved_by"},
         lambda: self_approvals(entries)),
    ]
    checks = []
    for name, description, needs, run in plan:
        absent = sorted(needs - has)
        findings = [] if absent else run()
        checks.append({"name": name, "description": description, "count": len(findings),
                       "skipped": f"missing column(s): {', '.join(absent)}" if absent else None,
                       "findings": findings})
    benford = benford_test([e["amount"] for e in entries], min_amount)
    flagged = {f["entry_id"] for c in checks for f in c["findings"]}
    return {"entries": len(entries), "benford": benford, "checks": checks,
            "flagged_entries": len(flagged),
            "has_findings": bool(flagged) or benford["conformity"] == "nonconformity"}


def render(report: Dict, limit: int = 10) -> str:
    b = report["benford"]
    lines = [f"ledgercheck: {report['entries']} entries, {report['flagged_entries']} flagged "
             "by at least one check", "",
             f"Benford first-digit test ({b['n']} amounts)",
             "digit  observed  expected  count"]
    for d in range(9):
        lines.append(f"{d + 1:>5}  {b['observed'][d]:>8.4f}  {b['expected'][d]:>8.4f}  "
                     f"{b['counts'][d]:>5}")
    lines.append(f"chi-square {b['chi_square']:.2f} (df 8, p={b['p_value']:.3f}), "
                 f"MAD {b['mad']:.4f}: {b['conformity']}")
    if "note" in b:
        lines.append(f"note: {b['note']}")
    lines += ["", f"{'check':<18}  {'flagged':>7}  description"]
    for c in report["checks"]:
        count = "skipped" if c["skipped"] else str(c["count"])
        lines.append(f"{c['name']:<18}  {count:>7}  {c['skipped'] or c['description']}")
    for c in report["checks"]:
        if not c["findings"]:
            continue
        lines += ["", f"{c['name']}:"]
        shown = c["findings"] if limit <= 0 else c["findings"][:limit]
        for f in shown:
            lines.append(f"  {f['entry_id']}  {f['date']}  {f['vendor'][:22]:<22}  "
                         f"{f['amount']:>12,.2f}  {f['detail']}")
        if len(shown) < len(c["findings"]):
            lines.append(f"  ... and {len(c['findings']) - len(shown)} more (--limit 0 lists all)")
    return "\n".join(lines)


def _hours(text: str) -> Tuple[time, time]:
    start, _, end = text.partition("-")
    return time.fromisoformat(start.strip()), time.fromisoformat(end.strip())


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="ledgercheck", description=__doc__.split("\n\n")[0])
    p.add_argument("ledger", help="CSV of ledger or payables entries")
    p.add_argument("--dup-days", type=int, default=7, help="window for same vendor+amount")
    p.add_argument("--round-unit", type=float, default=1000.0)
    p.add_argument("--business-hours", default="08:00-18:00", help="HH:MM-HH:MM")
    p.add_argument("--min-amount", type=float, default=10.0,
                   help="smallest absolute amount used in the Benford test")
    p.add_argument("--limit", type=int, default=10, help="findings listed per check (0 = all)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--fail-on-findings", action="store_true",
                   help="exit with status 1 when any entry is flagged or Benford nonconforms")
    args = p.parse_args(argv)
    try:
        if args.round_unit <= 0 or args.dup_days < 0:
            raise ValueError("--round-unit must be positive and --dup-days non-negative")
        entries, columns = read_ledger(args.ledger)
        report = run_checks(entries, columns, args.dup_days, args.round_unit,
                            _hours(args.business_hours), args.min_amount)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else render(report, args.limit))
    return 1 if args.fail_on_findings and report["has_findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
