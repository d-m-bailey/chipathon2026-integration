from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from .errors import IntegrationError
from .fullchip import load_chip_request
from .lvs import resolve_project_data


SYSTEM_ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_ROOT = SYSTEM_ROOT.parent


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Generate only the project/block-variant DEF pairs listed in an integration YAML"
    )
    p.add_argument("integration_yaml", type=Path)
    p.add_argument("--base-chip", type=Path)
    p.add_argument("--data-root", type=Path, default=Path("data"))
    p.add_argument("--output-dir", type=Path, default=Path("build/padframes"))
    p.add_argument("--template", type=Path, default=SYSTEM_ROOT / "padring_template.cfg")
    p.add_argument("--padring", type=Path, default=REPOSITORY_ROOT / "build/padring")
    p.add_argument("--pdk-root", type=Path, default=Path("/foss/pdks"))
    p.add_argument("--pdk", default="gf180mcuD")
    p.add_argument("--tech-pdk", type=Path)
    p.add_argument("--klayout", default="klayout")
    p.add_argument("--def-dbu", type=float, default=0.005)
    p.add_argument("--outline-layer", type=int, default=0)
    p.add_argument("--outline-datatype", type=int, default=0)
    p.add_argument("--make", default="make", dest="make_program")
    return p


def build_command(args: argparse.Namespace, teams: list[str]) -> list[str]:
    tech_pdk = args.tech_pdk or args.pdk_root / args.pdk
    return [
        args.make_program,
        "-f", str(SYSTEM_ROOT / "Makefile.padframe"),
        *[f"project-def-{team}" for team in teams],
        *([f"BLOCK_DATA={os.environ['CHIPATHON_BLOCK_DATA']}"]
          if os.environ.get("CHIPATHON_BLOCK_DATA") else []),
        f"DATA_ROOT={args.data_root}",
        f"OUTPUT_DIR={args.output_dir}",
        f"TEMPLATE={args.template}",
        f"PADRING={args.padring}",
        f"PDK_ROOT={args.pdk_root}",
        f"PDK={args.pdk}",
        f"TECH_PDK={tech_pdk}",
        f"KLAYOUT={args.klayout}",
        f"DEF_DBU={args.def_dbu}",
        f"PROJECT_OUTLINE_LAYER={args.outline_layer}",
        f"PROJECT_OUTLINE_DATATYPE={args.outline_datatype}",
    ]


def input_fingerprint(args, chip, project) -> dict:
    info, lvs, gds = resolve_project_data(args.data_root, project.team)
    tech = args.tech_pdk or args.pdk_root / args.pdk
    paths = [info, lvs, gds, args.template, SYSTEM_ROOT / 'Makefile.padframe', args.padring]
    paths.extend(sorted(tech.rglob('*.lef')))
    paths.extend(sorted(tech.rglob('*.lyp')))
    # Only modules involved in canonical DEF/interface generation.
    generator_modules = ('cli.py', 'virtual_def.py', 'lef.py', 'defparse.py',
                         'padring_cfg.py', 'padring_runner.py', 'info.py',
                         'constants.py', 'block_data.py', 'signal_names.py',
                         'interface_stubs.py', 'fullchip.py')
    paths.extend(SYSTEM_ROOT / 'src/chipathon2026_integration' / name for name in generator_modules)
    paths.append(SYSTEM_ROOT / 'scripts/measure_project_gds.py')
    return {'files': {str(path.resolve()): hashlib.sha256(path.read_bytes()).hexdigest()
                      for path in paths if path.is_file()},
            'variant': project.variant, 'geometry': repr(chip.base_chip.variant(project.variant)),
            'options': {key: str(getattr(args, key)) for key in
                        ('def_dbu', 'outline_layer', 'outline_datatype', 'klayout', 'pdk', 'pdk_root', 'tech_pdk')}}


def output_hashes(paths):
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def rebuild_reasons(previous, fingerprint, outputs):
    if not previous:
        return ['no valid build fingerprint']
    old_inputs = previous.get('inputs', {})
    reasons = []
    for key, value in fingerprint.items():
        if key == 'files':
            # Old stamps contain broad repo/base/table dependencies. Compare
            # only dependencies still relevant to this selected team/variant.
            old_files = old_inputs.get('files', {})
            reasons.extend(f'input changed: {path}' for path, digest in value.items()
                           if old_files.get(path) != digest)
        elif old_inputs.get(key) != value:
            reasons.append(f'{key} changed')
    old_outputs = previous.get('outputs', {})
    for path in outputs:
        if not path.is_file():
            reasons.append(f'missing output: {path}')
        elif old_outputs.get(str(path)) != hashlib.sha256(path.read_bytes()).hexdigest():
            reasons.append(f'output changed: {path}')
    return reasons


def write_stamp(stamp, fingerprint, outputs):
    temporary = stamp.with_suffix('.tmp')
    temporary.write_text(json.dumps({'inputs': fingerprint, 'outputs': output_hashes(outputs)}, indent=2) + '\n')
    temporary.replace(stamp)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        chip = load_chip_request(args.integration_yaml, base_chip_override=args.base_chip)
        for project in chip.projects:
            pair = f'{project.team}/{project.variant}'
            root = args.output_dir / project.team / 'project_defs' / project.variant
            outputs = [root / f'{project.team}_{project.variant}.def',
                       root / f'{project.team}_{project.variant}_interface.yaml',
                       root / f'{project.team}_{project.variant}_stub.v',
                       root / f'{project.team}_{project.variant}_stub.spice']
            stamp = root / '.def_build.json'
            fingerprint = input_fingerprint(args, chip, project)
            previous = None
            if stamp.is_file():
                try:
                    previous = json.loads(stamp.read_text())
                except ValueError:
                    pass
            reasons = rebuild_reasons(previous, fingerprint, outputs)
            if not reasons:
                if previous.get('inputs') != fingerprint:
                    write_stamp(stamp, fingerprint, outputs)
                print(f'Project DEF up to date: {pair}')
                continue
            print(f'Generating project DEF: {pair}', flush=True)
            for reason in reasons:
                print(f'  Reason: {reason}', flush=True)
            stamp.unlink(missing_ok=True)
            subprocess.run(build_command(args, [pair]), text=True, check=True)
            if not all(path.is_file() for path in outputs):
                raise IntegrationError(f'Project DEF generation did not produce the DEF/interface/stub files: {pair}')
            # A newly built padring executable can change the input fingerprint.
            fingerprint = input_fingerprint(args, chip, project)
            write_stamp(stamp, fingerprint, outputs)
        print(f'Project DEFs ready under {args.output_dir}')
        return 0
    except (IntegrationError, OSError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
