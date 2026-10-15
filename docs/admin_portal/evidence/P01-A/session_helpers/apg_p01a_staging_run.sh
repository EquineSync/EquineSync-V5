#!/bin/zsh
# P01-A staging capture helper (Founder runs it in a terminal tab).
# Prompts once for the Render API key (hidden), loads the staging operator from 1Password, finds the
# Gate D service id and DB_NAME (prints only those), runs the reviewed script's read-only binding check,
# then asks for "yes" before running --apply. No secret is printed or written.
set -u
REPO=/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00
HOST=equinesync-api-app-development.onrender.com
PY=/Users/rianray/EquineSync-V5/.venv/bin/python
LOOKUP=/Users/rianray/EquineSync-V5/.claude/session-scripts/apg_render_lookup.py
EVD=docs/admin_portal/evidence/P01-A
TS=$(date -u +%Y%m%dT%H%M%SZ)
cd "$REPO" || exit 1

finish() { unset RENDER_API_KEY APG_OPERATOR_PASSWORD; }
trap finish EXIT

read -rs "RENDER_API_KEY?Paste the Render API key (hidden), then press Enter: "; echo
export RENDER_API_KEY
code=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $RENDER_API_KEY" "https://api.render.com/v1/services?limit=1")
echo "Render HTTP $code"
[ "$code" = "200" ] || { echo "Render did not accept the key; stopping. Nothing was touched."; exit 1; }

echo "Which 1Password item holds your app-development staging login (super_admin / platform_admin / support_admin)?"
read -r "OP_ITEM?  Item title [UAT_PLATFORM_LOGIN_GATE_D]: "; OP_ITEM=${OP_ITEM:-UAT_PLATFORM_LOGIN_GATE_D}
echo "Reading the operator login from 1Password, any vault (approve the 1Password prompt if it appears)..."
export APG_OPERATOR_PASSWORD="$(op item get "$OP_ITEM" --fields label=password --reveal)"
OPERATOR="$(op item get "$OP_ITEM" --fields label=username)"
[ -n "$APG_OPERATOR_PASSWORD" ] && [ -n "$OPERATOR" ] || { echo "Could not read the operator login from 1Password; stopping."; exit 1; }

SVC_LINE=$("$PY" "$LOOKUP" service "$HOST") || { echo "Stopping. Nothing was touched."; exit 1; }
SERVICE_ID=${SVC_LINE%%$'\t'*}
echo "Staging service: $SVC_LINE"
STAGING_DB=$("$PY" "$LOOKUP" dbname "$SERVICE_ID") || { echo "Stopping. Nothing was touched."; exit 1; }
echo "Staging DB_NAME: $STAGING_DB"

echo
echo "=== Read-only binding check (writes nothing) ==="
"$PY" backend/scripts/apg_p01a_staging_specimens.py --api-origin "https://$HOST" \
  --db-name "$STAGING_DB" --confirm-db-name "$STAGING_DB" --render-service-id "$SERVICE_ID" \
  --operator-email "$OPERATOR" --evidence-out "$EVD/P01-A_STAGING_BINDING_REFUSAL_$TS.json" --check-binding
[ "$?" = "0" ] || { echo "Binding check refused; stopping. Nothing was written to the database."; exit 1; }

echo
read -r "ANSWER?Binding confirmed. Type yes to run the capture (--apply) now, anything else to stop: "
[ "$ANSWER" = "yes" ] || { echo "Stopped before --apply. Nothing was written to the database."; exit 0; }

echo "=== Capture (--apply) ==="
"$PY" backend/scripts/apg_p01a_staging_specimens.py --api-origin "https://$HOST" \
  --db-name "$STAGING_DB" --confirm-db-name "$STAGING_DB" --render-service-id "$SERVICE_ID" \
  --operator-email "$OPERATOR" --evidence-out "$EVD/P01-A_STAGING_MANIFEST_$TS.json" --apply
RC=$?
echo "Capture exit status: $RC (0 = every check passed and cleanup verified). Manifest: $EVD/P01-A_STAGING_MANIFEST_$TS.json"
exit $RC
