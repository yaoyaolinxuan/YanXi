#!/bin/sh
cd "$(dirname "$0")/.." || exit 1
if [ ! -x .venv/bin/python ]; then
  echo '请先用 Python 3.12 创建 .venv 环境并安装 requirements.txt 中的依赖。'
  exit 1
fi
exec .venv/bin/python -m backend.workbench --open "$@"
