#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "Python venv not found: .venv/bin/python"
  exit 1
fi

echo "Running collector..."
set +e
".venv/bin/python" src/collector.py --config config/collector_config.json
EXIT_CODE=$?
set -e

echo
if [[ $EXIT_CODE -ne 0 ]]; then
  echo "Collector finished with error code $EXIT_CODE."
else
  echo "Collection finished."
  echo "Final contacts saved to contacts.json"
fi

if [[ -t 0 ]]; then
  read -r -p "Press Enter to continue..."
fi

exit $EXIT_CODE
