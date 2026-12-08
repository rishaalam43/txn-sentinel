import csv
import io
import json
import os
import random
import tempfile
from datetime import date, datetime, time, timedelta

import pytest

from txnsentinel import (Config, StreamGuard, benford_test, duplicate_amounts, duplicate_invoices,
                         first_digit, robust_z, run_checks, scan)
from txnsentinel import ledgercheck, streamguard

START = datetime(2026, 3, 2, 9, 0)


def _account_stream(seed=0, n=40, account="A1", mean=100.0):
    """Ordinary purchases: one every 6 hours at four merchants, amounts ~ N(mean, 0.15 mean)."""
    rng = random.Random(seed)
    return [{"timestamp": START + timedelta(hours=6 * i), "account_id": account,
             "amount": round(rng.gauss(mean, 0.15 * mean), 2),
             "merchant": f"shop-{rng.randrange(4)}"} for i in range(n)]


def test_robust_z_and_its_fallbacks():
    z, med, mad = robust_z([10, 11, 12, 13, 14], 20)
    assert med == 12 and mad == 1 and z == pytest.approx(0.6745 * 8)
    # MAD is zero but values vary: mean absolute deviation is used instead
    assert robust_z([5, 5, 5, 5, 9], 9)[0] == pytest.approx(4 / (1.253314 * 0.8))
    # identical history: deviation measured against 10% of the value
    assert robust_z([9.99] * 10, 9.99)[0] == 0
    assert robust_z([10.0] * 10, 15.0)[0] == pytest.approx(5.0)


def test_ordinary_stream_is_quiet_and_large_amount_is_flagged():
    txns = _account_stream(seed=1)
    assert scan(txns) == []
    spike = {"timestamp": txns[-1]["timestamp"] + timedelta(hours=2), "account_id": "A1",
             "amount": 900.0, "merchant": "shop-0"}
    alerts = scan(txns + [spike])
    assert len(alerts) == 1 and alerts[0]["rules"] == ["amount"]
    assert alerts[0]["score"] > 5 and "robust z" in alerts[0]["reasons"][0]


def test_velocity_and_new_merchant_rules():
    txns = _account_stream(seed=2, n=20)
    t0 = txns[-1]["timestamp"] + timedelta(days=1)
    burst = [{"timestamp": t0 + timedelta(minutes=4 * k), "account_id": "A1", "amount": 5.0,
              "merchant": "giftcards"} for k in range(12)]
    alerts = scan(txns + burst, Config(velocity_count=10, velocity_minutes=60))
    assert [a["rules"] for a in alerts] == [["velocity"]] * 3
    assert "12 transactions within 60 minutes" in alerts[-1]["reasons"][0]

    guard = StreamGuard(Config(z_threshold=100))  # isolate the merchant rule
    scan(_account_stream(seed=3, n=20), guard=guard)
    later = START + timedelta(days=30)
    known = guard.process({"timestamp": later, "account_id": "A1", "amount": 350.0,
                           "merchant": "shop-1"})
    fresh = guard.process({"timestamp": later, "account_id": "A1", "amount": 350.0,
                           "merchant": "jeweller"})
    assert known is None
    assert fresh["rules"] == ["new_merchant"] and "first transaction at jeweller" in fresh["reasons"][0]


def test_saved_state_continues_the_stream_exactly():
    rng = random.Random(4)
    txns = sorted((t for a in range(5) for t in _account_stream(seed=a, account=f"A{a}")),
                  key=lambda t: t["timestamp"])
    for k in rng.sample(range(100, len(txns)), 4):
        txns[k] = dict(txns[k], amount=txns[k]["amount"] * 9)
    whole = scan(txns)
    first = StreamGuard()
    part1 = scan(txns[:90], guard=first)
    state = json.loads(json.dumps(first.to_state()))  # through JSON, as on disk
    second = StreamGuard(state=state)
    part2 = scan(txns[90:], guard=second)
    assert len(whole) >= 4 and part1 + part2 == whole
    assert second.transactions == len(txns)


def test_streamguard_cli_with_state_file_and_bad_input(capsys):
    folder = tempfile.mkdtemp()
    path, state = os.path.join(folder, "s.csv"), os.path.join(folder, "state.json")
    txns = _account_stream(seed=5, n=30)
    txns.append({"timestamp": txns[-1]["timestamp"] + timedelta(hours=1), "account_id": "A1",
                 "amount": 2000.0, "merchant": "shop-2"})
    with open(path, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["timestamp", "account_id", "amount", "merchant", "channel"])
        for t in txns:
            out.writerow([t["timestamp"].isoformat(), t["account_id"], t["amount"], t["merchant"], "pos"])
    assert streamguard.main([path, "--state", state, "--json", "--fail-on-alert"]) == 1
    alert = json.loads(capsys.readouterr().out.strip())
    assert alert["amount"] == 2000.0 and alert["extra"] == {"channel": "pos"}
    assert json.load(open(state, encoding="utf-8"))["transactions"] == 31
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("timestamp,account_id,amount\n2026-01-01T10:00,A1,5\n")
    assert streamguard.main([path]) == 2
    assert "missing required columns" in capsys.readouterr().err


def test_benford_conformity_bands():
    rng = random.Random(6)
    assert first_digit(0.0042) == 4 and first_digit(-987.0) == 9 and first_digit(1000) == 1
    good = benford_test([10 ** rng.uniform(1, 5) for _ in range(5000)])
    assert good["conformity"] == "close conformity" and good["p_value"] > 0.01
    flat = benford_test([rng.uniform(10, 99.99) for _ in range(5000)])
    assert flat["conformity"] == "nonconformity" and flat["p_value"] < 1e-6
    assert flat["mad"] > 0.015 and sum(flat["counts"]) == 5000


def _entry(eid, day, amount, vendor="Apex", invoice="", clock="10:00", who="a", approver="b"):
    return {"entry_id": eid, "date": day, "time": time.fromisoformat(clock), "vendor": vendor,
            "invoice_no": invoice, "amount": amount, "entered_by": who, "approved_by": approver}


def test_ledger_checks_find_each_injected_problem():
    mon = date(2026, 3, 2)
    rng = random.Random(7)
    entries = [_entry(f"N{i}", mon + timedelta(days=7 * (i // 5) + i % 5),
                      round(10 ** rng.uniform(1, 5), 2), vendor=f"V{i % 9}", invoice=f"I{i}")
               for i in range(400)]
    entries += [
        _entry("D1", mon + timedelta(days=3), entries[0]["amount"], vendor="V0", invoice="X1"),
        _entry("D2", mon + timedelta(days=60), entries[1]["amount"], vendor=" v1 ", invoice="i1"),
        _entry("R1", mon, 25000.0, vendor="Q"),
        _entry("W1", mon + timedelta(days=5), 123.45, vendor="Q"),
        _entry("H1", mon, 321.09, vendor="Q", clock="22:15"),
        _entry("S1", mon, 456.78, vendor="Q", who="Kim", approver="kim"),
    ]
    columns = ["entry_id", "date", "time", "vendor", "invoice_no", "amount", "entered_by", "approved_by"]
    report = run_checks(entries, columns)
    flagged = {c["name"]: [f["entry_id"] for f in c["findings"]] for c in report["checks"]}
    assert flagged == {"duplicate_amount": ["D1"], "duplicate_invoice": ["D2"],
                       "round_amount": ["R1"], "weekend": ["W1"], "after_hours": ["H1"],
                       "self_approval": ["S1"]}
    assert duplicate_amounts(entries, days=2) == [] and len(duplicate_invoices(entries)) == 1
    skipped = run_checks(entries, ["entry_id", "date", "time", "amount", "vendor"])
    assert {c["name"]: c["skipped"] for c in skipped["checks"]}["self_approval"] \
        == "missing column(s): approved_by, entered_by"


def test_ledgercheck_cli_exit_codes(capsys):
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "ledger.csv")
    rows = ["entry_id,date,time,vendor,invoice_no,amount,entered_by,approved_by"]
    rng = random.Random(8)
    for i in range(1000):
        rows.append(f"E{i},2026-03-0{2 + i % 5},11:00,V{i % 7},I{i},"
                    f"{10 ** rng.uniform(1, 5):.2f},clerk,manager")
    clean = "\n".join(rows) + "\n"
    open(path, "w", encoding="utf-8").write(clean)
    assert ledgercheck.main([path, "--fail-on-findings", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["entries"] == 1000 and report["flagged_entries"] == 0
    open(path, "w", encoding="utf-8").write(clean + "E999,2026-03-07,11:00,V1,Z,5000.00,ana,ana\n")
    assert ledgercheck.main([path, "--fail-on-findings"]) == 1
    out = capsys.readouterr().out
    assert "entered and approved by ana" in out and "posted on a Saturday" in out
    open(path, "w", encoding="utf-8").write(clean + "E1000,not-a-date,11:00,V1,Z,5.00,a,b\n")
    assert ledgercheck.main([path]) == 2
    assert "line 1002" in capsys.readouterr().err
