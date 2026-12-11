#!/usr/bin/env bash
# Runs media/md.py (which imports lecture/hd.py) with the Python packages it needs (PyYAML, Pillow, Playwright, PyMuPDF).
exec uv run --quiet --with pyyaml --with pillow --with playwright --with pymupdf python "$(dirname "$0")/md.py" "$@"
