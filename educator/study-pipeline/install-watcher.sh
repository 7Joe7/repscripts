#!/bin/zsh
# Install the watcher's LaunchAgent in a DISABLED state. This never loads or starts it.
set -euo pipefail

label=com.jerneker.study-pipeline-watcher
repo=${0:A:h}
source_plist=$repo/launchd/$label.plist
target=$HOME/Library/LaunchAgents/$label.plist

plutil -lint "$source_plist"

# launchd opens the log here, and the first watcher run writes the wake.env template.
mkdir -p "$HOME/.study-pipeline" "$HOME/Library/LaunchAgents"
env PATH=$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin python3 "$repo/watcher.py" --dry-run > /dev/null

# The installed copy is always Disabled, even if the source plist no longer is.
plutil -replace Disabled -bool true -o "$target" "$source_plist"
plutil -lint "$target"
launchctl disable "gui/$(id -u)/$label"

if launchctl print "gui/$(id -u)/$label" > /dev/null 2>&1; then
  echo "warning: an earlier copy is still loaded; stop it with: launchctl bootout gui/$(id -u)/$label" >&2
fi
echo "Installed DISABLED: $target (see README.md to enable it)"
