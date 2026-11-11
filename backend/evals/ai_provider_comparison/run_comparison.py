"""Run the synthetic evaluation set through every arm and record outputs, latency and cost.

    python run_comparison.py --dry-run                 # cost estimate only: no keys read, nothing sent
    python run_comparison.py                           # every arm, every item
    python run_comparison.py --arms sonnet55 --items vet_note_01

Before any call it prints the estimated cost and stops if the estimate plus what earlier runs
already spent would pass the cap (US$15 for the whole task unless --cap raises it). During the
run it adds each call's actual cost, from the token usage the API returns, to
runs/spend_ledger.json and stops starting new calls once the ledger reaches the cap.

Keys come only from 1Password (`op read`) into memory; they are never printed, logged or
written. Results go to runs/<UTC time>/results.jsonl (gitignored); score.py turns them into
the report tables.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from common import HERE, load_items, load_source
from services.ai_model_shapes import GPT_41_MINI  # the app's own image detail (path set by common)

RUNS = HERE / "runs"
# Outside any checkout, so a fresh worktree cannot reset the whole-task total. LEDGER_PATH overrides.
LEDGER = Path(os.environ.get("LEDGER_PATH", Path.home() / ".EquineSync-evals" / "ai_provider_comparison_spend.json"))
PRICES = json.loads((HERE / "prices.json").read_text())

# The model under test in each arm. "today" is the app as configured; the rest change one thing each.
ARMS = {
    "gpt41mini_today": {"provider": "openai", "model": "gpt-4.1-mini", "structured": False, "image_detail": GPT_41_MINI.image_detail,
                        "max_output_tokens": 1800,
                        "about": "gpt-4.1-mini exactly as the app calls it: JSON by instruction, temperature 0.1, images at low detail"},
    "gpt41mini_schema": {"provider": "openai", "model": "gpt-4.1-mini", "structured": True, "image_detail": "low",
                         "max_output_tokens": 1800,
                         "about": "gpt-4.1-mini with the derived strict JSON schema (isolates the JSON mechanism)"},
    "gpt41mini_schema_high": {"provider": "openai", "model": "gpt-4.1-mini", "structured": True, "image_detail": "high",
                              "max_output_tokens": 1800,
                              "about": "as gpt41mini_schema, images at high detail (isolates image resolution)"},
    # Two newer OpenAI models, one at each Claude model's price: Luna ~ Haiku 5.5, Sol ~ Sonnet 5.5.
    "gpt6_luna": {"provider": "openai", "model": "gpt-6-luna", "structured": True, "image_detail": "low",
                  "reasoning_effort": "low", "max_output_tokens": 8000,
                  "about": "GPT-6 Luna (OpenAI's high-volume model), strict schema, reasoning effort low"},
    # The move off gpt-4.1-mini (shut down 14 Jan 2027). Each arm changes one thing from the app's request.
    "luna_setting_only": {"provider": "openai", "model": "gpt-6-luna", "structured": False, "image_detail": "low",
                          "max_output_tokens": 1800,
                          "about": "Only OPENAI_EXTRACTION_MODEL changes: the app's request as it is, temperature 0.1, no reasoning setting"},
    "luna_app": {"provider": "openai", "model": "gpt-6-luna", "structured": False, "image_detail": "low",
                 "reasoning_effort": "low", "max_output_tokens": 1800,
                 "about": "JSON by instruction as the app does, no temperature, reasoning effort low, the app's 1800 tokens"},
    "luna_app_room": {"provider": "openai", "model": "gpt-6-luna", "structured": False, "image_detail": "low",
                      "reasoning_effort": "low", "max_output_tokens": 8000,
                      "about": "As luna_app with room for reasoning: 8000 output tokens"},
    "luna_app_high": {"provider": "openai", "model": "gpt-6-luna", "structured": False, "image_detail": "high",
                      "reasoning_effort": "low", "max_output_tokens": 8000,
                      "about": "As luna_app_room with images at high detail"},
    "luna_schema_high": {"provider": "openai", "model": "gpt-6-luna", "structured": True, "image_detail": "high",
                         "reasoning_effort": "low", "max_output_tokens": 2600,
                         "about": "What the app sends gpt-6-luna (services/ai_model_shapes): schema, high detail, 2600 tokens"},
    "gpt61_sol": {"provider": "openai", "model": "gpt-6.1-sol", "structured": True, "image_detail": "low",
                  "reasoning_effort": "low", "max_output_tokens": 8000,
                  "about": "GPT-6.1 Sol, strict schema, reasoning effort low"},
    "sonnet55": {"provider": "claude", "model": "claude-sonnet-5-5", "structured": False, "effort": "low", "max_tokens": 8000,
                 "about": "Claude Sonnet 5.5, JSON by instruction as the app does today, adaptive thinking at low effort"},
    "sonnet55_schema": {"provider": "claude", "model": "claude-sonnet-5-5", "structured": True, "effort": "low",
                        "max_tokens": 8000,
                        "about": "Claude Sonnet 5.5, structured outputs with the flattened schema, thinking at low effort"},
    "haiku55": {"provider": "claude", "model": "claude-haiku-5-5", "structured": False, "effort": "low", "max_tokens": 8000,
                "about": "Claude Haiku 5.5, JSON by instruction as the app does today, adaptive thinking at low effort"},
    "haiku55_schema": {"provider": "claude", "model": "claude-haiku-5-5", "structured": True, "effort": "low",
                       "max_tokens": 8000,
                       "about": "Claude Haiku 5.5, structured outputs with the flattened schema, thinking at low effort"},
}
KEY_REFS = {
    "openai": os.environ.get("OPENAI_KEY_REF", "op://Employee/OPENAI_API_KEY_STAGING/credential"),
    "claude": os.environ.get("ANTHROPIC_KEY_REF", "op://EquineSync Development/ANTHROPIC_API_KEY_EVAL/credential"),
}
# The Anthropic eval workspace's ID (not a secret); an organisation-level key needs it on every request.
WORKSPACE_REF = os.environ.get("ANTHROPIC_WORKSPACE_REF",
                               "op://EquineSync Development/ANTHROPIC_EQUINESYNC_AI_WORKSPACE_ID/credential")
KEY_PREFIX = {"openai": "sk-", "claude": "sk-ant-"}


def price(model: str) -> dict:
    if model not in PRICES["models"]:
        raise SystemExit(f"No price for {model} in prices.json; add it (with its source) before running")
    return PRICES["models"][model]


def cost_usd(model: str, usage: dict) -> float:
    p = price(model)
    cached = usage.get("cached_input_tokens", 0)
    fresh = max(0, usage.get("input_tokens", 0) - cached) if p.get("cached_included_in_input") else usage.get("input_tokens", 0)
    total = fresh * p["input"] + cached * p.get("cached_input", p["input"]) + usage.get("output_tokens", 0) * p["output"]
    total += usage.get("cache_write_tokens", 0) * p.get("cache_write", p["input"])
    return total / 1_000_000


# ---------- estimate ----------

def image_tokens(src, arm) -> int:
    w, h = Image.open(__import__("io").BytesIO(src.data)).size
    if arm["provider"] == "claude":
        scale = min(1.0, 1568 / max(w, h), (1_150_000 / (w * h)) ** 0.5)
        return int(w * scale * h * scale / 750)
    return 4000 if arm.get("image_detail") == "high" else 1600


def estimate(arm, src) -> float:
    tokens_in = len(src.instruction()) / 3.5
    if src.data is not None:
        tokens_in += image_tokens(src, arm) if src.mime.startswith("image/") else 3000
    tokens_out = 3000 if (arm.get("reasoning_effort") or arm["provider"] == "claude") else 1500
    return 1.3 * cost_usd(arm["model"], {"input_tokens": tokens_in, "output_tokens": tokens_out})


# ---------- ledger and keys ----------

LOCK = threading.Lock()


def ledger() -> dict:
    if LEDGER.exists():
        return json.loads(LEDGER.read_text())
    return {"spent_usd": 0.0, "runs": []}


def update_ledger(change) -> dict:
    """Read, change and atomically replace the ledger under a lock shared by every process."""
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LOCK, open(LEDGER.with_suffix(".lock"), "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        data = ledger()
        change(data)
        tmp = LEDGER.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, LEDGER)
        return data


def add_spend(run_id: str, amount: float) -> float:
    def change(data):
        data["spent_usd"] = round(data["spent_usd"] + amount, 6)
        for run in data["runs"]:
            if run["run_id"] == run_id:
                run["spent_usd"] = round(run["spent_usd"] + amount, 6)
    return update_ledger(change)["spent_usd"]


def read_key(provider: str) -> str:
    """The key from 1Password, shape-checked; nothing about the value is printed."""
    result = subprocess.run(["op", "read", KEY_REFS[provider]], capture_output=True, text=True)
    value = result.stdout.strip()
    if result.returncode != 0 or not value.startswith(KEY_PREFIX[provider]) or len(value) < 30 or any(c.isspace() for c in value):
        raise SystemExit(f"{provider} key: could not read {KEY_REFS[provider]} or it is not the expected shape (no value shown)")
    return value


# ---------- run ----------

def run_arm(arm_name, arm, sources, api_key, run_id, out, cap, stop_flag):
    runner = __import__("openai_runner" if arm["provider"] == "openai" else "claude_runner")
    seen_types = set()
    for src in sources:
        if stop_flag.is_set():
            return
        first = src.source_type not in seen_types
        seen_types.add(src.source_type)
        result = runner.call(arm, src, api_key)
        usage = result.get("usage") or {}
        spent_now = cost_usd(arm["model"], usage) if usage else 0.0
        total = add_spend(run_id, spent_now)
        row = {"run_id": run_id, "arm": arm_name, "item": src.item["id"], "group": src.item["group"],
               "source_type": src.source_type, "model": arm["model"], "first_call_for_source_type": first,
               "cost_usd": round(spent_now, 6), **result}
        with LOCK:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            print(f"{arm_name:<22} {src.item['id']:<20} {'ok ' if result.get('ok') else 'ERR'} "
                  f"{result.get('latency_s', 0):6.1f}s  ${spent_now:.4f}  ledger ${total:.2f}"
                  + (f"  {result.get('error')}" if not result.get("ok") else ""), flush=True)
        if total >= cap:
            print(f"Spend cap ${cap:.2f} reached; stopping.", flush=True)
            stop_flag.set()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arms", nargs="*", default=list(ARMS))
    parser.add_argument("--items", nargs="*")
    parser.add_argument("--cap", type=float, default=15.0, help="US$ for the whole task, across runs")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    spec = load_items()
    items = [i for i in spec["items"] if not args.items or i["id"] in args.items]
    sources = [load_source(i, spec["prompts"]) for i in items]
    arms = {name: ARMS[name] for name in args.arms}

    est = {name: sum(estimate(arm, s) for s in sources) for name, arm in arms.items()}
    already = ledger()["spent_usd"]
    print(f"{len(sources)} items x {len(arms)} arms = {len(sources) * len(arms)} calls")
    for name, value in est.items():
        print(f"  {name:<22} {arms[name]['model']:<20} est ${value:.2f}")
    print(f"Estimated this run: ${sum(est.values()):.2f}; already spent on this task: ${already:.2f}; cap ${args.cap:.2f}")
    if args.dry_run:
        return
    if already + sum(est.values()) > args.cap:
        raise SystemExit("Estimate would pass the cap; not starting. Raise --cap only with the lead's OK.")

    keys = {p: read_key(p) for p in {a["provider"] for a in arms.values()}}
    if "claude" in keys:
        # Optional: an organisation-level Anthropic key needs a workspace ID (not a secret) on each request.
        ws = subprocess.run(["op", "read", WORKSPACE_REF], capture_output=True, text=True)
        if ws.returncode == 0 and ws.stdout.strip().startswith("wrkspc_"):
            for arm in arms.values():
                if arm["provider"] == "claude":
                    arm["workspace_id"] = ws.stdout.strip()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = RUNS / run_id
    run_dir.mkdir(parents=True)
    update_ledger(lambda data: data["runs"].append({"run_id": run_id, "arms": list(arms), "items": len(sources),
                                                    "estimate_usd": round(sum(est.values()), 4), "spent_usd": 0.0}))
    (run_dir / "arms.json").write_text(json.dumps(arms, indent=2))
    stop_flag = threading.Event()
    started = time.time()
    with open(run_dir / "results.jsonl", "w") as out, ThreadPoolExecutor(max_workers=len(arms)) as pool:
        futures = [pool.submit(run_arm, name, arm, sources, keys[arm["provider"]], run_id, out, args.cap, stop_flag)
                   for name, arm in arms.items()]
        try:
            for f in futures:
                f.result()
        except KeyboardInterrupt:
            stop_flag.set()  # no new calls; each arm finishes the one in flight, which is still recorded
            print("Stopping: waiting for the calls already in flight.", flush=True)
            for f in futures:
                f.result()
    keys.clear()
    print(f"Done in {time.time() - started:.0f}s. Results: {run_dir / 'results.jsonl'}; ledger ${ledger()['spent_usd']:.2f}")


if __name__ == "__main__":
    sys.exit(main())
