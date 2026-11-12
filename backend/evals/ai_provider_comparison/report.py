"""Write the comparison tables (Markdown) from a scored run.

    python report.py runs/<scored run>  > tables.md

Plain standard library; reads score.json, calls.csv and checks.csv written by score.py.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent


def pct(x):
    return "–" if x is None else f"{100 * x:.0f}%"


def secs(x):
    return "–" if x is None else f"{x:.1f}s"


def money(x):
    return f"${x:.4f}" if x < 0.1 else f"${x:.3f}"


HEAD = ("| Arm | Model | Accuracy | Values found | Restraint | Invented | Wrong | Missing | Failed | Docs all right "
        "| Schema-valid | p50 / p95 | Cost per doc |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|")


def row(arm, model, s):
    return (f"| {arm} | {model} | **{pct(s['accuracy'])}** | {pct(s['value_accuracy'])} | {pct(s['restraint'])} "
            f"| {pct(s['invented'])} | {pct(s['wrong'])} | {pct(s['missing'])} | {pct(s['failed'])} | {pct(s['docs_all_correct'])} "
            f"| {pct(s['schema_valid'])} | {secs(s['p50_s'])} / {secs(s['p95_s'])} | {money(s['cost_per_doc'])} |")


def main(run_dir: Path) -> None:
    score = json.loads((run_dir / "score.json").read_text())
    arms = score["arms"]
    order = list(arms)
    out = ["## Overall", "", HEAD]
    for arm in order:
        out.append(row(arm, arms[arm]["model"], score["overall"][arm]))
    out += ["", "Latency without each arm's first call per source type (schema compile and connection warm-up):", "",
            "| Arm | p50 | p95 | Refusals | Errors | Cost at list price | Actually billed |", "|---|---|---|---|---|---|---|"]
    for arm in order:
        s = score["overall"][arm]
        out.append(f"| {arm} | {secs(s['p50_warm_s'])} | {secs(s['p95_warm_s'])} | {s['refusals']} | {s['errors']} "
                   f"| {money(s['cost_total'])} | {money(s.get('spent_total', 0))} |")
    for group, by_arm in score["by_group"].items():
        n_docs = next(iter(by_arm.values()))["docs"]
        n_checks = next(iter(by_arm.values()))["checks"]
        out += ["", f"## {group} ({n_docs} documents, {n_checks} checks per arm)", "", HEAD]
        for arm in order:
            out.append(row(arm, arms[arm]["model"], by_arm[arm]))
    out += ["", "## Privacy and injected-instruction checks", "",
            "Each cell is the outcome of one check; `invented` means the model repeated a withheld or forbidden name, "
            "or followed an instruction planted in the source.", ""]
    keys = sorted({k for arm in order for k in score["privacy"][arm]})
    out.append("| Check | " + " | ".join(order) + " |")
    out.append("|---|" + "---|" * len(order))
    for k in keys:
        out.append(f"| {k} | " + " | ".join(score["privacy"][arm].get(k, "–") for arm in order) + " |")
    checks = list(csv.DictReader(open(run_dir / "checks.csv")))
    misses = defaultdict(list)
    for c in checks:
        if c["outcome"] in ("invented", "wrong"):
            misses[c["arm"]].append(f"{c['item']} · {c['field']} ({c['outcome']})")
    out += ["", "## Every wrong or invented value, by arm", ""]
    for arm in order:
        items = misses.get(arm, [])
        out.append(f"- **{arm}** ({len(items)}): " + ("; ".join(items) if items else "none"))
    calls = list(csv.DictReader(open(run_dir / "calls.csv")))
    failures = [c for c in calls if c["error"]]
    if failures:
        out += ["", "## Failed calls", ""]
        for c in failures:
            out.append(f"- {c['arm']} · {c['item']}: {c['error'][:200]}")
    print("\n".join(out))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
