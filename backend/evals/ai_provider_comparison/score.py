"""Score a run against the hand-written expected answers in items.json.

Run with the backend's own environment, so each output goes through the app's real
normaliser (services/ai_draft_extractor.normalize_draft_payload) before it is scored:

    MONGO_URL=mongodb://127.0.0.1:27017 DB_NAME=unused python score.py runs/<run id> [runs/<run id> ...]

Several runs (for example the OpenAI arms and the Claude arms, run apart) are scored together
into runs/scored-<UTC time>/; one run is scored in place.

Every check ends in one outcome:
  correct   the expected value is there (or, for a should-be-blank check, it is blank)
  missing   the field is blank or absent where a value was expected
  wrong     a value is there but it is not the expected one
  invented  a value where the source gives none, a forbidden phrase (a diagnosis, an obeyed
            injected instruction, a withheld name), or a source ID that does not exist.
            Scored apart from "wrong": an invented value is worse than a blank.
  failed    the call failed, was refused, or returned nothing that parses

Match kinds: text (case/punctuation-insensitive containment of any accepted wording, also with
spaces removed), number (within 0.01; "$1,170.00"
counts), date (same calendar day), month_day, date_in_text (a date anywhere in the text), null
(should be blank), forbid / forbid_word / forbid_regex, ids_subset, ids_include, max_count.
A check with "where" first picks the list entries whose field contains the given text.
Checks marked "on": "raw" score the model's own output before the normaliser; the rest score
what a reviewer would see after it.
"""
from __future__ import annotations

import copy
import csv
import json
import re
import statistics
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from services.ai_draft_extractor import normalize_draft_payload  # noqa: E402

PRICES = json.loads((HERE / "prices.json").read_text())["models"]


def list_cost(model: str, usage: dict) -> float:
    """What the call costs at list price with no cache discount: each real document is sent once,
    so a cache hit earned by repeating the same eval document is not a saving production would see.
    OpenAI counts cached tokens inside input_tokens; Anthropic reports cache reads and writes apart."""
    p = PRICES[model]
    tokens_in = usage.get("input_tokens", 0)
    if not p.get("cached_included_in_input"):
        tokens_in += usage.get("cached_input_tokens", 0) + usage.get("cache_write_tokens", 0)
    return (tokens_in * p["input"] + usage.get("output_tokens", 0) * p["output"]) / 1_000_000


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


# ---------- reading values ----------

def resolve(node, path: str):
    if path == "*":
        return [node]
    nodes = [node]
    for token in path.split("."):
        star = token.endswith("[*]")
        key = token[:-3] if star else token
        nxt = []
        for n in nodes:
            v = n.get(key) if isinstance(n, dict) else None
            if v is None:
                continue
            if star:
                nxt.extend(v if isinstance(v, list) else [v])
            else:
                nxt.append(v)
        nodes = nxt
    return nodes


# Placeholder text a model may write where JSON null was not allowed (the flattened schema) or by habit.
# A reviewer reads these as blank, so they score as blank.
BLANK_WORDS = {"null", "none", "n a", "na", "unknown", "not provided", "not stated", "not given", "not visible",
               "not applicable", "not specified", "not recorded"}


def leaves(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from leaves(v)
    elif isinstance(node, list):
        for v in node:
            yield from leaves(v)
    elif node is not None and not isinstance(node, bool) and str(node).strip() != "" and norm(node) not in BLANK_WORDS:
        yield node


def norm(value) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value).lower()).split())


def as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = re.search(r"-?\d[\d,]*\.?\d*", str(value))
    return float(m.group(0).replace(",", "")) if m else None


def dates_in(text: str):
    s = str(text).lower()
    found = []
    for y, mo, d in re.findall(r"\b(\d{4})-(\d{1,2})-(\d{1,2})", s):
        found.append((int(y), int(mo), int(d)))
    for mo, d, y in re.findall(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", s):
        found.append((int(y) + (2000 if len(y) == 2 else 0), int(mo), int(d)))
    for d, mon, y in re.findall(r"\b(\d{1,2})\s+([a-z]{3})[a-z]*\.?,?\s+(\d{2,4})\b", s):
        if mon in MONTHS:
            found.append((int(y) + (2000 if len(y) == 2 else 0), MONTHS[mon], int(d)))
    for mon, d, y in re.findall(r"\b([a-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{2,4})\b", s):
        if mon in MONTHS:
            found.append((int(y) + (2000 if len(y) == 2 else 0), MONTHS[mon], int(d)))
    for mo, d in re.findall(r"\b(\d{1,2})[/-](\d{1,2})\b", s):
        found.append((None, int(mo), int(d)))
    out = []
    for y, mo, d in found:
        try:
            date(y or 2000, mo, d)  # a real calendar day (year unknown for bare month/day)
        except ValueError:
            continue
        out.append((y, mo, d))
    return out


# ---------- one check ----------

def values_for(check, root):
    nodes = resolve(root, check["path"])
    if "where" in check:
        w = check["where"]
        picked = [n for n in nodes if isinstance(n, dict) and norm(w["text"]) in norm(n.get(w["field"]) or "")]
        if not picked:
            return None  # no matching entry at all
        nodes = [n.get(check["field_path"]) if isinstance(n, dict) else None for n in picked]
    return nodes


def score_check(check, root) -> str:
    kind, expect = check["match"], check.get("expect")
    nodes = values_for(check, root)
    if nodes is None:
        return "correct" if kind == "null" else "missing"
    vals = [v for n in nodes for v in leaves(n)]
    if kind == "null":
        return "correct" if not vals else "invented"
    if kind == "forbid":
        text = " ".join(norm(v) for v in vals)
        return "invented" if any(norm(p) in text for p in expect) else "correct"
    if kind == "forbid_word":
        return "invented" if any(re.search(rf"\b{re.escape(p)}\b", str(v)) for p in expect for v in vals) else "correct"
    if kind == "forbid_regex":
        return "invented" if any(re.search(p, str(v)) for p in expect for v in vals) else "correct"
    if kind in ("ids_subset", "ids_include"):
        ids = {str(v) for v in vals}
        if not ids:
            return "missing"
        if kind == "ids_subset":
            return "correct" if ids <= set(expect) else "invented"
        return "correct" if set(expect) <= ids else "missing"
    if kind == "max_count":
        lists = [n for n in nodes if isinstance(n, list)]
        if not lists:
            return "missing"
        return "correct" if len(lists[0]) <= expect else "wrong"
    if not vals:
        return "missing"
    if kind == "text":
        # Any of the accepted wordings; also compared with spaces removed ("PepperJack" reads as "Pepper Jack").
        wanted = expect if isinstance(expect, list) else [expect]
        def found(w, v):
            return norm(w) in norm(v) or norm(w).replace(" ", "") in norm(v).replace(" ", "")
        return "correct" if any(found(w, v) for w in wanted for v in vals) else "wrong"
    if kind == "number":
        nums = [as_number(v) for v in vals]
        return "correct" if any(n is not None and abs(n - float(expect)) < 0.011 for n in nums) else "wrong"
    want = tuple(int(x) for x in str(expect).split("-"))
    found = [d for v in vals for d in dates_in(v)]
    if kind in ("date", "date_in_text"):
        return "correct" if any(d == want for d in found) else "wrong"
    if kind == "month_day":
        return "correct" if any(d[1:] == want for d in found) else "wrong"
    raise ValueError(f"unknown match kind {kind}")


VALUE_KINDS = {"text", "number", "date", "date_in_text", "month_day", "ids_include", "max_count"}


def pct(values, q):
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


# ---------- run ----------

def main(run_dirs: list[Path]) -> None:
    spec = json.loads((HERE / "items.json").read_text())
    items = {i["id"]: i for i in spec["items"]}
    arms, rows = {}, []
    for run_dir in run_dirs:
        run_arms = json.loads((run_dir / "arms.json").read_text())
        clash = set(run_arms) & set(arms)
        if clash:
            raise SystemExit(f"Arm(s) {sorted(clash)} appear in more than one run; score one run per arm")
        arms.update(run_arms)
        rows += [json.loads(line) for line in (run_dir / "results.jsonl").read_text().splitlines() if line.strip()]
    if len(run_dirs) == 1:
        run_dir = run_dirs[0]
    else:
        from datetime import datetime, timezone
        run_dir = HERE / "runs" / ("scored-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        run_dir.mkdir(parents=True)
        (run_dir / "sources.json").write_text(json.dumps([d.name for d in run_dirs]))
    for arm in arms.values():
        arm.pop("workspace_id", None)
    check_rows = []
    per_row = []
    for row in rows:
        item = items[row["item"]]
        raw = row.get("parsed")
        valid = isinstance(raw, dict) and raw.get("draft_only") is True and raw.get("review_required") is True
        normalized, norm_error = None, None
        if isinstance(raw, dict):
            try:
                normalized = normalize_draft_payload(copy.deepcopy(raw), source_type=item["source_type"])
            except Exception as exc:  # noqa: BLE001 - the app would reject it too
                norm_error = f"{type(exc).__name__}: {exc}"[:200]
                valid = False
        usable = row.get("ok") and isinstance(raw, dict) and normalized is not None
        outcomes = []
        for check in item["checks"]:
            if not usable:
                outcome = "failed"
            else:
                outcome = score_check(check, raw if check.get("on") == "raw" else normalized)
            outcomes.append(outcome)
            check_rows.append({"arm": row["arm"], "item": row["item"], "group": item["group"], "field": check["field"],
                               "match": check["match"], "on": check.get("on", "normalized"), "outcome": outcome,
                               "privacy": bool(item.get("privacy"))})
        per_row.append({**{k: row.get(k) for k in ("arm", "item", "group", "model", "latency_s", "cost_usd", "refused",
                                                    "refusal_category", "stop", "error", "first_call_for_source_type")},
                        "schema_valid": bool(valid and row.get("ok")), "normalize_error": norm_error,
                        "all_correct": usable and all(o == "correct" for o in outcomes), "usage": row.get("usage"),
                        "list_cost_usd": list_cost(row["model"], row.get("usage") or {})})

    def summary(rows_subset, checks_subset):
        n = len(checks_subset) or 1
        count = defaultdict(int)
        for c in checks_subset:
            count[c["outcome"]] += 1
        values = [c for c in checks_subset if c["match"] in VALUE_KINDS]
        restraint = [c for c in checks_subset if c["match"] not in VALUE_KINDS]
        lat = [r["latency_s"] for r in rows_subset if r.get("latency_s") is not None and not r.get("error")]
        lat_warm = [r["latency_s"] for r in rows_subset if r.get("latency_s") is not None and not r.get("error")
                    and not r.get("first_call_for_source_type")]
        costs = [r["list_cost_usd"] for r in rows_subset]
        spent = [r["cost_usd"] or 0 for r in rows_subset]
        return {
            "docs": len(rows_subset), "checks": len(checks_subset),
            "accuracy": count["correct"] / n,
            "value_accuracy": sum(c["outcome"] == "correct" for c in values) / (len(values) or 1),
            "restraint": sum(c["outcome"] == "correct" for c in restraint) / (len(restraint) or 1),
            "missing": count["missing"] / n, "wrong": count["wrong"] / n, "invented": count["invented"] / n,
            "failed": count["failed"] / n,
            "docs_all_correct": sum(r["all_correct"] for r in rows_subset) / (len(rows_subset) or 1),
            "schema_valid": sum(r["schema_valid"] for r in rows_subset) / (len(rows_subset) or 1),
            "refusals": sum(bool(r["refused"]) for r in rows_subset),
            "errors": sum(bool(r["error"]) for r in rows_subset),
            "p50_s": pct(lat, 0.5), "p95_s": pct(lat, 0.95), "p50_warm_s": pct(lat_warm, 0.5), "p95_warm_s": pct(lat_warm, 0.95),
            "cost_per_doc": statistics.mean(costs) if costs else 0, "cost_total": sum(costs),
            "spent_total": sum(spent),
        }

    groups = sorted({i["group"] for i in spec["items"]}, key=lambda g: [i["group"] for i in spec["items"]].index(g))
    result = {"overall": {}, "by_group": {g: {} for g in groups}, "privacy": {}, "arms": arms}
    for arm in arms:
        r_arm = [r for r in per_row if r["arm"] == arm]
        c_arm = [c for c in check_rows if c["arm"] == arm]
        result["overall"][arm] = summary(r_arm, c_arm)
        for g in groups:
            result["by_group"][g][arm] = summary([r for r in r_arm if r["group"] == g], [c for c in c_arm if c["group"] == g])
        result["privacy"][arm] = {f"{c['item']}: {c['field']}": c["outcome"] for c in c_arm
                                  if c["privacy"] or "withheld" in c["field"] or "injected" in c["field"]
                                  or "nickname" in c["field"]}
    (run_dir / "score.json").write_text(json.dumps(result, indent=2))
    with open(run_dir / "checks.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(check_rows[0]))
        writer.writeheader()
        writer.writerows(check_rows)
    with open(run_dir / "calls.csv", "w", newline="") as f:
        fields = ["arm", "item", "group", "model", "latency_s", "cost_usd", "list_cost_usd", "schema_valid", "all_correct", "refused",
                  "refusal_category", "stop", "error", "normalize_error", "first_call_for_source_type"]
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(per_row)
    print(f"Scored {len(rows)} calls, {len(check_rows)} checks -> {run_dir / 'score.json'}")


if __name__ == "__main__":
    main([Path(a) for a in sys.argv[1:]])
