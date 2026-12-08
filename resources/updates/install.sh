#!/bin/sh
# All paths are supplied by the running application, outside the shell source.
set -eu
work=$RT_UPDATE_DIR
app=$RT_UPDATE_TARGET
new="$work/RT_Telemetry_UI.app"
old="$work/previous.app"

fail() {
    /usr/bin/osascript -e 'display alert "Telemetry UI update failed" message "Check that the app is writable and close other instances before retrying."'
    exit 1
}

remaining=60
while kill -0 "$RT_UPDATE_PID" 2>/dev/null; do
    [ "$remaining" -gt 0 ] || fail
    sleep 1
    remaining=$((remaining - 1))
done
[ -d "$new" ] && [ -d "$app" ] && [ ! -e "$old" ] || fail
/bin/mv "$app" "$old" || fail
if ! /bin/mv "$new" "$app"; then
    /bin/mv "$old" "$app"
    fail
fi
if ! /usr/bin/open -n "$app"; then
    /bin/mv "$app" "$new"
    /bin/mv "$old" "$app"
    fail
fi
/bin/rm -rf "$old"
[ ! -d "$work/image" ] || /bin/rmdir "$work/image"
/bin/rmdir "$work"
