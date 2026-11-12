"""FF-31 item 6: no route hands out a public object URL.

Every stored file is read through a short-lived signed link (``prepare_read``) or served by the API itself. A public
URL (``public_url_for``, an upload intent's ``public_url``, ``STORAGE_PUBLIC_BASE_URL``) would be a durable link anyone
holding it can open, past every permission check and every retention purge. This pins that no production module
outside ``storage.py`` builds one or passes one on, and that an upload intent's response never carries the store's
public URL even when the store has one.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

# Where a public URL may be named: the storage layer that defines it, and the operator's manual storage proof,
# which fetches it only to show that an unsigned read is refused.
ALLOWED = {"backend/storage.py", "backend/scripts/storage_proof.py"}
PUBLIC_ATTRIBUTES = {"public_url_for", "public_url", "public_base_url"}
PUBLIC_NAMES = {"STORAGE_PUBLIC_BASE_URL"}
WHOLE_OBJECT_DUMPS = {"asdict", "vars"}


def _production_modules():
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith("backend/tests/") or rel in ALLOWED:
            continue
        yield rel, ast.parse(path.read_text(encoding="utf-8"), filename=rel)


def _intent_names(tree: ast.AST) -> set:
    """Names bound to the result of ``prepare_upload(...)`` (an UploadIntent, which carries ``public_url``)."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            func = node.value.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if called == "prepare_upload":
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names |= {t.id for t in targets if isinstance(t, ast.Name)}
    return names


def _violations():
    found = []
    for rel, tree in _production_modules():
        intents = _intent_names(tree)
        for node in ast.walk(tree):
            line = getattr(node, "lineno", "?")
            if isinstance(node, ast.Attribute) and node.attr in PUBLIC_ATTRIBUTES:
                found.append(f"{rel}:{line} reads .{node.attr}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in PUBLIC_NAMES | PUBLIC_ATTRIBUTES:
                found.append(f"{rel}:{line} names {node.value!r}")
            elif isinstance(node, ast.Name) and node.id in PUBLIC_NAMES:
                found.append(f"{rel}:{line} names {node.id}")
            elif isinstance(node, ast.Call) and getattr(node.func, "id", None) in WHOLE_OBJECT_DUMPS and node.args \
                    and isinstance(node.args[0], ast.Name) and node.args[0].id in intents:
                found.append(f"{rel}:{line} dumps the upload intent {node.args[0].id} whole")
            elif isinstance(node, ast.Attribute) and node.attr == "__dict__" and isinstance(node.value, ast.Name) \
                    and node.value.id in intents:
                found.append(f"{rel}:{line} dumps the upload intent {node.value.id} whole")
    return found


def test_no_production_module_builds_or_passes_on_a_public_object_url():
    assert _violations() == []


def test_the_scan_sees_each_kind_of_leak(tmp_path, monkeypatch):
    """The scan is only worth something if it fires: each pattern it guards against, in a throwaway module."""
    probe = BACKEND / "routes" / "_public_url_probe_for_test.py"
    probe.write_text(
        "from dataclasses import asdict\n"
        "def leak(provider, key):\n"
        "    intent = provider.prepare_upload(key=key, mime='application/pdf', byte_size=1)\n"
        "    a = provider.public_url_for(key)\n"
        "    b = intent.public_url\n"
        "    c = {'public_url': a}\n"
        "    d = asdict(intent)\n"
        "    e = intent.__dict__\n"
        "    return STORAGE_PUBLIC_BASE_URL\n",
        encoding="utf-8")
    try:
        hits = [v for v in _violations() if "_public_url_probe_for_test.py" in v]
    finally:
        probe.unlink()
    kinds = {h.split(" ", 1)[1] for h in hits}
    assert {"reads .public_url_for", "reads .public_url", "names 'public_url'", "names STORAGE_PUBLIC_BASE_URL",
            "dumps the upload intent intent whole"} <= kinds, kinds
    assert sum("dumps the upload intent" in h for h in hits) == 2


def test_an_upload_intents_response_never_carries_the_stores_public_url(client, isolated_app_database, monkeypatch):
    """With a store that has a public URL for every key, starting an upload hands back only the signed PUT."""
    from storage import LocalDevStorage, UploadIntent

    sentinel = "https://public.invalid/SENTINEL"

    class PublicStore(LocalDevStorage):
        def name(self):
            return "public_store"

        def public_url_for(self, key):
            return f"{sentinel}/{key}"

        def prepare_upload(self, *, key, mime, byte_size, ttl_minutes=15, signed_length=None):
            return UploadIntent(media_id="m", upload_url="https://upload.invalid/put?sig=1", upload_method="PUT",
                                public_url=self.public_url_for(key), storage_key=key, expires_at="2026-12-01T00:00:00Z")

    store = PublicStore()
    monkeypatch.setattr("storage.get_provider", lambda: store)
    monkeypatch.setattr("core.horse_documents.get_provider", lambda: store)
    from core.auth import create_token
    db = isolated_app_database
    db.barns.insert_one({"id": "barn_pu", "name": "PU Barn", "status": "active"})
    db.users.insert_one({"id": "pu_owner", "email": "pu_owner@example.test", "full_name": "PU Owner", "role": "horse_owner",
                         "barn_id": "barn_pu", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_pu", "name": "Probe", "barn_id": "barn_pu", "owner_id": "pu_owner",
                          "owner_user_id": "pu_owner", "owner_user_ids": ["pu_owner"]})
    headers = {"Authorization": f"Bearer {create_token('pu_owner', 'horse_owner', 'barn_pu')}"}
    responses = [
        client.post("/api/messages/attachments/upload-intent", headers=headers,
                    json={"filename": "a.pdf", "mime_type": "application/pdf", "byte_size": 10}),
        client.post("/api/horses/h_pu/documents/upload-intent", headers=headers,
                    json={"filename": "c.pdf", "mime_type": "application/pdf", "byte_size": 10, "kind": "coggins_eia"}),
    ]
    assert [r.status_code for r in responses] == [201, 201], [r.text for r in responses]
    for response in responses:
        assert "public.invalid" not in response.text and "SENTINEL" not in response.text
        assert "upload.invalid" in response.text          # the signed PUT is what it hands back
