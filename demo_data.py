"""Synthetic data provider for DEMO_MODE.

Generates deterministic fake accounts, income operations and a FOP config so the
dashboard renders fully without a real FinMap API key. All data here is invented —
there is no real business, person, or account behind any of it.

Enable with DEMO_MODE=1 (see README).
"""

import hashlib
import random
from datetime import date, datetime, timedelta

from finmap_client import Account, Operation

_HARD_LIMIT = 7_211_598.0  # matches thresholds["2026"]["hard"]

# name, group, bank labels, target % of hard limit, inactive, exclude, exclude_years
DEMO_FOPS = [
    ("Cash",   "F2", ["Cash"],          0.00, False, True,  []),
    ("Doe",    "F2", ["Alpha", "USD"],  1.12, False, False, []),   # exceeded (red)
    ("Smith",  "F3", ["Alpha", "Card"], 0.88, False, False, []),   # near limit (orange, bold)
    ("Wilson", "F2", ["Beta"],          0.61, False, False, []),
    ("Taylor", "F2", ["Alpha"],         0.45, False, False, []),
    ("Clark",  "F3", ["Beta", "USD"],   0.30, False, False, []),
    ("Adams",  "F2", ["Alpha"],         0.18, False, False, []),
    ("Nolan",  "F2", ["Beta"],          0.50, False, False, [2026]),  # excluded this year
    ("Brown",  "F2", ["Alpha"],         0.35, True,  False, []),   # inactive
    ("Foster", "F2", ["Beta"],          0.22, True,  False, []),   # inactive
]

_CATEGORIES = ["Marketplace payout", "Card acquiring", "Bank transfer",
               "Wholesale order", "Subscription", "Refund", None]
_CAT_WEIGHTS = [30, 22, 18, 15, 8, 4, 3]


def _acc_id(name: str, i: int) -> str:
    """Deterministic 24-hex id (Mongo-style), stable across runs."""
    return hashlib.sha256(f"{name}:{i}".encode()).hexdigest()[:24]


def _fop_accounts(name: str, banks: list[str]):
    for i, bank in enumerate(banks):
        yield _acc_id(name, i), f"{name} - {bank}", ("USD" if bank == "USD" else "UAH")


def get_demo_fop_config() -> dict:
    fops = []
    for name, group, banks, _pct, inactive, exclude, exclude_years in DEMO_FOPS:
        entry = {
            "name": name,
            "group": group,
            "account_ids": [aid for aid, _lbl, _cur in _fop_accounts(name, banks)],
        }
        if exclude:
            entry["exclude"] = True
        if inactive:
            entry["inactive"] = True
        if exclude_years:
            entry["exclude_years"] = exclude_years
        fops.append(entry)
    return {
        "thresholds": {
            "2025": {"hard": 6672000.0, "soft": 6500000.0},
            "2026": {"hard": 7211598.0, "soft": 6500000.0},
        },
        "fops": fops,
    }


def get_demo_accounts() -> list[Account]:
    accounts = []
    for name, _group, banks, _pct, _inactive, exclude, _ey in DEMO_FOPS:
        for aid, label, cur in _fop_accounts(name, banks):
            rnd = random.Random(aid)
            bal = 0.0 if exclude else rnd.uniform(20_000, 400_000) * (0.2 if cur == "USD" else 1.0)
            accounts.append(Account(id=aid, label=label, currency_id=cur, balance=round(bal, 2)))
    return accounts


def get_demo_operations(account_ids, year: int) -> list[Operation]:
    account_ids = set(account_ids)
    ops: list[Operation] = []
    start = date(year, 1, 1)
    today = datetime.now().date()
    days_elapsed = max((today - start).days + 1, 1)

    for name, _group, banks, pct, _inactive, exclude, exclude_years in DEMO_FOPS:
        if exclude or year in exclude_years:
            continue
        target = _HARD_LIMIT * pct
        uah_accounts = [aid for aid, _lbl, cur in _fop_accounts(name, banks)
                        if cur == "UAH" and aid in account_ids]
        if not uah_accounts or target <= 0:
            continue

        rnd = random.Random(name)
        n_tx = max(int(days_elapsed / 2.2), 12)
        weights = [rnd.random() ** 1.5 for _ in range(n_tx)]
        scale = target / sum(weights)
        for w in weights:
            day_offset = rnd.randint(0, days_elapsed - 1)
            op_dt = datetime.combine(start + timedelta(days=day_offset), datetime.min.time()) \
                + timedelta(hours=rnd.randint(8, 20), minutes=rnd.randint(0, 59))
            cat = rnd.choices(_CATEGORIES, weights=_CAT_WEIGHTS, k=1)[0]
            val = round(w * scale, 2)
            if cat == "Refund":
                val = round(val * 0.15, 2)  # refunds are small positive income entries
            ops.append(Operation(
                id=_acc_id(name, rnd.randint(0, 10 ** 6)),
                date=op_dt,
                sum=val,
                type="income",
                account_id=rnd.choice(uah_accounts),
                category_name=cat,
            ))
    return ops
