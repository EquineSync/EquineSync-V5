#!/bin/zsh
# Runtime sender-log check for the P01-A staging capture window. Prints only matching log lines.
set -u
PY=/Users/rianray/EquineSync-V5/.venv/bin/python
SS=/Users/rianray/EquineSync-V5/.claude/session-scripts
trap 'unset RENDER_API_KEY' EXIT
read -rs "RENDER_API_KEY?Paste the Render API key (hidden), then press Enter: "; echo
export RENDER_API_KEY
echo "== Positive control: the Assist path the capture called (expect > 0) =="
"$PY" "$SS/apg_render_lookup.py" logs srv-dac5ttp5efls73flnsgg 2026-10-13T18:10:00Z 2026-10-13T18:30:00Z /api/admin/portal/assist | head -3
echo "== Fixture email domain (expect 0) =="
"$PY" "$SS/apg_render_lookup.py" logs srv-dac5ttp5efls73flnsgg 2026-10-13T18:10:00Z 2026-10-13T18:30:00Z fixtures.equinesync.invalid
echo "exit status: $?"
