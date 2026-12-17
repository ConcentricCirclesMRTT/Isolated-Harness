#!/bin/zsh
set -e
cd -- "${0:A:h}"
export PATH="/Applications/Docker.app/Contents/Resources/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export BLACKBOX_INPUT_START="${BLACKBOX_INPUT_START:-$HOME/Desktop/隔离 Skill 测试/本次输入}"
python3 launcher.py
