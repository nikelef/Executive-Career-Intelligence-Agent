#!/bin/sh
set -eu
case "${1:-api}" in
  api)
    exec python -m app.server --host 0.0.0.0 --port "${PORT:-8000}"
    ;;
  worker)
    exec python -m app.cli scheduler
    ;;
  init)
    exec python -m app.cli init
    ;;
  *)
    exec "$@"
    ;;
esac
