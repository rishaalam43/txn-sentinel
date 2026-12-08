"""txn-sentinel: streaming transaction anomaly detection and accounting-ledger integrity checks."""
from .ledgercheck import (after_hours_postings, benford_test, duplicate_amounts,
                          duplicate_invoices, first_digit, read_ledger, round_amounts,
                          run_checks, self_approvals, weekend_postings)
from .streamguard import Config, StreamGuard, read_transactions, robust_z, scan

__version__ = "0.1.0"
__all__ = ["after_hours_postings", "benford_test", "duplicate_amounts", "duplicate_invoices",
           "first_digit", "read_ledger", "round_amounts", "run_checks", "self_approvals",
           "weekend_postings", "Config", "StreamGuard", "read_transactions", "robust_z", "scan"]
