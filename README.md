# txn-sentinel

Turn recurring control checks on financial records into automated, repeatable
tests: watch a transaction stream for unusual activity per account, and run
standard integrity tests over general-ledger or accounts-payable extracts.

Two command-line tools and a Python API. No dependencies beyond Python.

| Tool | What it does |
|---|---|
| `streamguard` | Streaming anomaly detection per account: rolling robust z-score of the amount, transaction velocity, and large first-time purchases at a new merchant. State can be saved and resumed |
| `ledgercheck` | Ledger integrity tests: Benford first-digit test (chi-square, MAD with Nigrini's bands), duplicate payments, round amounts, weekend and after-hours postings, self-approval |

## Install

```
pip install git+https://github.com/rishaalam43/txn-sentinel
```

## streamguard

Reads a CSV (file or stdin) with `timestamp, account_id, amount, merchant`
and any extra columns, row by row, in time order. Each transaction is compared
with its own account's history before it is added to that history.

```
streamguard examples/stream.csv --z 6
```

```
2026-03-26T15:37:00  A0127      112.99  grocery-02  score=1.09  amount 112.99 is 6.5 robust z above the median 63.50 of the last 19 transactions
2026-03-27T02:27:00  A0120        7.74  giftcards-01  score=1.00  10 transactions within 60 minutes (limit 10)
2026-03-27T02:30:00  A0120        3.48  giftcards-01  score=1.10  11 transactions within 60 minutes (limit 10)
2026-03-27T02:33:00  A0120        7.51  giftcards-01  score=1.20  12 transactions within 60 minutes (limit 10)
2026-03-27T22:14:00  A0120      430.55  fuel-07  score=9.80  amount 430.55 is 58.8 robust z above the median 7.82 of the last 22 transactions
2026-03-28T17:37:00  A0120      329.55  pharmacy-03  score=6.68  amount 329.55 is 40.1 robust z above the median 7.88 of the last 23 transactions
2026-03-29T14:31:00  A0017      691.59  fuel-08  score=5.62  amount 691.59 is 33.7 robust z above the median 71.89 of the last 14 transactions
2026-03-29T14:44:00  A0088      791.49  utility-06  score=6.07  amount 791.49 is 36.4 robust z above the median 95.49 of the last 17 transactions
2026-03-29T14:46:00  A0153      463.06  restaurant-08  score=5.90  amount 463.06 is 35.4 robust z above the median 62.64 of the last 19 transactions
2026-03-30T20:25:00  A0042      166.43  electronics-99  score=3.58  amount 166.43 is 21.5 robust z above the median 38.55 of the last 18 transactions; first transaction at electronics-99, 4.3x the usual amount 38.55
2026-03-30T20:26:00  A0177       92.80  jewelry-07  score=2.52  amount 92.80 is 15.1 robust z above the median 23.89 of the last 24 transactions; first transaction at jewelry-07, 3.9x the usual amount 23.89
streamguard: 3919 transactions, 11 alerts, 200 accounts in state
```

The example stream is synthetic (3,919 transactions, 200 accounts, 30 days)
with six injected events: three very large amounts at a usual merchant, a burst
of 12 small gift-card purchases in 33 minutes, and two first visits to a new
merchant at about four times the usual amount. All six are flagged above (8
alerts). The two later A0120 alerts are a side effect of the burst, which
filled that account's history with small amounts; the A0127 alert is
ordinary synthetic noise. With the default `--z 3.5` the same file gives 28
alerts, 18 of them on ordinary transactions, because a median and MAD over
10 to 20 transactions are noisy.

- `score` says how far past its threshold the strongest rule is (1.0 at the
  threshold). Thresholds: `--window 30` amounts for the median and MAD,
  `--min-history 10` before amount rules apply, `--z 3.5`,
  `--velocity-count 10` in `--velocity-minutes 60`, `--new-merchant-factor 3`.
  `--log-amounts` scores log(1 + amount), which suits skewed spending.
- `--json` prints one JSON object per alert (extra columns included).
- `--state state.json` loads the per-account state if the file exists and
  saves it at the end, so the next batch continues where this one stopped.
  Splitting the example file in two and running both halves with the same
  state file gave the same 11 alerts as one run.
- `--fail-on-alert` returns exit status 1 if anything was flagged; bad input
  returns 2. A summary line goes to stderr.

## ledgercheck

```
ledgercheck examples/ledger.csv --limit 3 --fail-on-findings
```

```
ledgercheck: 1980 entries, 60 flagged by at least one check

Benford first-digit test (1980 amounts)
digit  observed  expected  count
    1    0.3071    0.3010    608
    2    0.1778    0.1761    352
    3    0.1288    0.1249    255
    4    0.1025    0.0969    203
    5    0.0808    0.0792    160
    6    0.0737    0.0669    146
    7    0.0475    0.0580     94
    8    0.0465    0.0512     92
    9    0.0354    0.0458     70
chi-square 11.89 (df 8, p=0.156), MAD 0.0057: close conformity

check               flagged  description
duplicate_amount          8  same vendor and amount within 7 days
duplicate_invoice         7  same vendor and invoice number
round_amount             15  exact multiples of 1000
weekend                  12  posted on Saturday or Sunday
after_hours              10  posted outside 08:00-18:00
self_approval             8  entered_by equals approved_by

duplicate_amount:
  E00067  2026-01-09  Falcon Systems             59,454.43  same vendor and amount as E00066 (same day)
  E00137  2026-01-16  Harbor Services               393.85  same vendor and amount as E00074 (4 days earlier)
  E00471  2026-02-16  Delta Supplies              2,327.33  same vendor and amount as E00448 (4 days earlier)
  ... and 5 more (--limit 0 lists all)

duplicate_invoice:
  E00570  2026-02-24  Birch Logistics            66,061.74  invoice INV-0500177 already posted as E00291
  E00777  2026-03-13  Ironwood Services              15.76  invoice INV-3400302 already posted as E00316
  E00969  2026-03-31  Granite Systems            13,533.41  invoice INV-2700211 already posted as E00512
  ... and 4 more (--limit 0 lists all)

round_amount:
  E00071  2026-01-09  Delta Services             31,000.00  exact multiple of 1000
  E00087  2026-01-12  Apex Services              12,000.00  exact multiple of 1000
  E00215  2026-01-23  Birch Logistics            27,000.00  exact multiple of 1000
  ... and 12 more (--limit 0 lists all)

weekend:
  E00311  2026-02-01  Apex Supplies                  43.58  posted on a Sunday
  E00312  2026-02-01  Granite Logistics              40.96  posted on a Sunday
  E00393  2026-02-08  Cobalt Supplies             5,698.46  posted on a Sunday
  ... and 9 more (--limit 0 lists all)

after_hours:
  E00199  2026-01-22  Juniper Supplies            1,304.00  posted at 05:56, outside 08:00-18:00
  E00280  2026-01-29  Ironwood Supplies           1,905.48  posted at 05:19, outside 08:00-18:00
  E00392  2026-02-06  Evergreen Supplies         74,411.23  posted at 22:12, outside 08:00-18:00
  ... and 7 more (--limit 0 lists all)

self_approval:
  E00062  2026-01-09  Ironwood Services           3,099.06  entered and approved by clerk.evans
  E00078  2026-01-12  Evergreen Systems           1,787.34  entered and approved by clerk.fox
  E00169  2026-01-20  Juniper Systems                26.14  entered and approved by clerk.evans
  ... and 5 more (--limit 0 lists all)
```

Exit status was 1 because of `--fail-on-findings`. The example ledger is
synthetic: amounts drawn to follow Benford's law, with 15 round amounts, 12
weekend and 10 after-hours postings, 8 self-approvals, 8 duplicate payments
and 7 re-used invoice numbers injected. Each count above matches what was
injected, and the injections are too few to move the first-digit
distribution out of close conformity.

- Required columns: `entry_id`, `date`, `amount`. A check whose columns are
  missing (`vendor`, `invoice_no`, `time`, `entered_by`, `approved_by`) is
  reported as skipped. A time can also come from a `date` cell such as
  `2026-03-02 21:15`.
- Benford: amounts below `--min-amount 10` are left out; MAD below 0.006 is
  close conformity, 0.006 to 0.012 acceptable, 0.012 to 0.015 marginally
  acceptable, above 0.015 nonconformity (Nigrini's first-digit bands).
- Options: `--dup-days 7`, `--round-unit 1000`, `--business-hours 08:00-18:00`,
  `--limit 10` findings listed per check, `--json` for the full report.
- `--fail-on-findings` returns 1 if any entry is flagged or the Benford MAD
  is in the nonconformity band; bad input returns 2.

```python
from datetime import datetime
from txnsentinel import Config, StreamGuard, read_ledger, run_checks

guard = StreamGuard(Config(z_threshold=6))
alert = guard.process({"timestamp": datetime(2026, 3, 2, 9, 30), "account_id": "A1",
                       "amount": 42.0, "merchant": "cafe-01"})  # None: no history yet
state = guard.to_state()  # JSON-serialisable; StreamGuard(state=state) resumes

entries, columns = read_ledger("examples/ledger.csv")
report = run_checks(entries, columns, dup_days=7, round_unit=1000)
print(report["benford"]["conformity"], report["flagged_entries"])  # close conformity 60
```

`examples/make_examples.py` regenerates both example files (seeded).

## Limits

- The rules are simple per-account statistics, not a trained model. On the
  synthetic stream the default `--z 3.5` produced more false alerts than real
  ones; thresholds need tuning on real data, and nothing here has been
  measured on real transactions.
- Amount scoring is one-sided (unusually large amounts only) and needs
  `--min-history` transactions per account; new accounts are scored only by
  the velocity rule.
- Flagged transactions still enter the account's history, so a burst of
  unusual activity can shift the baseline (A0120 above).
- Rows are assumed to arrive in time order; out-of-order rows are processed
  as they come and can distort the velocity count. Timestamps with a UTC
  offset are converted to UTC; naive ones are taken as they are.
- The state file keeps every merchant seen per account, so it grows with the
  number of account-merchant pairs.
- Benford's law only fits amounts that span several orders of magnitude and
  are not capped or assigned (fixed fees, price lists). A nonconforming
  result is a reason to look, not evidence of fraud. The chi-square test
  becomes very sensitive on large ledgers, which is why MAD is also reported.
- Duplicate checks need exact amounts and normalised (case and whitespace)
  vendor names and invoice numbers; they do not catch `INV-1001` against
  `INV1001` or vendors entered under two names.
- Weekend and business-hours checks use the timestamps as recorded, with no
  time zones or public holidays.

## Research context

This repository turns recurring control checks on financial records into
automated, repeatable tests. Alam and Akter (2023) found that cybersecurity
framework implementation was the strongest predictor of financial data
protection, and identified employee training, vendor security assessment,
and access-log review as the weakest-rated controls.

- Alam, R., & Akter, M. S. (2023). Cloud-based accounting systems and
  cybersecurity frameworks for financial data protection in emerging
  economies: A meta-analysis. *International Journal of Business and
  Economics Insights, 3*(4), 26–64. https://doi.org/10.63125/zb0h3n85
- Alam, R. (2026). A comparative study of machine learning models for
  predictive business analytics in digital commerce (2018–2026). *American
  Journal of Advanced Technology and Engineering Solutions, 6*(1), 545–582.
  https://doi.org/10.63125/2hj6p796

Sibling repositories: [fraud-ensemble](https://github.com/rishaalam43/fraud-ensemble)
(model-based scoring) and [cloud-finguard](https://github.com/rishaalam43/cloud-finguard)
(access-log review).

## Development

```
pip install -e . pytest
pytest
```

MIT License.
