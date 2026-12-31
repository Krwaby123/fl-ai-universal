#!/bin/sh
# Read-only POSIX check. Do not depend on Python, a package manager, or shell aliases.
status=0
if git --version >/dev/null 2>&1; then
    echo '[GIT=OK]'
else
    echo '[GIT=MISSING] Git is unavailable.'
    status=1
fi

for runner in python3 python; do
    if command -v "$runner" >/dev/null 2>&1 &&
       result=$("$runner" -I -B -X utf8 -c 'import sys; print("ready" if sys.version_info >= (3, 9) else "old")' 2>/dev/null) &&
       [ "$result" = ready ]; then
        echo "[PYTHON=$runner]"
        exit "$status"
    fi
done
echo '[PYTHON=MISSING] Need a working Python 3.9+ (python3 or python). No settings changed.'
exit 1
