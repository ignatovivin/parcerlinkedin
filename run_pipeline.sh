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
COLLECTOR_EXIT_CODE=$?
set -e

echo
if [[ $COLLECTOR_EXIT_CODE -ne 0 ]]; then
  echo "Collector finished with error code $COLLECTOR_EXIT_CODE."
  if [[ -t 0 ]]; then
    read -r -p "Press Enter to continue..."
  fi
  exit $COLLECTOR_EXIT_CODE
fi

echo "Collection finished."
echo "Running parser..."
set +e
".venv/bin/python" src/parser.py --config config/parser_config.json
PARSER_EXIT_CODE=$?
set -e

echo
if [[ $PARSER_EXIT_CODE -ne 0 ]]; then
  echo "Parser finished with error code $PARSER_EXIT_CODE."
  if [[ -t 0 ]]; then
    read -r -p "Press Enter to continue..."
  fi
  exit $PARSER_EXIT_CODE
fi

echo "Pipeline finished."
echo "Final contacts saved to contacts.json"
echo "Text results saved to results.txt"

if [[ -t 0 ]]; then
  read -r -p "Press Enter to continue..."
fi

exit 0
