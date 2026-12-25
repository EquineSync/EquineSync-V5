#!/bin/bash
# Push a planted-fault kit for .github/workflows/fault-kits.yml to run on GitHub's runners.
#
# usage: .github/scripts/push_fault_kit.sh <name> <faults.json> [commit message paragraph]...
#
# <faults.json> is a kit in the Mac 2 request-folder format (head, controls, faults, tests, jest_files,
# pytest_files). This makes one commit whose only parent is the kit's head and whose tree is the head's tree
# plus .fault-kit/faults.json and this checkout's copies of the workflow and its scripts, then pushes it as
# refs/heads/req/<name>. The push starts the workflow; the result is in that run's summary.
#
# It uses a temporary index, so the working tree, the index and every local branch are left as they are. It
# refuses a name that already exists on origin, so it never moves another ref (a Mac 2 req/ ref included).
# Delete the ref when done: git push origin --delete req/<name>
set -euo pipefail

usage="usage: push_fault_kit.sh <name> <faults.json> [commit message paragraph]..."
name=${1:?$usage}
kit=${2:?$usage}
shift 2
[[ $name =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ && $name != *..* && $name != */ ]] \
  || { echo "name: letters, digits, '.', '_', '/' or '-'" >&2; exit 2; }
[ -f "$kit" ] || { echo "no such file: $kit" >&2; exit 2; }
root=$(git rev-parse --show-toplevel)
head=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["head"])' "$kit")
[[ $head =~ ^[0-9a-f]{40}$ ]] || { echo "the kit's head is not a full 40-character commit id" >&2; exit 2; }
git cat-file -e "${head}^{commit}" 2>/dev/null || git fetch --quiet origin "$head"

ref="refs/heads/req/${name}"
if [ -n "$(git ls-remote origin "$ref")" ]; then
  echo "${ref} already exists on origin; choose another name" >&2
  exit 3
fi

index=$(mktemp)
trap 'rm -f "$index"' EXIT
add() {   # <mode> <file in this checkout> <path in the kit commit>
  local blob
  blob=$(git hash-object -w -- "$2")
  GIT_INDEX_FILE="$index" git update-index --add --cacheinfo "$1,$blob,$3"
}
GIT_INDEX_FILE="$index" git read-tree "$head"
add 100644 "$kit" .fault-kit/faults.json
add 100644 "$root/.github/workflows/fault-kits.yml" .github/workflows/fault-kits.yml
add 100644 "$root/.github/scripts/fault_kits.py" .github/scripts/fault_kits.py
add 100644 "$root/.github/scripts/fault_kit_probe.py" .github/scripts/fault_kit_probe.py
add 100755 "$root/.github/scripts/push_fault_kit.sh" .github/scripts/push_fault_kit.sh
tree=$(GIT_INDEX_FILE="$index" git write-tree)

message=(-m "Fault kit req/${name} for ${head}")
for paragraph in "$@"; do message+=(-m "$paragraph"); done
commit=$(git commit-tree "$tree" -p "$head" "${message[@]}")
git push origin "${commit}:${ref}"
echo "pushed ${commit} as ${ref}"
echo "follow it: gh run list --workflow fault-kits.yml --branch req/${name}"
