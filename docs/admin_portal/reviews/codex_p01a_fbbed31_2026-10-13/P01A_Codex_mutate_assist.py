"""Reviewer mutation: in-memory only; never edits the builder's worktree."""
from pathlib import Path

def pytest_collection_finish(session):
    from core import platform_assist as assist
    source = Path(assist.__file__).read_text()
    replacements = {
        'await db.users.find_one({"id": user_id}, ACCOUNT_PROJECTION)':
        'await db.users.find_one({"id": user_id}, {"_id": 0})',
        'await db.users.find({"barn_id": barn_id}, MEMBER_PROJECTION)':
        'await db.users.find({"barn_id": barn_id}, {"_id": 0})',
    }
    for old, new in replacements.items():
        assert source.count(old) == 1, old
        source = source.replace(old, new)
    exec(compile(source, assist.__file__, 'exec'), assist.__dict__)
