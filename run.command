#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
chmod +x ./run_pipeline.sh
exec ./run_pipeline.sh
