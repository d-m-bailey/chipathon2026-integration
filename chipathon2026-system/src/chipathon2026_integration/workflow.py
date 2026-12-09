"""Reviewable staging and ordered integration/check orchestration."""
from __future__ import annotations

import argparse
import codecs
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys

import yaml

from .errors import IntegrationError
from .fullchip import load_chip_request
from .paths import REPOSITORY_ROOT
from .block_data import BLOCK_DATA_PATH, BLOCK_VARIANTS, load_block_variants


def expand_environment(argument: str) -> str:
    """Expand environment references once, preserving each argv boundary."""
    def replace(match):
        name = match.group('braced') or match.group('plain')
        value = os.environ.get(name)
        if not value:
            raise ValueError(f'Required environment variable is unset or empty: {name}')
        # Workflow placeholders are substituted later; environment values are literal.
        return value.replace('{', '{{').replace('}', '}}')
    return re.sub(r'\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|\$(?P<plain>[A-Za-z_][A-Za-z0-9_]*)', replace, argument)


def snapshot(root: Path) -> dict[str, str]:
    result = {}
    if root.exists():
        for path in sorted(root.rglob('*')):
            if path.is_symlink():
                raise ValueError(f'Symlinks are not accepted: {path}')
            if path.is_file() and path.name != '.DS_Store':
                result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def save(path: Path, value: dict) -> None:
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def commands(config: dict, phase: str, values: dict, run: Path, state: dict) -> None:
    templates = config['commands'].get(phase)
    if not templates or not isinstance(templates, list):
        raise ValueError(f'commands.{phase} must be a nonempty list of argv lists')
    for index, template in enumerate(templates):
        if not isinstance(template, list) or not template or not all(isinstance(a, str) for a in template):
            raise ValueError(f'commands.{phase}: expected argv lists, without shell syntax')
        argv = [arg.format_map(values) for arg in template]
        key = f'{phase}-{values.get("chip", "")}-{values.get("team", "")}-{index}'
        if state['steps'].get(key, {}).get('returncode') == 0:
            continue
        log = run / f'{key}.log'
        state['steps'][key] = {'argv': argv, 'status': 'running', 'log': str(log)}
        save(run / 'state.json', state)
        print(f'Running {key}; log: {log}', flush=True)
        with log.open('wb') as output:
            with subprocess.Popen(
                argv, cwd=config['_cwd'], stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env={**os.environ, 'PYTHONUNBUFFERED': '1'},
            ) as process:
                decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
                try:
                    while chunk := process.stdout.read1(8192):
                        output.write(chunk)
                        output.flush()
                        sys.stdout.write(decoder.decode(chunk))
                        sys.stdout.flush()
                    sys.stdout.write(decoder.decode(b'', final=True))
                    sys.stdout.flush()
                    returncode = process.wait()
                except BaseException:
                    process.kill()
                    process.wait()
                    raise
        state['steps'][key].update(returncode=returncode, status='pass' if returncode == 0 else 'fail')
        save(run / 'state.json', state)
        if returncode:
            raise ValueError(f'{key} failed ({returncode}); see {log}')


def execute(args) -> None:
    config_path = args.config.resolve()
    config = yaml.safe_load(config_path.read_text())
    config['_cwd'] = str(config_path.parent)
    for phase, templates in config['commands'].items():
        if (not isinstance(templates, list) or not templates
                or any(not isinstance(command, list) or not command
                       or not all(isinstance(arg, str) for arg in command)
                       for command in templates)):
            raise ValueError(f'commands.{phase}: expected nonempty argv lists')
        config['commands'][phase] = [[expand_environment(arg) for arg in command]
                                     for command in templates]
    chip_entries = config.get('chips')
    if not isinstance(chip_entries, list) or not chip_entries:
        raise ValueError('chips must be a nonempty list of config references')
    base_override = config.get('base_chip')
    if base_override is not None:
        if not isinstance(base_override, str) or not base_override.strip():
            raise ValueError('base_chip must be a nonempty path')
        base_override = (config_path.parent / base_override).resolve()
    repo_list = (config_path.parent / config.get('repo_list', 'repo.list')).resolve()
    block_data = (config_path.parent / config.get('block_data', str(BLOCK_DATA_PATH.resolve()))).resolve()
    variants = load_block_variants(block_data)
    chips = []
    referenced_hashes = {str(block_data): hashlib.sha256(block_data.read_bytes()).hexdigest()}
    if 'repo_list' in config:
        referenced_hashes[str(repo_list)] = hashlib.sha256(repo_list.read_bytes()).hexdigest()
    for entry in chip_entries:
        if not isinstance(entry, dict) or set(entry) != {'config'}:
            raise ValueError('Each chips entry must contain only config; name and projects come from the chip YAML')
        chip_path = (config_path.parent / entry['config']).resolve()
        original_variants = dict(BLOCK_VARIANTS)
        try:
            BLOCK_VARIANTS.clear()
            BLOCK_VARIANTS.update(variants)
            chip = load_chip_request(chip_path, base_chip_override=base_override)
        finally:
            BLOCK_VARIANTS.clear()
            BLOCK_VARIANTS.update(original_variants)
        if any(existing['name'] == chip.name for existing in chips):
            raise ValueError(f'Duplicate chip name: {chip.name}')
        chips.append(dict(config=str(chip_path), name=chip.name, base_chip=str(chip.base_chip.path),
                          projects=[project.team for project in chip.projects]))
        for path in (chip_path, chip.base_chip.path):
            referenced_hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    config['chips'] = chips
    data = (config_path.parent / config.get('data_root', 'data')).resolve()
    staging = (config_path.parent / config.get('staging_root', 'integration-data')).resolve()
    run = args.run.resolve()
    if data == staging or data in staging.parents or staging in data.parents:
        raise ValueError('Download and staging roots must be separate, non-nested directories')
    if any(root == run or root in run.parents for root in (data, staging)):
        raise ValueError("Run records must be outside download and staging roots")
    run.mkdir(parents=True, exist_ok=True)
    lock = run / '.lock'
    # Exclusive creation also protects against overlapping prepare/stage/build commands.
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        state_path = run / 'state.json'
        state = json.loads(state_path.read_text()) if state_path.exists() else {'steps': {}}
        identity = hashlib.sha256(config_path.read_bytes() + json.dumps(referenced_hashes, sort_keys=True).encode()
                                  + json.dumps(config['commands'], sort_keys=True).encode()).hexdigest()
        if state.get('config_hash', identity) != identity:
            raise ValueError('Workflow configuration changed; start a new run')
        state['config_hash'] = identity
        values = dict(data_root=str(data), staging_root=str(staging), run_root=str(run),
                      repo_root=str(REPOSITORY_ROOT), repo_list=str(repo_list), block_data=str(block_data))
        if args.action == 'prepare':
            if 'candidates' in state:
                raise ValueError('This run is already prepared; use a new run directory')
            commands(config, 'download', values, run, state)
            commands(config, 'audit', values, run, state)
            candidates, baseline = snapshot(data), snapshot(staging)
            # Operational metadata/history are not participant staging inputs.
            candidates = {k: v for k, v in candidates.items()
                          if not k.startswith(('.history/', '.download_logs/')) and k not in ('download_manifest.json', 'download.report')}
            changes = {k: {'candidate': candidates.get(k), 'staged': baseline.get(k)}
                       for k in sorted(candidates.keys() | baseline.keys())
                       if candidates.get(k) != baseline.get(k)}
            state.update(candidates=candidates, baseline=baseline, changes=changes)
            save(run / 'state.json', state)
            save(run / 'selection.json', {'files': []})
            print(f'Review {run / "state.json"}; list approved paths in {run / "selection.json"}')
        elif args.action == 'stage':
            if state.get('staged_hashes') is not None:
                raise ValueError('Run already staged')
            selection = json.loads((run / 'selection.json').read_text())['files']
            if not selection or len(selection) != len(set(selection)):
                raise ValueError('Select a nonempty list of unique changed relative paths')
            if snapshot(staging) != state['baseline']:
                raise ValueError('Staging changed since review; prepare a new run')
            for name in selection:
                if name not in state['changes']:
                    raise ValueError(f'Not a reviewed changed path: {name}')
                expected = state['changes'][name]['candidate']
                source = data / name
                if source.is_symlink() or (hashlib.sha256(source.read_bytes()).hexdigest() if source.exists() else None) != expected:
                    raise ValueError(f'Candidate changed since review: {name}')
            shutil.copytree(staging, run / 'staging-before', dirs_exist_ok=False) if staging.exists() else (run / 'staging-before').mkdir()
            try:
                for name in selection:
                    target = staging / name
                    if state['changes'][name]['candidate'] is None:
                        target.unlink()
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(data / name, target)
            except BaseException:
                if staging.exists():
                    shutil.rmtree(staging)
                shutil.copytree(run / 'staging-before', staging)
                raise
            state.update(selected=selection, staged_hashes=snapshot(staging))
            save(state_path, state)
        else:
            if 'staged_hashes' not in state or snapshot(staging) != state['staged_hashes']:
                raise ValueError('Stage reviewed changes first; staged files must remain unchanged')
            known_teams = {team for chip in config['chips'] for team in chip['projects']}
            teams = set()
            for name in state['selected']:
                owner = name.split('/')[0]
                if owner == 'export_control':
                    matches = [team for team in known_teams if Path(name).name.startswith(team + '_')]
                    if len(matches) != 1:
                        raise ValueError(f'Cannot determine export document owner: {name}')
                    owner = matches[0]
                teams.add(owner)
            affected = [chip for chip in config['chips'] if teams.intersection(chip['projects'])]
            covered = {team for chip in affected for team in chip['projects']}
            if teams - covered:
                raise ValueError(f'Selected paths have no chip mapping: {sorted(teams - covered)}')
            for chip in affected:
                values.update(chip=chip['name'], chip_config=str((config_path.parent / chip['config']).resolve()),
                              base_chip=chip['base_chip'])
                commands(config, 'integrate', values, run, state)
            # Complete individual validation before any top-level checks.
            for chip in affected:
                values.update(chip=chip['name'], chip_config=str((config_path.parent / chip['config']).resolve()),
                              base_chip=chip['base_chip'])
                for team in sorted(teams.intersection(chip['projects'])):
                    values['team'] = team
                    commands(config, 'project_drc', values, run, state)
                    commands(config, 'project_lvs', values, run, state)
                values.pop('team', None)
            for chip in affected:
                values.update(chip=chip['name'], chip_config=str((config_path.parent / chip['config']).resolve()),
                              base_chip=chip['base_chip'])
                commands(config, 'top_drc', values, run, state)
                commands(config, 'top_lvs', values, run, state)
            if snapshot(staging) != state['staged_hashes']:
                raise ValueError('A command modified staged inputs; results cannot be accepted')
            state['status'] = 'pass'
            save(state_path, state)
    finally:
        lock.unlink()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'stage', 'build'])
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--run', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        execute(args)
        return 0
    except (IntegrationError, OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
