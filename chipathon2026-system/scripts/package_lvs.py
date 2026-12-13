#!/usr/bin/env python3
"""Run the LVS dependency archiver without an installed package."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from chipathon2026_integration.package_lvs import main

if __name__ == '__main__':
    raise SystemExit(main())
