#!/usr/bin/env python3
"""Sandbox entrypoint for predicted-crypto-race-02 (MPPM gamma=10 race).

Copies PREDICTED.json byte-identically to /output/PREDICTED.json.
Source resolution, in order:
  1. /bot/PREDICTED.json
  2. PREDICTED.json next to this file
  3. PREDICTED.json in the current working directory
If /output cannot be created or written, falls back to ./output/.
Stdlib only. Deterministic. No network. No secrets.
"""

import sys
from pathlib import Path


def find_source():
    """Return the first existing PREDICTED.json path, or None."""
    candidates = [
        Path("/bot/PREDICTED.json"),
        Path(__file__).resolve().parent / "PREDICTED.json",
        Path.cwd() / "PREDICTED.json",
    ]
    seen = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        if cand.is_file():
            return cand
    return None


def main():
    src = find_source()
    if src is None:
        print("PREDICTED.json not found in /bot, script dir, or cwd", file=sys.stderr)
        return 1

    data = src.read_bytes()

    dest_dir = Path("/output")
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / "PREDICTED.json"
        dest.write_bytes(data)
    except OSError:
        dest_dir = Path.cwd() / "output"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / "PREDICTED.json"
        dest.write_bytes(data)

    # Byte-identical guarantee: verify what landed matches the source.
    if dest.read_bytes() != data:
        print("verification failed: output differs from source", file=sys.stderr)
        return 1

    print(f"copied {src} -> {dest} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
