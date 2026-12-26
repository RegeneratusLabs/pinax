#!/usr/bin/env bash
# Back up Pinax runtime state (data/) without model weights by default.
#
#   scripts/backup-data.sh [-o FILE] [--with-models]
#
# Model weights are large and reproducible from their pinned manifests; they
# are excluded unless --with-models is given. Restore with:
#   tar -xzf FILE -C /opt/pinax
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT="${PINAX_HOME:-$PWD}"
OUTPUT="$PWD/pinax-data-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
INCLUDE_MODELS=0
while (($#)); do
  case "$1" in
    --with-models) INCLUDE_MODELS=1 ;;
    -o)
      shift
      if [[ $# -eq 0 ]]; then echo "backup: -o needs a file" >&2; exit 2; fi
      OUTPUT="$1"
      ;;
    -h|--help)
      echo "usage: scripts/backup-data.sh [-o FILE] [--with-models]"; exit 0
      ;;
    *) echo "backup: unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done
if [[ ! -d "$ROOT/data" ]]; then
  echo "backup: no data directory at $ROOT/data" >&2
  exit 1
fi
mkdir -p "$(dirname "$OUTPUT")"
OUTPUT="$(cd "$(dirname "$OUTPUT")" && pwd)/$(basename "$OUTPUT")"
case "$OUTPUT" in
  "$ROOT/data/"*)
    echo "backup: refusing to write the archive inside data/: $OUTPUT" >&2
    exit 2
    ;;
esac
ARGS=(-C "$ROOT" -czf "$OUTPUT")
if [[ "$INCLUDE_MODELS" -eq 0 ]]; then
  ARGS+=(--exclude='data/models')
fi
ARGS+=(data)
tar "${ARGS[@]}"
COUNT="$(tar -tzf "$OUTPUT" | wc -l | tr -d ' ')"
echo "wrote $OUTPUT ($COUNT entries$([[ "$INCLUDE_MODELS" -eq 0 ]] && echo ', model weights excluded' || echo ', model weights included'))"
