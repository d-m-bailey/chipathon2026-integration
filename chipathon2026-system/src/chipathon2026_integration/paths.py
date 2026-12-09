"""Source-checkout paths resolved independently of the invoking directory.

Use an editable installation to retain access to repository build tools.
"""
from pathlib import Path

SYSTEM_ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_ROOT = SYSTEM_ROOT.parent
PADRING_EXECUTABLE = REPOSITORY_ROOT / 'build' / 'padring'
LVS_ROOT = REPOSITORY_ROOT / 'build' / 'tools' / 'extra_be_checks'
