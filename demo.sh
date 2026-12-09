#!/usr/bin/env bash
set -euo pipefail
umask 077

case "$(uname -s)" in
  Darwin|Linux) ;;
  *) echo "MusePal Demo supports macOS and native Linux. See DEMO_README.md." >&2; exit 1 ;;
esac

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cloud="$root/cloud"
venv="$cloud/.venv"
requirements="$cloud/requirements.txt"

if [[ ! -x "$venv/bin/python" ]]; then
  system_python=""
  for candidate in python3.12 python3.13 python3; do
    if command -v "$candidate" >/dev/null &&
       "$candidate" -c 'import sys; raise SystemExit(sys.version_info[:2] not in [(3, 12), (3, 13)])'; then
      system_python="$candidate"
      break
    fi
  done
  if [[ -z "$system_python" ]]; then
    echo "Install Python 3.12 or 3.13 first. See DEMO_README.md." >&2
    exit 1
  fi
  "$system_python" -m venv "$venv"
fi

python="$venv/bin/python"
if ! "$python" -c 'import sys; raise SystemExit(sys.version_info[:2] not in [(3, 12), (3, 13)])'; then
  echo "cloud/.venv uses an unsupported Python. Rename that virtual environment before retrying." >&2
  exit 1
fi

if ! cmp -s "$requirements" "$venv/musepal-demo-requirements.txt"; then
  "$python" -m pip --disable-pip-version-check install -r "$requirements"
  cp "$requirements" "$venv/musepal-demo-requirements.txt"
fi

export PYTHONPATH="$cloud"
if [[ "${1:-}" == "flash" ]]; then
  shift
  "$python" -m pip --disable-pip-version-check install 'platformio>=6,<7' 'esptool==5.7.0'
  exec "$python" -m tools.demo_flash "$@"
fi

case "${1:-}" in
  ""|--host|--host=*|--port|--port=*|--song|--song=*) set -- start "$@" ;;
esac
exec "$python" -m server.demo "$@"
