#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> Running unit tests..."
python3 -B -m unittest discover -s tests -v

echo ""
echo "==> Running zero-config offline demo..."
python3 -B -m pigeon_post.cli demo ./output

echo ""
echo "All checks passed! Open ./output/demo-all-channels.html in your browser."
