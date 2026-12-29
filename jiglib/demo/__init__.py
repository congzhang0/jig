"""Exercise the standalone check engine on two prepared reports, never a live wish."""

import json
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from ..checks import report, run_checks
from ..project import PRESERVED, delivery_brief, project_hashes, scope_id


def prepare(root: Path) -> None:
    assets = files(__package__)
    j = root / ".jig"
    (j / "checks").mkdir(parents=True)
    (root / "orders.csv").write_bytes(assets.joinpath("orders.csv").read_bytes())
    (j / "checks/revenue.py").write_bytes(assets.joinpath("revenue.py").read_bytes())
    (j / "kind").write_text("data", encoding="utf-8")
    (j / "brief.json").write_text(json.dumps({
        "kind": "data", "outcome": "Reconcile orders.csv",
        "requirements": ["Count each paid or refunded order once. Keep orders.csv unchanged."],
        "deliverables": ["report.md"], "preserve_files": ["orders.csv"],
    }), encoding="utf-8")
    brief, error = delivery_brief(root)
    if error:
        raise ValueError(error)
    (j / PRESERVED).write_text(json.dumps({
        "scope": scope_id(root, brief), "sha256": project_hashes(root),
    }), encoding="utf-8")


def demo() -> int:
    print("jig | Offline demo: made-up data, a planted mistake, real checks. No AI calls.")
    with TemporaryDirectory(prefix="jig-demo-") as folder:
        root = Path(folder).resolve()
        prepare(root)
        wrong, correct = "Net revenue: $6,030.75", "Net revenue: $5,430.75"
        for label, text, expected_revenue in (
            ("1/2  Count ORD-1004 twice (+$600.00)", wrong, (False, f"Expected {correct!r}, got {wrong!r}")),
            ("2/2  Count each order once", correct, (True, "")),
        ):
            print(f"\n{label}\n     report.md: {text}")
            (root / "report.md").write_text(text + "\n", encoding="utf-8")
            results = run_checks(root)
            print(report(results, brief=False))
            if results != {"revenue": expected_revenue, "_deliverables": (True, ""), "_preserved": (True, "")}:
                print("Demo failed: unexpected check results.")
                return 1
    print("\nThe check rejected the planted $600.00 overcount. orders.csv stayed unchanged (SHA-256).")
    print("This shows the check engine only, not an agent run or a review. Next: jig --doctor")
    return 0
