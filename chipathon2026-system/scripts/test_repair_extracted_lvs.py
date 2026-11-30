#!/usr/bin/env python3
"""Temporarily test top-level extracted-SPICE repair without re-extraction.

This script intentionally imports the production parser and repair routine so
the test performs exactly the same netlist modification as the LVS runner.
It is a temporary developer utility and is not installed as an entry point.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys


SYSTEM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SYSTEM_ROOT / "src"))

from chipathon2026_integration.errors import ConfigError  # noqa: E402
from chipathon2026_integration.fullchip_lvs import (  # noqa: E402
    _repair_extracted_top_netlist,
    _top_merge_short_groups,
)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description=(
            "Run check_extraction and repair an existing top-level "
            "*.layout.spice file without running extraction"
        )
    )
    result.add_argument("ext_dir", type=Path, help="existing extraction directory")
    result.add_argument(
        "--top-layout",
        help="extracted top-cell name (default: infer from the sole *.layout.spice file)",
    )
    result.add_argument(
        "--lvs-root",
        type=Path,
        help="extra_be_checks checkout (default: $LVS_ROOT or build/tools/extra_be_checks)",
    )
    return result


def infer_top_layout(ext_dir: Path) -> str:
    candidates = sorted(
        path for path in ext_dir.glob("*.layout.spice")
        if not path.name.endswith(".org.layout.spice")
    )
    if len(candidates) != 1:
        raise ConfigError(
            "cannot infer TOP_LAYOUT; expected exactly one non-backup "
            f"*.layout.spice file in {ext_dir}, found {len(candidates)}"
        )
    return candidates[0].name.removesuffix(".layout.spice")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    ext_dir = args.ext_dir.resolve()
    if not ext_dir.is_dir():
        print(f"ERROR: extraction directory not found: {ext_dir}", file=sys.stderr)
        return 1

    top_layout = args.top_layout or infer_top_layout(ext_dir)
    lvs_root = args.lvs_root
    if lvs_root is None:
        configured = os.environ.get("LVS_ROOT")
        lvs_root = Path(configured) if configured else Path("build/tools/extra_be_checks")
    lvs_root = lvs_root.resolve()
    checker = lvs_root / "check_extraction"
    if not checker.is_file():
        print(f"ERROR: check_extraction not found: {checker}", file=sys.stderr)
        return 1

    try:
        checked = subprocess.run(
            [str(checker), str(ext_dir)],
            text=True,
            capture_output=True,
            check=False,
        )
        if checked.stdout:
            print(checked.stdout, end="")
        if checked.stderr:
            print(checked.stderr, end="", file=sys.stderr)
        if checked.returncode:
            print(
                f"ERROR: check_extraction returned {checked.returncode}",
                file=sys.stderr,
            )
            return checked.returncode

        groups = _top_merge_short_groups(checked.stdout, top_layout)
        repair = _repair_extracted_top_netlist(ext_dir, top_layout, groups)
    except (ConfigError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Top layout: {top_layout}")
    print(f"Backup action: {repair['backup_action']}")
    print(f"Backup: {repair['backup']}")
    print(f"Modified netlist: {repair['netlist']}")
    print(
        "Added ports: "
        + (", ".join(repair["added_ports"]) if repair["added_ports"] else "none")
    )
    if repair["added_resistors"]:
        print("Added zero-ohm resistors:")
        for resistor in repair["added_resistors"]:
            print(f"  {resistor}")
    else:
        print("Added zero-ohm resistors: none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
