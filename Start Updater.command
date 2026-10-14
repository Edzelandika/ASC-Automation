#!/bin/zsh
cd -- "${0:A:h}" || exit 1
if [[ -x .venv/bin/python ]]; then
  python_path=.venv/bin/python
else
  python_path=$(command -v python3)
fi
if [[ -z "$python_path" ]] || ! "$python_path" -c 'import yaml; import lxml' 2>/dev/null; then
  echo 'First-time setup is needed. In this folder, run:'
  echo 'python3 -m venv .venv'
  echo 'source .venv/bin/activate'
  echo 'python -m pip install -r requirements.txt'
  echo ''
  read 'reply?Press Return to close.'
  exit 1
fi
"$python_path" -B ui_app.py
