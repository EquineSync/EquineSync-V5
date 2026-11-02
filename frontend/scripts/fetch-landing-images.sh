#!/usr/bin/env bash
#
# Regenerates the self-hosted landing photography in src/assets/landing/.
#
# The landing page used to hotlink these five photographs from
# images.unsplash.com. When that host is unreachable — a blocked egress proxy,
# a rate limit, a changed URL — the hero and all four role cards render as bare
# alt text. Self-hosting removes that dependency; this script is how the assets
# are produced, so swapping a photograph is a one-line change to IMAGES below
# followed by a re-run.
#
# Each row is  slot|unsplash-photo-id|output-width.
# The hero is full-bleed so it gets 2400px; the role cards are at most
# half-width so 1600px is enough.
#
# Requires network access to images.unsplash.com and npx (sharp-cli is fetched
# on demand and is deliberately NOT a package.json dependency — nothing in the
# build needs it).
#
# Usage:  frontend/scripts/fetch-landing-images.sh
#
set -euo pipefail

SHARP_CLI="sharp-cli@5.1.0"
WEBP_QUALITY=80
JPEG_QUALITY=82

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ASSETS="$HERE/../src/assets/landing"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
# sharp-cli names its output after the INPUT basename plus the format's
# extension, so a jpeg -> jpeg encode would overwrite its own source. Keep the
# downloads and the encoded output in separate directories.
mkdir -p "$WORK/src" "$WORK/out" "$ASSETS"

IMAGES=(
  "hero|photo-1550785330-003a9afa3bd9|2400"
  "owner|photo-1600715151005-e6d44b9ef840|1600"
  "barn|photo-1576692192914-9abed71b3ef9|1600"
  "provider|photo-1649127616601-6f0a3ea26eae|1600"
  "trainer|photo-1594768816441-1dd241ffaa67|1600"
)

for row in "${IMAGES[@]}"; do
  IFS='|' read -r slot id width <<<"$row"
  src="$WORK/src/$slot.jpg"

  code=$(curl -fsS -L --max-time 120 -o "$src" -w '%{http_code}' \
    "https://images.unsplash.com/${id}?fm=jpg&q=92&w=${width}&fit=max")
  if [ "$code" != 200 ]; then
    echo "FAILED to download $slot ($id): HTTP $code" >&2
    exit 1
  fi

  # WebP for browsers that take it, progressive mozjpeg as the <picture> fallback.
  npx --yes "$SHARP_CLI" -i "$src" -o "$WORK/out" -f webp -q "$WEBP_QUALITY" \
    resize "$width" --withoutEnlargement --fit inside >/dev/null
  npx --yes "$SHARP_CLI" -i "$src" -o "$WORK/out" -f jpeg -q "$JPEG_QUALITY" --progressive --mozjpeg \
    resize "$width" --withoutEnlargement --fit inside >/dev/null

  mv "$WORK/out/$slot.webp" "$ASSETS/$slot.webp"
  mv "$WORK/out/$slot.jpg"  "$ASSETS/$slot.jpg"

  printf '%-9s %-34s %5s KB webp  %5s KB jpg\n' "$slot" "$id" \
    "$(( $(wc -c < "$ASSETS/$slot.webp") / 1024 ))" \
    "$(( $(wc -c < "$ASSETS/$slot.jpg") / 1024 ))"
done

echo "Wrote $(ls -1 "$ASSETS" | wc -l | tr -d ' ') files to src/assets/landing/"
