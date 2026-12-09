#!/usr/bin/env python3
"""Compatibility entry point for the installed Chipathon project audit."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chipathon2026_integration import gds_project_audit as audit

if __name__ == "__main__":
    raise SystemExit(audit.main())
else:
    sys.modules[__name__] = audit
