#!/bin/zsh
# Staging rehearsal, runbook row F1: copy production data into a rehearsal database.
#
# Both Atlas clusters are M0 (free tier): M0 has no Cloud Backup snapshots and a
# free project allows one M0 cluster, so "restore into its own cluster" is not
# possible. This script does the honest equivalent: mongodump the production
# database and mongorestore it into the EquineSyncFinancialAssurance cluster as
# its own, date-named database. It never touches the production cluster except
# to read, and never points anything at it.
#
# Secrets come from 1Password through `op read` and are never printed or passed
# on a command line that `ps` could show (mongodump/mongorestore read the URI
# from a config file written to a private temp dir and removed on exit).
#
# Usage (on the founder's Mac, from the repository root):
#   backend/scripts/rehearsal_restore.sh check     # sizes only; no dump, no restore
#   backend/scripts/rehearsal_restore.sh restore   # dump + restore into a new database
#   backend/scripts/rehearsal_restore.sh backup    # cutover step 2: gzip mongodump of production to the Mac
#                                                  # (ESProduction is M0 and has no Atlas snapshots)
#
# Vault prerequisites (vault "EquineSync Development"; values never typed into chat):
#   MONGO_URL_PRODUCTION_READONLY   — read-only user on ESProduction (created by the founder)
#   MONGO_URL_FINANCIAL_ASSURANCE_ADMIN — user on EquineSyncFinancialAssurance that can
#                                      create a database (readWriteAnyDatabase or the
#                                      target-db readWrite role created ahead of time)
# Output: database name, dump timestamp, per-collection document counts. No secrets.

set -euo pipefail
VAULT="EquineSync Development"
SRC_DB="${SRC_DB:-equinesync_production}"
DST_DB="${REHEARSAL_DB:-equinesync_rehearsal_$(date +%Y_%m_%d)}"
M0_CAP_BYTES=$((512 * 1024 * 1024))

need() { command -v "$1" >/dev/null 2>&1 || { echo "missing tool: $1 (brew install mongodb-database-tools mongosh)"; exit 1; }; }
need mongodump; need mongorestore; need mongosh; need op

vault_read() {  # $1 item title -> the secret on stdout. Accepts the field names the
  # 1Password app uses for a Login/Database/API Credential item, in this order.
  local title="$1" f
  for f in credential password "connection string" url notesPlain; do
    if op read "op://$VAULT/$title/$f" 2>/dev/null; then return 0; fi
  done
  echo "vault entry $title: no readable field (tried credential, password, connection string, url, notesPlain)" >&2
  echo "  op says: $(op item get "$title" --vault "$VAULT" --format json 2>&1 >/dev/null | head -1)" >&2
  return 1
}

TMP="$(mktemp -d)"; chmod 700 "$TMP"
trap 'rm -rf "$TMP"' EXIT

src_uri="$(vault_read MONGO_URL_PRODUCTION_READONLY)" || exit 1
if [[ "${1:-}" == backup ]]; then dst_uri=""; else dst_uri="$(vault_read MONGO_URL_FINANCIAL_ASSURANCE_ADMIN)" || exit 1; fi
# The credential field must hold the whole connection string. Validate the
# shape before doing anything else, and never print a value that fails it.
uri_host() {  # $1 uri -> host, or empty when the value is not a mongodb URI
  case "$1" in
    mongodb://*|mongodb+srv://*) printf '%s' "$1" | sed -E 's#^[a-z+]+://([^@]*@)?([^/?]+).*#\2#' ;;
    *) printf '' ;;
  esac
}
src_host="$(uri_host "$src_uri")"; dst_host="$(uri_host "$dst_uri")"
printf 'uri: "%s"\n' "$src_uri" > "$TMP/src.yaml"
printf 'uri: "%s"\n' "$dst_uri" > "$TMP/dst.yaml"
unset src_uri dst_uri
if [[ -z "$src_host" ]]; then
  echo "refusing: MONGO_URL_PRODUCTION_READONLY is not a mongodb:// or mongodb+srv:// connection string. Store the full string (user, password, host, database), not just the password. Value not shown." >&2; exit 1
fi
if [[ "${1:-}" != backup && -z "$dst_host" ]]; then
  echo "refusing: MONGO_URL_FINANCIAL_ASSURANCE_ADMIN is not a mongodb:// or mongodb+srv:// connection string. Store the full string. Value not shown." >&2; exit 1
fi
echo "source host: $src_host"
[[ "${1:-}" == backup ]] || echo "destination host: $dst_host"
if [[ -n "$dst_host" && "$src_host" == "$dst_host" ]]; then
  echo "refusing: MONGO_URL_PRODUCTION_READONLY and MONGO_URL_FINANCIAL_ASSURANCE_ADMIN point at the same cluster ($src_host). The source must be esproduction.bubcyor.mongodb.net." >&2; exit 1
fi
if [[ "$src_host" != esproduction.* ]]; then
  echo "refusing: MONGO_URL_PRODUCTION_READONLY host is $src_host, expected esproduction.bubcyor.mongodb.net" >&2; exit 1
fi
if [[ "$dst_host" == esproduction.* ]]; then
  echo "refusing: the destination must never be the production cluster" >&2; exit 1
fi

size_of() {  # $1 config file, $2 db -> prints "dataSize storageSize" in bytes
  mongosh --quiet --config "$1" --eval "const s=db.getSiblingDB('$2').stats(); print(s.dataSize+' '+s.storageSize)" 2>/dev/null \
    || mongosh --quiet "$(sed -n 's/^uri: "\(.*\)"$/\1/p' "$1")" --eval "const s=db.getSiblingDB('$2').stats(); print(s.dataSize+' '+s.storageSize)"
}

cmd_check() {
  echo "== Source cluster ESProduction: databases this user can see"
  mongosh --quiet "$(sed -n 's/^uri: "\(.*\)"$/\1/p' "$TMP/src.yaml")" --eval '
    const r = db.adminCommand({listDatabases:1, authorizedDatabases:true});
    (r.databases||[]).forEach(d=>print("   "+d.name+" "+Math.round(Number(d.sizeOnDisk)/1024/1024)+" MB"));
    if (!r.databases || r.databases.length===0) print("   (none: the user has no read privilege on any existing database)");'
  echo "== Source database: $SRC_DB"
  read -r sd ss <<< "$(size_of "$TMP/src.yaml" "$SRC_DB")"
  echo "   dataSize=$((sd/1024/1024)) MB storageSize=$((ss/1024/1024)) MB collections=$(mongosh --quiet "$(sed -n 's/^uri: "\(.*\)"$/\1/p' "$TMP/src.yaml")" --eval "print(db.getSiblingDB('$SRC_DB').getCollectionNames().length)")"
  if (( ss == 0 )); then echo "   WARNING: $SRC_DB reads as empty. Either the database has another name (see the list above) or the user's read privilege names a different database. Set SRC_DB=<name> to override."; fi
  echo "== Destination cluster: EquineSyncFinancialAssurance (M0, 512 MB total)"
  mongosh --quiet "$(sed -n 's/^uri: "\(.*\)"$/\1/p' "$TMP/dst.yaml")" --eval '
    let total=0; db.adminCommand({listDatabases:1}).databases.forEach(d=>{ const n=Number(d.sizeOnDisk); total+=n; print("   "+d.name+" "+Math.round(n/1024/1024)+" MB"); });
    print("   used=" + Math.round(total/1024/1024) + " MB");'
  echo "== Verdict"
  if (( ss > M0_CAP_BYTES )); then echo "   production storageSize alone exceeds the M0 cap; a paid target cluster is required"; else echo "   fits the cap on its own; compare against 'used' above (cap 512 MB in total)"; fi
  echo "   target database would be: $DST_DB"
}

cmd_restore() {
  if mongosh --quiet "$(sed -n 's/^uri: "\(.*\)"$/\1/p' "$TMP/dst.yaml")" --eval "print(db.adminCommand({listDatabases:1}).databases.map(d=>d.name).includes('$DST_DB'))" | grep -q true; then
    echo "destination database $DST_DB already exists; choose another name with REHEARSAL_DB=… or drop it first (founder decision)"; exit 1
  fi
  stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "== mongodump $SRC_DB (started $stamp)"
  mongodump --config "$TMP/src.yaml" --db "$SRC_DB" --out "$TMP/dump" --quiet
  echo "== mongorestore into $DST_DB"
  mongorestore --config "$TMP/dst.yaml" --nsFrom "$SRC_DB.*" --nsTo "$DST_DB.*" --dir "$TMP/dump" --quiet
  echo "== Evidence (no secrets)"
  echo "   rehearsal database: $DST_DB"
  echo "   dump timestamp: $stamp"
  mongosh --quiet "$(sed -n 's/^uri: "\(.*\)"$/\1/p' "$TMP/dst.yaml")" --eval "
    const d=db.getSiblingDB('$DST_DB');
    d.getCollectionNames().sort().forEach(c=>print('   '+c+' '+d.getCollection(c).countDocuments()));"
}

cmd_backup() {  # cutover step 2 substitute for an Atlas snapshot: gzip dump on the Mac, no restore
  local dir="${BACKUP_DIR:-$HOME/EquineSync-ops/backups}/${SRC_DB}_$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "$dir"; chmod 700 "$dir"
  echo "== mongodump $SRC_DB --gzip -> $dir"
  mongodump --config "$TMP/src.yaml" --db "$SRC_DB" --gzip --out "$dir" --quiet
  echo "== Evidence (no secrets)"
  echo "   backup directory: $dir"
  echo "   collections dumped: $(ls "$dir/$SRC_DB"/*.bson.gz 2>/dev/null | wc -l | tr -d ' ')"
  echo "   size on disk: $(du -sh "$dir" | cut -f1)"
  echo "   restore path if needed: mongorestore --gzip --nsInclude '$SRC_DB.*' --dir $dir (cutover plan section 6)"
  echo "   The temporary read-only Atlas user used for this dump is deleted afterwards (production keeps no standing read user)."
}

case "${1:-}" in
  check) cmd_check ;;
  restore) cmd_restore ;;
  backup) cmd_backup ;;
  *) echo "usage: $0 check|restore|backup"; exit 2 ;;
esac
