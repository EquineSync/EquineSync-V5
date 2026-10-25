"""FF-44-R003: the backup inventory is derived from the source, names only,
and cites the commit and its own hash. No MongoDB, no environment values."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND / "scripts" / "backup_inventory.py"
sys.path.insert(0, str(BACKEND / "scripts"))

import backup_inventory as bi  # noqa: E402


def _run(*args, env=None):
    result = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_inventory_names_the_stores_and_never_a_value():
    import os
    secret = "inventory-must-never-print-this-value"
    env = {**os.environ, "STRIPE_API_KEY": secret, "MONGO_URL": f"mongodb://u:{secret}@h/db", "JWT_SECRET": secret}
    inv = _run(env=env)
    assert secret not in json.dumps(inv)
    collections = inv["stores"]["mongodb"]["collections"]
    for name in ("users", "horses", "task_completions", "sync_conflicts", "audit_log", "medication_logs"):
        assert name in collections, name
    assert not set(collections) & bi._DB_ATTRIBUTES
    env_names = inv["stores"]["environment"]
    assert {"STRIPE_API_KEY", "MONGO_URL", "JWT_SECRET", "RESEND_API_KEY", "STORAGE_SECRET_ACCESS_KEY"} <= set(env_names["secret_references"])
    assert "DB_NAME" in env_names["configuration"] and "DISABLE_DUNNING_TICK" in env_names["configuration"]
    # read through helpers or constants, and the recovery keyring itself
    assert {"DOCUSIGN_PRIVATE_KEY", "DOCUSIGN_WEBHOOK_SECRET", "INPUT_RECOVERY_KEYRING_JSON"} <= set(env_names["secret_references"])
    assert not {"items", "clear", "keys"} & set(collections)
    assert isinstance(inv["working_tree_clean"], bool)
    assert not set(env_names["secret_references"]) & set(env_names["configuration"])
    assert "STORAGE_BUCKET" in inv["stores"]["object_storage"]["storage"]
    assert "AI_STORAGE_BUCKET" in inv["stores"]["object_storage"]["ai_storage"]


def test_inventory_hash_covers_its_content():
    inv = bi.inventory()
    body = {k: v for k, v in inv.items() if k != "sha256"}
    import hashlib
    assert inv["sha256"] == hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    assert len(inv["source_commit"]) in (40, 7) or inv["source_commit"] == "unknown"


def test_compare_dump_reads_file_names_only(tmp_path):
    dump = tmp_path / "equinesync_production"
    dump.mkdir()
    for name in ("users.bson.gz", "users.metadata.json.gz", "horses.bson", "legacy_only.bson.gz", "system.views.bson"):
        (dump / name).write_bytes(b"\x00not-read")
    result = _run("--compare-dump", str(dump))
    assert "users" not in result["named_in_code_missing_from_dump"]
    assert "horses" not in result["named_in_code_missing_from_dump"]
    assert result["in_dump_not_named_in_code"] == ["legacy_only"]
    assert "task_completions" in result["named_in_code_missing_from_dump"]
