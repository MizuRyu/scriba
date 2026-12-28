#!/bin/bash

# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Scriba Mode Toggle
# @raycast.mode compact
# @raycast.icon 🎙️
# @raycast.packageName Scriba
# @raycast.description 録音モード（external: 外部文字起こし ⇄ live: ローカル録音）を切り替える

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/etc/profiles/per-user/$USER/bin:/run/current-system/sw/bin:$PATH"

scriba mode toggle
