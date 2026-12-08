"""streamguard - streaming anomaly detection for account transactions.

Reads transactions in time order (CSV from a file or stdin, one row at a time)
and keeps a small amount of state per account. Each transaction is compared
with that account's own recent history before it is added to it:

* amount: robust z-score against the median and MAD of the last N amounts
  (the modified z-score of Iglewicz and Hoaglin, 0.6745 * (x - median) / MAD);
* velocity: number of transactions inside a sliding time window;
* new merchant: first transaction at a merchant with an amount well above the
  account's usual (median) amount.

One alert is emitted per flagged transaction, with a score and readable
reasons. State can be saved to JSON and loaded again, so a stream can continue
across runs.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Deque, Dict, Iterable, Iterator, List, Optional, Sequence, Set, TextIO, Tuple

REQUIRED = ("timestamp", "account_id", "amount", "merchant")
STATE_VERSION = 1


@dataclass
class Config:
    """Thresholds for the three rules. All are per account."""
    window: int = 30                  # amounts kept for the median / MAD
    min_history: int = 10             # transactions needed before amount rules apply
    z_threshold: float = 3.5          # robust z at or above this is flagged
    velocity_count: int = 10          # this many transactions ...
    velocity_minutes: float = 60.0    # ... inside this many minutes is flagged
    new_merchant_factor: float = 3.0  # first visit with amount >= factor * median
    log_amounts: bool = False         # score log(1 + amount) instead of amount

    def validate(self) -> None:
        if self.window < 3:
            raise ValueError("window must be at least 3")
        if not 2 <= self.min_history <= self.window:
            raise ValueError("min_history must be between 2 and window")
        if self.z_threshold <= 0 or self.new_merchant_factor <= 0:
            raise ValueError("z_threshold and new_merchant_factor must be positive")
        if self.velocity_count < 2 or self.velocity_minutes <= 0:
            raise ValueError("velocity_count must be >= 2 and velocity_minutes > 0")


@dataclass
class AccountState:
    amounts: Deque[float]
    times: Deque[datetime] = field(default_factory=deque)
    merchants: Set[str] = field(default_factory=set)
    count: int = 0


def parse_timestamp(text: str) -> datetime:
    """ISO 8601 timestamp; values with a UTC offset are converted to naive UTC."""
    value = text.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
    return stamp


def robust_z(history: Sequence[float], value: float) -> Tuple[float, float, float]:
    """Modified z-score of ``value`` against ``history``: (z, median, MAD).

    If the MAD is zero the mean absolute deviation is used (scaled by 1.2533);
    if every value is identical, deviations are measured against 10% of it.
    """
    if not history:
        raise ValueError("history must be non-empty")
    med = median(history)
    deviations = [abs(h - med) for h in history]
    mad = median(deviations)
    if mad > 0:
        return 0.6745 * (value - med) / mad, med, mad
    mean_ad = sum(deviations) / len(deviations)
    if mean_ad > 0:
        return (value - med) / (1.253314 * mean_ad), med, mad
    return (value - med) / max(abs(med) * 0.1, 1e-9), med, mad


class StreamGuard:
    """Per-account streaming detector. Feed transactions with ``process``."""

    def __init__(self, config: Optional[Config] = None, state: Optional[Dict] = None):
        self.config = config or Config()
        self.config.validate()
        self.accounts: Dict[str, AccountState] = {}
        self.transactions = 0
        self.alerts = 0
        if state:
            self._load(state)

    def _new_account(self) -> AccountState:
        return AccountState(amounts=deque(maxlen=self.config.window))

    def _scale(self, amounts: Iterable[float]) -> List[float]:
        if self.config.log_amounts:
            return [math.log1p(max(a, 0.0)) for a in amounts]
        return list(amounts)

    def process(self, txn: Dict) -> Optional[Dict]:
        """Score one transaction, update state, and return an alert or None.

        ``txn`` needs timestamp (datetime), account_id, amount (float), merchant;
        an optional ``extra`` dict is copied into the alert.
        """
        cfg = self.config
        stamp, amount, merchant = txn["timestamp"], txn["amount"], txn["merchant"]
        acc = self.accounts.setdefault(txn["account_id"], self._new_account())
        rules: List[str] = []
        reasons: List[str] = []
        scores: List[float] = []

        cutoff = stamp - timedelta(minutes=cfg.velocity_minutes)
        while acc.times and acc.times[0] < cutoff:
            acc.times.popleft()
        recent = len(acc.times) + 1
        if recent >= cfg.velocity_count:
            rules.append("velocity")
            reasons.append(f"{recent} transactions within {cfg.velocity_minutes:g} minutes "
                           f"(limit {cfg.velocity_count})")
            scores.append(recent / cfg.velocity_count)

        if len(acc.amounts) >= cfg.min_history:
            usual = median(acc.amounts)
            z, _, _ = robust_z(self._scale(acc.amounts), self._scale([amount])[0])
            if z >= cfg.z_threshold:
                rules.append("amount")
                reasons.append(f"amount {amount:.2f} is {z:.1f} robust z above the median "
                               f"{usual:.2f} of the last {len(acc.amounts)} transactions")
                scores.append(z / cfg.z_threshold)
            if merchant not in acc.merchants and usual > 0:
                ratio = amount / usual
                if ratio >= cfg.new_merchant_factor:
                    rules.append("new_merchant")
                    reasons.append(f"first transaction at {merchant}, {ratio:.1f}x the usual "
                                   f"amount {usual:.2f}")
                    scores.append(ratio / cfg.new_merchant_factor)

        acc.amounts.append(amount)
        acc.times.append(stamp)
        acc.merchants.add(merchant)
        acc.count += 1
        self.transactions += 1
        if not rules:
            return None
        self.alerts += 1
        return {"timestamp": stamp.isoformat(), "account_id": txn["account_id"],
                "amount": amount, "merchant": merchant, "score": round(max(scores), 2),
                "rules": rules, "reasons": reasons, "extra": txn.get("extra", {})}

    def to_state(self) -> Dict:
        """JSON-serialisable snapshot of all per-account state."""
        accounts = {}
        for name, acc in self.accounts.items():
            accounts[name] = {"amounts": list(acc.amounts),
                              "times": [t.isoformat() for t in acc.times],
                              "merchants": sorted(acc.merchants), "count": acc.count}
        return {"version": STATE_VERSION, "transactions": self.transactions,
                "alerts": self.alerts, "accounts": accounts}

    def _load(self, state: Dict) -> None:
        if state.get("version") != STATE_VERSION:
            raise ValueError(f"unsupported state version: {state.get('version')!r}")
        self.transactions = int(state.get("transactions", 0))
        self.alerts = int(state.get("alerts", 0))
        for name, data in state.get("accounts", {}).items():
            acc = self._new_account()
            acc.amounts.extend(float(a) for a in data["amounts"])
            acc.times.extend(parse_timestamp(t) for t in data["times"])
            acc.merchants.update(data["merchants"])
            acc.count = int(data["count"])
            self.accounts[name] = acc


def read_transactions(fh: TextIO) -> Iterator[Dict]:
    """Yield parsed transactions from a CSV stream, one row at a time."""
    reader = csv.DictReader(fh)
    missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"missing required columns: {missing}")
    extras = [c for c in reader.fieldnames or [] if c not in REQUIRED]
    for line, row in enumerate(reader, start=2):
        try:
            stamp = parse_timestamp(row["timestamp"] or "")
            amount = float((row["amount"] or "").replace(",", ""))
        except ValueError as exc:
            raise ValueError(f"line {line}: {exc}") from None
        account, merchant = (row["account_id"] or "").strip(), (row["merchant"] or "").strip()
        if not account or not merchant:
            raise ValueError(f"line {line}: account_id and merchant must not be empty")
        yield {"timestamp": stamp, "account_id": account, "amount": amount,
               "merchant": merchant, "extra": {c: row[c] for c in extras}}


def scan(transactions: Iterable[Dict], config: Optional[Config] = None,
         guard: Optional[StreamGuard] = None) -> List[Dict]:
    """Run every transaction through a detector and return the alerts."""
    guard = guard or StreamGuard(config)
    return [a for a in (guard.process(t) for t in transactions) if a is not None]


def format_alert(alert: Dict) -> str:
    return (f"{alert['timestamp']}  {alert['account_id']}  {alert['amount']:>10.2f}  "
            f"{alert['merchant']}  score={alert['score']:.2f}  " + "; ".join(alert["reasons"]))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="streamguard", description=__doc__.split("\n\n")[0])
    p.add_argument("input", nargs="?", default="-", help="CSV file, or - for stdin (default)")
    p.add_argument("--window", type=int, default=Config.window)
    p.add_argument("--min-history", type=int, default=Config.min_history)
    p.add_argument("--z", type=float, default=Config.z_threshold, help="robust z threshold")
    p.add_argument("--velocity-count", type=int, default=Config.velocity_count)
    p.add_argument("--velocity-minutes", type=float, default=Config.velocity_minutes)
    p.add_argument("--new-merchant-factor", type=float, default=Config.new_merchant_factor)
    p.add_argument("--log-amounts", action="store_true", help="score log(1 + amount)")
    p.add_argument("--state", help="JSON state file: loaded if present, saved at the end")
    p.add_argument("--json", action="store_true", help="one JSON object per alert")
    p.add_argument("--fail-on-alert", action="store_true",
                   help="exit with status 1 when any transaction is flagged")
    args = p.parse_args(argv)
    config = Config(args.window, args.min_history, args.z, args.velocity_count,
                    args.velocity_minutes, args.new_merchant_factor, args.log_amounts)
    try:
        state = None
        if args.state and os.path.exists(args.state):
            with open(args.state, encoding="utf-8") as fh:
                state = json.load(fh)
        guard = StreamGuard(config, state)
        start_tx, start_alerts = guard.transactions, guard.alerts
        fh = sys.stdin if args.input == "-" else open(args.input, newline="", encoding="utf-8-sig")
        try:
            for txn in read_transactions(fh):
                alert = guard.process(txn)
                if alert:
                    print(json.dumps(alert) if args.json else format_alert(alert), flush=True)
        finally:
            if fh is not sys.stdin:
                fh.close()
        if args.state:
            tmp = args.state + ".tmp"
            with open(tmp, "w", encoding="utf-8") as out:
                json.dump(guard.to_state(), out)
            os.replace(tmp, args.state)
    except (ValueError, OSError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    new_alerts = guard.alerts - start_alerts
    print(f"streamguard: {guard.transactions - start_tx} transactions, {new_alerts} alerts, "
          f"{len(guard.accounts)} accounts in state", file=sys.stderr)
    return 1 if args.fail_on_alert and new_alerts else 0


if __name__ == "__main__":
    raise SystemExit(main())
