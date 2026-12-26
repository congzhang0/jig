# 60-Second Quickstart Sandbox

This tiny dataset ([`orders.csv`](orders.csv)) contains four classic traps that single-pass AI agents frequently mishandle or gloss over:

1. **Duplicate order ID**: `ORD-1004` appears twice (`600.00` each) — must be flagged as an exception and counted once.
2. **Trailing whitespace in status**: `ORD-1005` has `"paid "` instead of `"paid"`.
3. **Negative refund row**: `ORD-1007` has `status=refund`, `amount_usd=-120.00` — must reduce net revenue.
4. **Cancelled rows**: `ORD-1003` (`400.00`) and `ORD-1008` (`310.00`) must be excluded from net revenue.

## Run it with jig

Copy this folder to a scratch directory (so the repo stays clean) and launch jig:

```bash
cp -r examples/quickstart /tmp/jig-quickstart

# Fast tryout (1 receipt-verified acceptance review)
jig --root /tmp/jig-quickstart --kind data --reviews 1 \
  "Reconcile orders.csv into report.md with weekly net revenue (deduplicate duplicate order_ids, exclude cancelled rows, include refunds, trim whitespace) and an Exceptions table. Keep orders.csv unchanged."

# Or strict unattended mode (default: 3 consecutive receipt-verified reviews)
jig --root /tmp/jig-quickstart --kind data \
  "Reconcile orders.csv into report.md with weekly net revenue (deduplicate duplicate order_ids, exclude cancelled rows, include refunds, trim whitespace) and an Exceptions table. Keep orders.csv unchanged."
```

Inspect progress or results anytime:

```bash
jig --root /tmp/jig-quickstart --status
jig --root /tmp/jig-quickstart --check
jig --web
```

## Reference ground truth

- **2026-W50 net revenue**: `1200.00 + 850.50 + 600.00` = **`$2,650.50`** (deduplicating `ORD-1004`, excluding cancelled `ORD-1003`)
- **2026-W51 net revenue**: `950.00 + 1420.00 - 120.00 + 530.25` = **`$2,780.25`** (trimming `ORD-1005`, applying refund `ORD-1007`, excluding cancelled `ORD-1008`)
- **Total net revenue**: **`$5,430.75`**
- **Exceptions flagged**: Duplicate `ORD-1004`, whitespace status on `ORD-1005`, refund `ORD-1007`, cancelled `ORD-1003` & `ORD-1008`
- **Source preservation**: `orders.csv` SHA-256 unchanged (`_preserved` passes)
