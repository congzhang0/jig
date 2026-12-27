"""Independent check copied to the demo project's .jig/checks/ directory."""

import csv
from decimal import Decimal
from pathlib import Path


def check():
    seen = set()
    total = Decimal(0)
    with open("orders.csv", encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            if row["status"].strip() not in ("paid", "refund") or row["order_id"] in seen:
                continue
            seen.add(row["order_id"])
            total += Decimal(row["amount_usd"])

    expected = f"Net revenue: ${total:,.2f}"
    actual = Path("report.md").read_text(encoding="utf-8").strip()
    if actual != expected:
        raise SystemExit(f"Expected {expected!r}, got {actual!r}")


if __name__ == "__main__":
    check()
