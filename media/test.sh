#!/usr/bin/env bash
# Runs the invariant tests of media/md.py with the same Python packages as media/md.sh.
exec uv run --quiet --with pyyaml --with pillow --with playwright --with pymupdf python -m unittest discover -s "$(dirname "$0")/tests" -t "$(dirname "$0")/tests" "$@"
