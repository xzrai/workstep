#!/usr/bin/env bash
# 项目快捷按钮直接调用发布脚本，自动递增版本，不保存路径或凭据。
set -euo pipefail
cd -- "$(git rev-parse --show-toplevel)"
exec python scripts/release.py --include-worktree
