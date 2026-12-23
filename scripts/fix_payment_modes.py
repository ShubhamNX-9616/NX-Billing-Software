"""
Re-derive every bill's payment_mode_type from the payments it actually holds.

The label used to be whatever the form's tab said when the bill was saved, so
after an edit or a later dues payment it could disagree with the rows in
bill_payments (a UPI bill still labelled Cash). The app now derives it
(services.billing.derive_payment_mode); this fixes the bills saved before that.

Usage (from the project root):
    python scripts/fix_payment_modes.py            # dry run: lists what would change
    python scripts/fix_payment_modes.py --apply    # does it (take a backup first)

A bill with money received but no payment rows to read it from keeps its label.
Only `bills` is touched; institution bills have their own flow.
"""
import argparse
import os
import sqlite3
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from services.billing import derive_payment_mode  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--billing", default=os.path.join(ROOT, "billing.db"))
    ap.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    args = ap.parse_args()

    db = sqlite3.connect(args.billing)
    db.row_factory = sqlite3.Row
    pays = {}
    for r in db.execute("SELECT bill_id, payment_method, amount FROM bill_payments ORDER BY id"):
        pays.setdefault(r["bill_id"], []).append(r)

    changes, kept = [], []
    for b in db.execute("SELECT id, bill_number, payment_mode_type, advance_paid FROM bills"):
        rows = pays.get(b["id"], [])
        new = derive_payment_mode(rows, b["advance_paid"] or 0, b["payment_mode_type"])
        if new != b["payment_mode_type"]:
            changes.append((b["id"], b["bill_number"], b["payment_mode_type"], new))
        if (b["advance_paid"] or 0) > 0 and not any((r["amount"] or 0) > 0 for r in rows):
            kept.append(b["bill_number"])

    for (old, new), n in sorted(Counter((c[2], c[3]) for c in changes).items()):
        print(f"{n:4d}  {old} -> {new}")
    print(f"{len(changes)} bill(s) to change.")
    if kept:
        print(f"{len(kept)} bill(s) have money received but no payment rows; left as is: {kept}")

    if args.apply and changes:
        with db:
            db.executemany("UPDATE bills SET payment_mode_type = ? WHERE id = ?",
                           [(new, i) for i, _, _, new in changes])
        print("Applied.")
    elif changes:
        print("Dry run: nothing written. Re-run with --apply.")
    db.close()


if __name__ == "__main__":
    main()
