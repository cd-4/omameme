#!/bin/bash
# Sets up "Add to Omameme" in the right-click menu of your browsers.
#
#   browser/install.sh              install for every browser found
#   browser/install.sh --uninstall  take it out again
#
# It registers the helper the extension talks to (a native messaging host)
# with each Chromium-family browser and Firefox that has a profile here, and
# adds the extension to Chromium's --load-extension list, the way Omarchy
# loads its own extensions. Restart the browser afterwards.

set -euo pipefail

HOST_NAME="io.github.cd_4.omameme"
CHROMIUM_ID="ieleohddmobaamblfgpofmicbcdmhppj"
FIREFOX_ID="omameme@cd-4.github.io"

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HOST="$HERE/omameme-host"
EXTENSION="$HERE/extension"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"
FLAGS="$CONFIG/chromium-flags.conf"

UNINSTALL=0
[[ ${1:-} == "--uninstall" ]] && UNINSTALL=1

chromium_dirs=(
  "$CONFIG/chromium"
  "$CONFIG/google-chrome"
  "$CONFIG/BraveSoftware/Brave-Browser"
  "$CONFIG/vivaldi"
  "$CONFIG/microsoft-edge"
)

write_host() { # <manifest path> <key> <value>
  mkdir -p "$(dirname "$1")"
  jq -n --arg name "$HOST_NAME" --arg path "$HOST" --arg key "$2" --arg value "$3" '{
    name: $name,
    description: "Omameme: save pictures and videos to the meme folder",
    path: $path,
    type: "stdio",
    ($key): [$value]
  }' > "$1"
}

for dir in "${chromium_dirs[@]}"; do
  [[ -d $dir ]] || continue
  manifest="$dir/NativeMessagingHosts/$HOST_NAME.json"
  if (( UNINSTALL )); then
    rm -f "$manifest"
    echo "Removed the helper from $dir"
  else
    write_host "$manifest" allowed_origins "chrome-extension://$CHROMIUM_ID/"
    echo "Registered the helper with $dir"
  fi
done

if [[ -d $HOME/.mozilla ]]; then
  manifest="$HOME/.mozilla/native-messaging-hosts/$HOST_NAME.json"
  if (( UNINSTALL )); then
    rm -f "$manifest"
    echo "Removed the helper from Firefox"
  else
    write_host "$manifest" allowed_extensions "$FIREFOX_ID"
    echo "Registered the helper with Firefox"
  fi
fi

# Chromium on Arch reads extra flags from chromium-flags.conf. Omarchy keeps
# its own extensions on one --load-extension line there; ours joins that list.
if [[ -f $FLAGS ]]; then
  current="$(grep -m1 '^--load-extension=' "$FLAGS" || true)"
  list="${current#--load-extension=}"
  kept=()
  if [[ -n $list ]]; then
    IFS=, read -ra entries <<<"$list"
    for entry in "${entries[@]}"; do
      [[ $entry == "$EXTENSION" || -z $entry ]] || kept+=("$entry")
    done
  fi
  (( UNINSTALL )) || kept+=("$EXTENSION")
  joined="$(IFS=,; echo "${kept[*]:-}")"
  temp="$(mktemp "$FLAGS.XXXXXX")"
  replaced=0
  # The list keeps its place in the file; a file without one gains it last.
  while IFS= read -r line || [[ -n $line ]]; do
    if [[ $line == --load-extension=* && $replaced == 0 ]]; then
      replaced=1
      [[ -z $joined ]] || echo "--load-extension=$joined"
    else
      echo "$line"
    fi
  done < "$FLAGS" > "$temp"
  (( replaced )) || [[ -z $joined ]] || echo "--load-extension=$joined" >> "$temp"
  if cmp -s "$temp" "$FLAGS"; then
    rm -f "$temp"
  else
    cp "$FLAGS" "$FLAGS.bak.$(date +%s)"
    mv "$temp" "$FLAGS"
    echo "Updated $FLAGS"
  fi
fi

if (( UNINSTALL )); then
  echo "Done. Restart the browser."
else
  cat <<NOTE
Done. Restart Chromium and "Add to Omameme" appears when you right-click a
picture, video, or link.

Other Chromium-family browsers: open chrome://extensions, turn on Developer
mode, choose "Load unpacked", and pick
  $EXTENSION
Firefox: open about:debugging, "This Firefox", "Load Temporary Add-on", and
pick manifest.json in that folder. Firefox forgets temporary add-ons when it
closes; keeping it needs a signed build.
NOTE
fi
