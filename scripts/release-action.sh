#!/usr/bin/env bash
# 直接调用发布脚本，复用候选或自动递增版本。
set -euo pipefail
cd -- "$(git rev-parse --show-toplevel)"
exec python scripts/release.py --include-worktree
