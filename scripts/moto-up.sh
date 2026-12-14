#!/usr/bin/env bash
set -euo pipefail

# Local Product AWS emulator: moto in server mode (pip-only, no Docker).
# Mirrors Private scripts/moto-up.sh so Product `make rivus` needs no
# staging account.

: "${MOTO_ACCOUNT_ID:?MOTO_ACCOUNT_ID is required (see rivus.env.local)}"
: "${MOTO_PYTHON:?MOTO_PYTHON is required (invoke via make moto-up)}"

PORT="${MOTO_PORT:-4566}"
ENDPOINT="http://localhost:${PORT}"
PIDFILE="${TMPDIR:-/tmp}/rivus-product-moto-server.pid"
LOGFILE="${TMPDIR:-/tmp}/rivus-product-moto-server.log"

if curl -fsS "${ENDPOINT}/moto-api/" >/dev/null 2>&1; then
  echo "moto server already running at ${ENDPOINT}."
  exit 0
fi

if ! "$MOTO_PYTHON" -c "import moto.server" >/dev/null 2>&1; then
  echo "moto[server] is not installed. Run: make setup" >&2
  exit 1
fi

echo "Starting moto server on ${ENDPOINT} (account ${MOTO_ACCOUNT_ID})..."
MOTO_ACCOUNT_ID="${MOTO_ACCOUNT_ID}" nohup "$MOTO_PYTHON" -m moto.server -H 0.0.0.0 -p "${PORT}" \
  > "${LOGFILE}" 2>&1 &
echo $! > "${PIDFILE}"

for _ in $(seq 1 45); do
  if curl -fsS "${ENDPOINT}/moto-api/" >/dev/null 2>&1; then
    echo "moto server ready at ${ENDPOINT} (pid $(cat "${PIDFILE}"))."
    exit 0
  fi
  sleep 1
done

echo "moto server did not become ready at ${ENDPOINT}." >&2
tail -n 80 "${LOGFILE}" >&2 || true
exit 1
