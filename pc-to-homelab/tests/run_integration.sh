#!/usr/bin/env bash
# run_integration.sh — one-shot integration test driver.
#
# Usage:
#   tests/run_integration.sh              # build image, run host+container tests
#   tests/run_integration.sh --no-build   # reuse the existing image
#   tests/run_integration.sh --shell      # drop into the container for debugging
#
# Requires Docker. Exits nonzero on any failed check.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE="pc2homelab-it:local"
STATE="/tmp/p2h-integration"

BUILD=1
SHELL_MODE=0
for arg in "$@"; do
  case "$arg" in
    --no-build) BUILD=0 ;;
    --shell) SHELL_MODE=1 ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

command -v docker >/dev/null 2>&1 || { echo "error: docker not found" >&2; exit 2; }
docker info >/dev/null 2>&1 || { echo "error: docker daemon not reachable" >&2; exit 2; }

if [ "$BUILD" -eq 1 ]; then
  echo "==> building $IMAGE"
  docker build -q -t "$IMAGE" -f "$ROOT/tests/integration/Dockerfile" "$ROOT"
fi

run_container() {
  docker run --rm \
    -v "$ROOT:/skill:ro" \
    -w /skill \
    --tmpfs /tmp:rw,exec \
    "$@"
}

if [ "$SHELL_MODE" -eq 1 ]; then
  exec run_container -it "$IMAGE" bash
fi

status=0

echo
echo "==> checks as root"
run_container "$IMAGE" \
  python3 tests/integration/linux_container_checks.py \
  --skill /skill --state "$STATE" --label root | tee /tmp/p2h-root.json
python3 -c "
import json,sys
d=json.load(open('/tmp/p2h-root.json'))
print(f\"passed={d['passed']} failed={d['failed']}\")
for c in d['checks']:
    if not c['ok']: print('FAIL:', c['name'], '|', c['detail'][:300])
sys.exit(0 if d['failed']==0 else 1)
" || status=1

echo
echo "==> checks as non-root (uid 65534)"
run_container --user 65534:65534 "$IMAGE" \
  python3 tests/integration/linux_container_checks.py \
  --skill /skill --state /tmp/p2h-nobody --label nonroot > /tmp/p2h-nonroot.json
python3 -c "
import json,sys
d=json.load(open('/tmp/p2h-nonroot.json'))
print(f\"euid={d['euid']} passed={d['passed']} failed={d['failed']}\")
for c in d['checks']:
    if not c['ok']: print('FAIL:', c['name'], '|', c['detail'][:300])
sys.exit(0 if d['failed']==0 else 1)
" || status=1

echo
echo "==> unit tests (host)"
( cd "$ROOT" && python3 -m unittest discover -s tests -t . 2>&1 | tail -4 ) || status=1

echo
if [ "$status" -eq 0 ]; then
  echo "INTEGRATION: PASS"
else
  echo "INTEGRATION: FAIL" >&2
fi
exit "$status"
