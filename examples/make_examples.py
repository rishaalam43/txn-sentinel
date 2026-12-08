"""Regenerate the synthetic example files stream.csv and ledger.csv (seeded).

Run from anywhere:  python examples/make_examples.py
All data are synthetic. Injected anomalies are listed on stdout.
"""
import csv
import os
import random
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
CATEGORIES = ["grocery", "fuel", "pharmacy", "restaurant", "transit", "books", "utility", "cafe"]


def make_stream(rng: random.Random):
    start = datetime(2026, 3, 2)
    merchants = [f"{c}-{i:02d}" for c in CATEGORIES for i in range(1, 9)]
    rows = []
    profiles = {}
    for a in range(1, 201):
        account = f"A{a:04d}"
        mean = 10 ** rng.uniform(1.2, 2.6)
        favourites = rng.sample(merchants, 4)
        profiles[account] = (mean, favourites)
        for _ in range(rng.randint(12, 28)):
            when = start + timedelta(days=rng.randrange(30), minutes=rng.randrange(7 * 60, 23 * 60))
            merchant = rng.choice(merchants) if rng.random() < 0.05 else rng.choice(favourites)
            amount = max(1.0, rng.gauss(mean, 0.2 * mean))
            rows.append([when, account, round(amount, 2), merchant, rng.choice(["pos", "online"])])

    injected = []
    for account in ("A0017", "A0088", "A0153"):          # very large amount at a usual merchant
        mean, favourites = profiles[account]
        when = start + timedelta(days=27, hours=14, minutes=rng.randrange(60))
        rows.append([when, account, round(8 * mean, 2), favourites[0], "pos"])
        injected.append(f"{when}  {account}  large amount at {favourites[0]}")
    burst_start = start + timedelta(days=25, hours=2)    # 12 small online purchases in 33 minutes
    for k in range(12):
        rows.append([burst_start + timedelta(minutes=3 * k), "A0120", round(rng.uniform(2, 9), 2),
                     "giftcards-01", "online"])
    injected.append(f"{burst_start}  A0120  burst of 12 transactions at giftcards-01")
    for account, merchant in (("A0042", "electronics-99"), ("A0177", "jewelry-07")):
        mean, _ = profiles[account]
        when = start + timedelta(days=28, hours=20, minutes=rng.randrange(60))
        rows.append([when, account, round(4 * mean, 2), merchant, "online"])
        injected.append(f"{when}  {account}  first visit to {merchant} with 4x usual amount")

    rows.sort(key=lambda r: r[0])
    with open(os.path.join(HERE, "stream.csv"), "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["timestamp", "account_id", "amount", "merchant", "channel"])
        for when, account, amount, merchant, channel in rows:
            out.writerow([when.isoformat(), account, f"{amount:.2f}", merchant, channel])
    return len(rows), injected


def _weekday(rng: random.Random, start: datetime, days: int) -> datetime:
    while True:
        day = start + timedelta(days=rng.randrange(days))
        if day.weekday() < 5:
            return day


def make_ledger(rng: random.Random):
    start = datetime(2026, 1, 5)
    vendors = [f"{name} {kind}" for name in ("Apex", "Birch", "Cobalt", "Delta", "Evergreen",
                                             "Falcon", "Granite", "Harbor", "Ironwood", "Juniper")
               for kind in ("Supplies", "Logistics", "Services", "Systems")]
    clerks = ["clerk.ahmed", "clerk.baker", "clerk.chen", "clerk.diaz", "clerk.evans", "clerk.fox"]
    managers = ["mgr.grant", "mgr.hughes", "mgr.ito"]
    entries = []
    for i in range(1965):
        day = _weekday(rng, start, 175)
        clock = timedelta(hours=8, minutes=30 + rng.randrange(9 * 60))
        vendor = rng.randrange(len(vendors))
        entries.append({"when": day + clock, "vendor": vendors[vendor],
                        "invoice_no": f"INV-{vendor:02d}{i:05d}",
                        "amount": round(10 ** rng.uniform(1, 5), 2),
                        "entered_by": rng.choice(clerks), "approved_by": rng.choice(managers)})

    picks = rng.sample(range(len(entries)), 45)
    for k in picks[:15]:                                   # round amounts
        entries[k]["amount"] = float(rng.randint(1, 40) * 1000)
    for k in picks[15:27]:                                 # weekend postings
        when = entries[k]["when"]
        entries[k]["when"] = when + timedelta(days=5 - when.weekday() + rng.randrange(2))
    for k in picks[27:37]:                                 # after-hours postings
        when = entries[k]["when"].replace(hour=0, minute=0)
        entries[k]["when"] = when + timedelta(hours=rng.choice([5, 6, 19, 21, 22, 23]),
                                              minutes=rng.randrange(60))
    for k in picks[37:45]:                                 # self-approval
        entries[k]["approved_by"] = entries[k]["entered_by"]
    for k in rng.sample(range(len(entries)), 8):           # duplicate payment, new invoice number
        copy = dict(entries[k])
        copy["when"] = copy["when"] + timedelta(days=rng.randint(1, 5))
        copy["when"] -= timedelta(days=max(0, copy["when"].weekday() - 4))
        copy["invoice_no"] = copy["invoice_no"] + "A"
        entries.append(copy)
    for k in rng.sample(range(len(entries) - 8), 7):       # same invoice re-entered weeks later
        copy = dict(entries[k])
        copy["when"] = copy["when"] + timedelta(days=rng.randint(14, 40))
        copy["when"] -= timedelta(days=max(0, copy["when"].weekday() - 4))
        entries.append(copy)

    entries.sort(key=lambda e: e["when"])
    with open(os.path.join(HERE, "ledger.csv"), "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["entry_id", "date", "time", "vendor", "invoice_no", "amount",
                      "entered_by", "approved_by"])
        for n, e in enumerate(entries, start=1):
            out.writerow([f"E{n:05d}", e["when"].date().isoformat(), e["when"].strftime("%H:%M"),
                          e["vendor"], e["invoice_no"], f"{e['amount']:.2f}",
                          e["entered_by"], e["approved_by"]])
    return len(entries)


if __name__ == "__main__":
    rng = random.Random(2026)
    count, injected = make_stream(rng)
    print(f"stream.csv: {count} transactions; injected:")
    for line in injected:
        print("  " + line)
    print(f"ledger.csv: {make_ledger(rng)} entries; injected 15 round amounts, 12 weekend and "
          "10 after-hours postings, 8 self-approvals, 8 duplicate payments, 7 re-used invoices")
