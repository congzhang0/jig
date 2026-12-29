# Reconciliation sandbox

Run `jig --demo` for an offline example with two prepared reports. To watch a
real agent write a report from scratch, use the same [orders.csv](../../jiglib/demo/orders.csv)
in a fresh directory. Copy only the CSV, not this answer key.

## Live run

With jig and a configured agent CLI on `PATH`, run the following in a POSIX shell:

```sh
jig --doctor
work=$(mktemp -d) && echo "Project: $work" &&
  curl -fsSL https://raw.githubusercontent.com/congzhang0/jig/main/jiglib/demo/orders.csv -o "$work/orders.csv" &&
  jig --root "$work" --kind data --reviews 1 \
    "Reconcile orders.csv into report.md with weekly net revenue (deduplicate order IDs, exclude cancelled rows, include refunds, trim whitespace) and an Exceptions table. Keep orders.csv unchanged."
```

From a local checkout, replace the `curl` command with `cp jiglib/demo/orders.csv "$work/"`.
Omit `--reviews 1` for the default three consecutive acceptance reviews.
Runtime and model cost depend on your agent. Use the printed project path
as `work` if monitoring from another terminal.

```sh
jig --root "$work" --status
jig --root "$work" --check
jig --root "$work" --web
```

## One recorded run

On 2026-12-29 we ran the command above (`--reviews 1`) once with jig 0.1.2,
Claude Code 2.1.358 and Claude Opus 5.6 on Linux:

- **Result:** accepted. The weekly and total figures match the answer below, and `orders.csv` was unchanged.
- **Time:** 67 minutes.
- **Usage:** 186 model requests and about 9.6 million tokens as jig counts them, including cached input. In the maker session, 86% were cache reads.

This is one run of a tiny task, not a benchmark, and there was no comparison with
running the agent alone. It shows that the loop completes, and that it is
expensive for work this small. Your numbers will differ.

## What to look for

1. **Duplicate order ID**: `ORD-1004` appears twice (`600.00` each) — must be flagged as an exception and counted once.
2. **Trailing whitespace in status**: `ORD-1005` has `"paid "` instead of `"paid"`.
3. **Negative refund row**: `ORD-1007` has `status=refund`, `amount_usd=-120.00` — must reduce net revenue.
4. **Cancelled rows**: `ORD-1003` (`400.00`) and `ORD-1008` (`310.00`) must be excluded from net revenue.

## Reference ground truth

- **2026-W50 net revenue**: `1200.00 + 850.50 + 600.00` = **`$2,650.50`** (deduplicating `ORD-1004`, excluding cancelled `ORD-1003`)
- **2026-W51 net revenue**: `950.00 + 1420.00 - 120.00 + 530.25` = **`$2,780.25`** (trimming `ORD-1005`, applying refund `ORD-1007`, excluding cancelled `ORD-1008`)
- **Total net revenue**: **`$5,430.75`**
- **Exceptions flagged**: Duplicate `ORD-1004`, whitespace status on `ORD-1005`, refund `ORD-1007`, cancelled `ORD-1003` & `ORD-1008`
- **Source preservation**: `orders.csv` SHA-256 unchanged (`_preserved` passes)
