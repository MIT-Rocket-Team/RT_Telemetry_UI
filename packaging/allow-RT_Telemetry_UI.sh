#!/bin/sh
# RT_Telemetry_UI v@VERSION@. Run after copying the app from the DMG.
# This clears all removable extended attributes, including quarantine, in this bundle.
set -eu

if [ "$#" -gt 1 ]; then
    echo 'Usage: sh "Allow App.command" [path/to/RT_Telemetry_UI.app]' >&2
    exit 2
fi
app=${1-/Applications/RT_Telemetry_UI.app}
app=${app%/}
case "$app" in
    /*) ;;
    *) app="$PWD/$app" ;;
esac
if [ "${app##*/}" != RT_Telemetry_UI.app ] || [ ! -d "$app" ] || [ -L "$app" ]; then
    echo 'Choose the actual RT_Telemetry_UI.app bundle copied from the DMG.' >&2
    exit 1
fi

# Validate the release itself. An ad hoc signature alone cannot identify its publisher.
verify() {
    /usr/bin/codesign --verify --deep --strict \
        -R '=identifier "edu.mit.rocketteam.gncmonitor.v0a" and cdhash H"@CDHASH@"' "$app"
}
if ! verify; then
    echo 'Expected the unmodified v@VERSION@ build. No attributes changed.' >&2
    exit 1
fi

printf 'Clearing extended attributes from %s\n' "$app"
# -s acts on symlinks themselves, keeping their destinations outside the operation.
if ! /usr/bin/xattr -r -c -s "$app"; then
    echo 'Retrying with administrator permissions.' >&2
    verify
    /usr/bin/sudo /usr/bin/xattr -r -c -s "$app"
fi
verify
echo 'Done. Open RT_Telemetry_UI from Applications. You can now close Terminal.'
