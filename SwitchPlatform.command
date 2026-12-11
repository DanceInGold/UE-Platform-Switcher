#!/bin/sh
# UE Platform Switcher - macOS launcher. Double-click it, or run: sh SwitchPlatform.command
DIR=$(cd "$(dirname "$0")" && pwd) || exit 1

# Use an installed Python 3 if there is one.
if python3 -c "" >/dev/null 2>&1; then
    exec python3 "$DIR/SwitchPlatform.py" "$@"
fi

# Otherwise use the Python that ships with Unreal Engine.
for PY in "/Users/Shared/Epic Games"/UE_*/Engine/Binaries/ThirdParty/Python3/Mac/bin/python3; do
    if [ -x "$PY" ]; then
        exec "$PY" "$DIR/SwitchPlatform.py" "$@"
    fi
done

echo "Python 3 was not found."
echo "Install the Xcode Command Line Tools (xcode-select --install) and run this again."
exit 1
