"""Run project or top-level checks from integration-generated LVS manifests."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

from .errors import IntegrationError
from .fullchip import file_sha256
from .fullchip_lvs import run_lvs, run_project_lvs, ensure_lvs_root, _runtime_layout_path
from .paths import LVS_ROOT
from .lvs import load_lvs_config, resolve_json_variables, resolve_project_data


def write_drc_status(output, outcome, **details):
    output.mkdir(parents=True, exist_ok=True)
    (output / 'drc-status.json').write_text(json.dumps({'outcome': outcome, **details}, indent=2) + '\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('check', choices=['drc', 'lvs'])
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--config', type=Path, help='standalone modified project LVS config')
    parser.add_argument('--lvs-root', type=Path)
    parser.add_argument('--data-root', type=Path)
    parser.add_argument('--pdk-root', type=Path)
    parser.add_argument('--pdk')
    parser.add_argument('--team', help='omit for top-level validation')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--klayout', default='klayout')
    parser.add_argument('--decks', help='override rule tags (projects: all,-cup,-density,-dummy; top level: all,-cup)')
    args = parser.parse_args(argv)
    layout = None
    try:
        if args.config is not None:
            if args.check != 'lvs':
                raise ValueError('--config is for standalone LVS')
            standalone = load_lvs_config(args.config)
            manifest = {'hashes': {str(args.config): file_sha256(args.config)},
                        'environment': {'LVS_ROOT': str((args.lvs_root or Path(standalone.get('LVS_ROOT', LVS_ROOT))).resolve()),
                                        'PDK_ROOT': str(Path(args.pdk_root or standalone.get('PDK_ROOT', os.environ.get('PDK_ROOT', '/foss/pdks'))).resolve()),
                                        'PDK': args.pdk or standalone.get('PDK', os.environ.get('PDK', 'gf180mcuD'))}}
        elif args.data_root is not None:
            if args.check != 'drc' or not args.team or not args.pdk_root or not args.pdk:
                raise ValueError('Staged DRC requires --team, --pdk-root and --pdk')
            _, project_config, project_layout = resolve_project_data(args.data_root.resolve(), args.team)
            layout = project_layout.resolve()
            manifest = {'hashes': {}, 'project_configs': [str(project_config)],
                        'environment': {'PDK_ROOT': str(args.pdk_root.resolve()), 'PDK': args.pdk}}
        elif args.manifest is not None:
            manifest = json.loads(args.manifest.read_text())
        else:
            raise ValueError('--manifest, --config, or --data-root is required')
        for name, digest in manifest['hashes'].items():
            if file_sha256(Path(name)) != digest:
                raise ValueError(f'Integration input changed: {name}')
        env = manifest['environment'].copy()
        if args.config is not None:
            config = args.config.resolve()
        elif args.data_root is not None:
            config = project_config
        elif args.team:
            matches = [Path(p) for p in manifest['project_configs']
                       if Path(p).name.casefold() == f'{args.team}_lvs_config.json'.casefold()]
            if len(matches) != 1:
                raise ValueError(f'Expected one generated project config for {args.team}')
            config = matches[0]
        else:
            config = Path(manifest['top_config'])
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=True)
        # Separate extraction directories prevent project and top-level collisions.
        for key, child in [('WORK_ROOT', 'work'), ('LOG_ROOT', 'logs'), ('SIGNOFF_ROOT', 'signoff')]:
            env[key] = str(output / child)
        if args.check == 'lvs':
            ensure_lvs_root(Path(env['LVS_ROOT']))
            runner = run_project_lvs if args.config is not None or args.team else run_lvs
            options = {} if runner is run_project_lvs else {'force_extraction': True}
            return runner(config, Path(env['LVS_ROOT']), Path(env['WORK_ROOT']),
                           Path(env['LOG_ROOT']), Path(env['SIGNOFF_ROOT']),
                           Path(env['PDK_ROOT']), env['PDK'], environment=env, **options)
        resolved = resolve_json_variables({**env, **load_lvs_config(config)},
                                          uprj_root=str((args.data_root / args.team).resolve())
                                          if args.data_root else None)
        # Integration discovery already normalizes bare, ./ and UPRJ_ROOT paths.
        # Reuse that exact staged layout instead of resolving bare paths against cwd.
        layout = project_layout.resolve() if args.data_root is not None else _runtime_layout_path(resolved, {**os.environ, **env})
        top = resolved['TOP_LAYOUT'] if args.team else manifest['chip_name']
        if '$' in str(layout) or '$' in top or not layout.is_file():
            raise ValueError(f'Unresolved or missing DRC layout: {layout}, {top}')
        deck = Path(env['PDK_ROOT']) / env['PDK'] / 'libs.tech/klayout/tech/drc/gf180mcu.drc'
        report = output / 'drc.lyrdb'
        report.unlink(missing_ok=True)
        decks = args.decks if args.decks is not None else ('all,-cup,-density,-dummy' if args.team else 'all,-cup')
        command = [args.klayout, '-b', '-r', str(deck), '-rd', f'input={layout}',
                   '-rd', f'topcell={top}', '-rd', f'decks={decks}', '-rd', f'report={report}']
        status = subprocess.run(command, env={**os.environ, **env, 'QT_QPA_PLATFORM': 'offscreen'}).returncode
        if status:
            write_drc_status(output, 'execution_error', returncode=status, gds_file=str(layout))
            return 2
        tree = ET.parse(report)
        count = len(tree.findall('.//items/item'))
        write_drc_status(output, 'violations' if count else 'passed', violations=count, report=str(report), gds_file=str(layout))
        print(f'DRC violations: {count}; report: {report}')
        return 1 if count else 0
    except (IntegrationError, OSError, ValueError, KeyError, ET.ParseError, subprocess.CalledProcessError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        if args.check == 'drc':
            try:
                write_drc_status(args.output.resolve(), 'execution_error', error=str(exc),
                                 gds_file=str(layout) if layout is not None else None)
            except OSError:
                pass
            return 2
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
