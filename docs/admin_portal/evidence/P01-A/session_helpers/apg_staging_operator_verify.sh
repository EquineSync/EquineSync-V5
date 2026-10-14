#!/bin/zsh
# Verify the demoted Gate D staging operator through the reviewed script
# backend/scripts/apg_staging_operator_verify.py (bounded authentication writes: one sign-in and the sign-out of
# exactly that session; see the script's docstring). Exit 0 only when every check passes.
set -u
REPO=/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00
PY=/Users/rianray/EquineSync-V5/.venv/bin/python
cd "$REPO/backend" || exit 1
"$PY" scripts/apg_staging_operator_verify.py
code=$?
echo "exit status $code (0 = PASS, 1 = FAIL or unknown, 2 = refused before sign-in, 130 = interrupted)"
exit $code
