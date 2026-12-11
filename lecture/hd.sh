#!/usr/bin/env bash
# Runs pipeline/hd.py with the Python packages it needs (PyYAML, Pillow, Playwright, PyMuPDF).
exec uv run --quiet --with pyyaml --with pillow --with playwright --with pymupdf python "$(dirname "$0")/hd.py" "$@"
