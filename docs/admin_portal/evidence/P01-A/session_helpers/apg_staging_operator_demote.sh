#!/bin/zsh
# Demote the dedicated Gate D staging operator (Founder decision, 13 Oct 2026). Keeps the account and vault item.
# Removes the platform role (audited bootstrap), ends this account's sessions, then verifies portal access is denied.
set -u
HOST=equinesync-api-app-development.onrender.com
PY=/Users/rianray/EquineSync-V5/.venv/bin/python
SS=/Users/rianray/EquineSync-V5/.claude/session-scripts
BACKEND=/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend
ITEM=UAT_PLATFORM_LOGIN_GATE_D
VAULT="EquineSync Development"
finish() { unset RENDER_API_KEY MONGO_URL OP_PW; }
trap finish EXIT

read -rs "RENDER_API_KEY?Paste the Render API key (hidden), then press Enter: "; echo
export RENDER_API_KEY
code=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $RENDER_API_KEY" "https://api.render.com/v1/services?limit=1")
echo "Render HTTP $code"; [ "$code" = "200" ] || { echo "Render did not accept the key; stopping."; exit 1; }
SVC_LINE=$("$PY" "$SS/apg_render_lookup.py" service "$HOST") || { echo "Stopping."; exit 1; }
SERVICE_ID=${SVC_LINE%%$'\t'*}
DB_NAME=$("$PY" "$SS/apg_render_lookup.py" dbname "$SERVICE_ID") || { echo "Stopping."; exit 1; }
MONGO_URL=$("$PY" "$SS/apg_render_lookup.py" mongo-url "$SERVICE_ID") || { echo "Stopping."; exit 1; }
export DB_NAME MONGO_URL
echo "Target: $SVC_LINE / DB_NAME=$DB_NAME"
[ "$DB_NAME" = "equinesync_gate_d_app_development" ] || { echo "Unexpected database; stopping."; exit 1; }
OPERATOR_EMAIL="$(op item get "$ITEM" --vault "$VAULT" --fields label=username)"
OP_PW="$(op item get "$ITEM" --vault "$VAULT" --fields label=password --reveal)"
export OPERATOR_EMAIL
[ -n "$OPERATOR_EMAIL" ] && [ -n "$OP_PW" ] || { echo "Could not read $ITEM from 1Password; stopping."; exit 1; }

echo "== Before =="; "$PY" "$SS/apg_staging_operator_sessions.py" inspect
read -r "OK?Demote $OPERATOR_EMAIL (platform role -> none) and end its sessions? Type yes: "
[ "$OK" = "yes" ] || { echo "Stopped. Nothing changed."; exit 0; }

echo "== 1. Remove platform role (audited bootstrap) =="
(cd "$BACKEND" && "$PY" -m scripts.bootstrap_platform_admin --email "$OPERATOR_EMAIL" --platform-role none) || { echo "Demotion failed; stopping."; exit 1; }
echo "== 2. End this account's sessions =="
"$PY" "$SS/apg_staging_operator_sessions.py" end || { echo "Ending sessions failed."; exit 1; }

echo "== 3. Verify portal access is denied =="
LOGIN=$(curl -s -H "Content-Type: application/json" -X POST "https://$HOST/api/auth/login" \
  -d "$("$PY" -c 'import json,os,sys; print(json.dumps({"email": os.environ["OPERATOR_EMAIL"], "password": sys.stdin.read().rstrip("\n")}))' <<< "$OP_PW")")
TOKEN=$(print -r -- "$LOGIN" | "$PY" -c 'import json,sys; d=json.load(sys.stdin); print(d.get("token",""))' 2>/dev/null)
REFRESH=$(print -r -- "$LOGIN" | "$PY" -c 'import json,sys; d=json.load(sys.stdin); print(d.get("refresh_token",""))' 2>/dev/null)
if [ -n "$TOKEN" ]; then
  echo "sign-in as ordinary user: ok"
  ME=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $TOKEN" "https://$HOST/api/admin/portal/me")
  AS=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $TOKEN" "https://$HOST/api/admin/portal/assist/search?q=x")
  echo "GET /api/admin/portal/me -> HTTP $ME (expect 403)"
  echo "GET /api/admin/portal/assist/search -> HTTP $AS (expect 403)"
  LO=$(curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"refresh_token\": \"$REFRESH\"}" "https://$HOST/api/auth/logout")
  echo "verification session logout -> HTTP $LO"
else
  echo "sign-in did not return a session (portal access check not performed)"
fi
unset TOKEN REFRESH LOGIN
echo "== After =="; "$PY" "$SS/apg_staging_operator_sessions.py" inspect
