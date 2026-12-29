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


def test_inventory_names_collections_passed_as_strings():
    """Restore rehearsal Run 1 (7 Nov 2026) found these seven in a production
    copy while the inventory missed them: the code names them as string
    arguments or tuple entries, not as `db.<name>`. Pin them so the gap stays shut."""
    collections = set(bi.inventory()["stores"]["mongodb"]["collections"])
    run1_gap = {
        "ai_work_repair_tickets",          # collections=(...) keyword in core/ai_workflows.py
        "integration_connections",         # SOFT_DELETE_COLLECTIONS in core/retention.py
        "medication_administration_logs",  # COLLECTIONS frozenset in core/health_module_fence.py
        "offline_sync_queue",              # SOFT_DELETE_COLLECTIONS in core/retention.py
        "provider_billing_events",         # ledger.claim(db, "...") in routes/service_provider_payments.py
        "trainer_package_billing_events",  # ledger.claim(db, "...") in routes/trainer_billing_packages.py
        "waitlist_entries",                # NAME_ONLY in core/horse_merge_registry.py
    }
    assert run1_gap <= collections, sorted(run1_gap - collections)


def test_string_forms_and_their_limits():
    source = '''
SOFT_DELETE_COLLECTIONS: tuple = ("alpha_rows", "beta_rows")
COLLECTIONS = frozenset({"gamma_rows"})
NAME_ONLY: Tuple[str, ...] = ("delta_rows",)
ACTIONS = ("not_a_collection",)

async def f(db, self):
    await ledger.claim(db, "epsilon_events", event)
    await te.reserve_creation(self.db, "zeta_claims", key)
    await run(collection="eta_rows")
    await run(collections=("theta_rows", WORKFLOWS))
    getattr(db, "_private_flag", None)        # a bare function: not counted
    await resolve_plan(db, "free")            # a bare function: not counted
    await helper.go(other, "iota_rows")       # not a database handle: not counted
    await audit.record(db, "horse.create")    # not a collection-shaped name: not counted
'''
    found = bi._ast_collections(source)
    assert found == {"alpha_rows", "beta_rows", "gamma_rows", "delta_rows", "epsilon_events", "zeta_claims",
                     "eta_rows", "theta_rows"}, sorted(found)


def test_an_unparsable_file_adds_nothing_and_says_so(capsys):
    assert bi._ast_collections("def broken(:\n", "core/broken.py") == set()
    assert "skipped string forms in core/broken.py" in capsys.readouterr().err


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


def test_the_policy_table_agrees_with_the_provider_register_on_the_database_tier():
    """FF-44-R003: the backup table said ESProduction was M0 with no snapshots after the register recorded M10 with
    Cloud Backup on 13 Dec 2026. The two say the same, or this fails until they do."""
    root = Path(__file__).resolve().parents[2]
    table = (root / "docs" / "BACKUP_INVENTORY.md").read_text()
    register = (root / "docs" / "SERVICE_PROVIDER_REGISTER.md").read_text()
    [observed] = [line for line in register.splitlines() if line.startswith("| Routine backups |")]
    assert "`ESProduction` (M10) has Cloud Backup and point-in-time restore enabled, with a 7-day restore window" in observed
    [snapshots] = [line for line in table.splitlines() if line.startswith("| Atlas snapshots |")]
    assert "`ESProduction` is M10 with Cloud Backup and point-in-time restore" in snapshots
    assert "a 7-day restore window" in snapshots and "no Cloud Backup" not in table
    assert "M0 cannot capture" not in table
    # A restore still has to measure RPO and RTO: the table never says they are met.
    [rpo] = [line for line in table.splitlines() if line.startswith("| RPO / RTO |")]
    assert "Not yet measured" in rpo and "no restore has measured either value" in rpo
    # ... and "not yet measured" is one of the statuses that keep readiness from being claimed.
    [rule] = [p for p in table.split("\n\n") if p.startswith("Readiness is not claimed while any row is")]
    assert "not yet measured" in " ".join(rule.split())
