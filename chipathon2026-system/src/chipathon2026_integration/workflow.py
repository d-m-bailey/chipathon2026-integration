"""Reviewable staging and ordered integration/check orchestration."""
from __future__ import annotations

import argparse
import codecs
from contextlib import contextmanager, ExitStack
import fcntl
import socket
import difflib
import hashlib
from itertools import islice
from collections import Counter
import xml.etree.ElementTree as ET
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml

from .errors import IntegrationError
from .fullchip import load_chip_request
from .paths import REPOSITORY_ROOT
from .layout_hash import content_sha256, layout_sha256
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


def participant_path(name: str) -> bool:
    return (not name.startswith(('.history/', '.download_logs/'))
            and name not in ('download_manifest.json', 'download.report', 'audit.csv'))


def available_candidate(name: str, unavailable: set[str], referenced: set[str] | None = None) -> bool:
    owner = name.split('/')[0]
    if not participant_path(name) or owner.endswith('_failed') or owner in unavailable:
        return False
    if referenced is not None:
        if owner == 'export_control':
            if not any(Path(name).name.startswith(team + '_') for team in referenced):
                return False
        elif owner not in referenced:
            return False
    return not (owner == 'export_control' and any(Path(name).name.startswith(team + '_') for team in unavailable))


def unavailable_projects(data: Path) -> set[str]:
    path = data / 'download_manifest.json'
    if not path.exists():
        return set()
    return {entry['team'] for entry in json.loads(path.read_text()).get('failures', [])}


def snapshot(root: Path) -> dict[str, str]:
    result = {}
    if root.exists():
        for path in sorted(root.rglob('*')):
            if path.is_symlink():
                raise ValueError(f'Symlinks are not accepted: {path}')
            if path.is_file() and path.name != '.DS_Store':
                result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def scoped_staging_hashes(hashes, config):
    referenced = {team for chip in config['chips'] for team in chip['projects']}
    return {name: digest for name, digest in hashes.items()
            if available_candidate(name, set(), referenced)}


def staging_snapshot(staging, config):
    """Read only this workflow's project trees and associated export documents."""
    referenced = {team for chip in config['chips'] for team in chip['projects']}
    result = {}
    for team in sorted(referenced):
        root = staging / team
        if root.is_symlink():
            raise ValueError(f'Symlinks are not accepted: {root}')
        result.update({f'{team}/{name}': digest for name, digest in snapshot(root).items()})
    exports = staging / 'export_control'
    if exports.is_symlink():
        raise ValueError(f'Symlinks are not accepted: {exports}')
    if exports.is_dir():
        for path in sorted(exports.rglob('*')):
            name = path.relative_to(staging).as_posix()
            if not available_candidate(name, set(), referenced):
                continue
            if path.is_symlink():
                raise ValueError(f'Symlinks are not accepted: {path}')
            if path.is_file() and path.name != '.DS_Store':
                result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


STATE_LOCK = threading.RLock()


def save(path: Path, value: dict) -> None:
    with STATE_LOCK:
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
        if phase != 'project_defs' and state['steps'].get(key, {}).get('returncode') == 0:
            continue
        log = run / f'{key}.log'
        with STATE_LOCK:
            state['steps'][key] = {'argv': argv, 'status': 'running', 'log': str(log)}
            save(run / 'state.json', state)
        if not config.get('_quiet'):
            print(f'Running {key}; log: {log}', flush=True)
        parallel_audit = (phase == 'audit' and config.get('_prepare_audit') and
                          Path(argv[0]).name == 'chipathon-audit')
        with ExitStack() as progress:
            process_options = {}
            if parallel_audit:
                from .audit_parallel import prepare_audit_progress
                argv, process_options = progress.enter_context(prepare_audit_progress(argv, config, values))
            with log.open('wb') as output:
                with subprocess.Popen(
                    argv, cwd=config['_cwd'], stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env={**os.environ, 'PYTHONUNBUFFERED': '1'}, **process_options,
                ) as process:
                    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
                    try:
                        while chunk := process.stdout.read1(8192):
                            output.write(chunk)
                            output.flush()
                            decoded = decoder.decode(chunk)
                            if not config.get('_quiet') and not parallel_audit:
                                sys.stdout.write(decoded)
                                sys.stdout.flush()
                        decoded = decoder.decode(b'', final=True)
                        if not config.get('_quiet') and not parallel_audit:
                            sys.stdout.write(decoded)
                            sys.stdout.flush()
                        returncode = process.wait()
                    except BaseException:
                        process.kill()
                        process.wait()
                        raise
        if parallel_audit and not config.get('_quiet'):
            with log.open(encoding='utf-8', errors='replace') as stream:
                shutil.copyfileobj(stream, sys.stdout)
        with STATE_LOCK:
            state['steps'][key].update(returncode=returncode, status='pass' if returncode == 0 else 'fail')
            save(run / 'state.json', state)
        if returncode:
            message = f'{key} failed ({returncode}); see {log}'
            if phase == 'audit' and config.get('_prepare_audit'):
                print(f'WARNING: {message}; prepare will continue. Staging audits remain required.',
                      flush=True)
            else:
                raise ValueError(message)


def _show_file_diff(name: str, data: Path, staging: Path) -> None:
    before, after = staging / name, data / name
    print(f'\n--- {name} (staged)\n+++ {name} (downloaded)')
    if not before.exists():
        print('New file')
        return
    if not after.exists():
        print('Removed from download')
        return
    limit = 100
    try:
        old, new = before.read_bytes(), after.read_bytes()
        if b'\0' in old or b'\0' in new:
            raise UnicodeError()
        lines = difflib.unified_diff(old.decode('utf-8').splitlines(keepends=True),
                                     new.decode('utf-8').splitlines(keepends=True),
                                     fromfile=str(before), tofile=str(after))
        # Compare complete inputs; consume only enough diff lines for display
        # and one extra line to determine whether a truncation notice is needed.
        shown = list(islice(lines, limit + 1))
        sys.stdout.write(''.join(shown[:limit]))
        print()
        if len(shown) > limit:
            print('Diff truncated: showing the first 100 diff lines. '
                  'Complete files were compared.')
    except UnicodeError:
        print(f'Binary files differ ({before.stat().st_size} -> {after.stat().st_size} bytes)')


def _yes(prompt: str, default: bool = False) -> bool:
    answer = input(prompt + (' [Y/n] ' if default else ' [y/N] ')).strip().casefold()
    return answer in ('y', 'yes') or (not answer and default)


def interactive_selection(state: dict, data: Path, staging: Path, run: Path) -> dict:
    updates = state.get('repository_updates', {})
    # Runs prepared before interactive staging did not capture repo metadata.
    if not updates and (data / 'download_manifest.json').exists():
        manifest = json.loads((data / 'download_manifest.json').read_text())
        for project in manifest.get('projects', []):
            update = dict(project)
            lvs_path = project.get('lvs_config', {}).get('local_path')
            if lvs_path:
                update['lvs_config_path'] = Path(lvs_path).resolve().relative_to(data).as_posix()
            updates[project['team']] = update
    groups = {}
    for name in sorted(state['changes']):
        owner = name.split('/')[0]
        if owner == 'export_control':
            matches = [team for team in updates if Path(name).name.startswith(team + '_')]
            if len(matches) == 1:
                owner = matches[0]
        groups.setdefault(owner, []).append(name)
    selection = {'files': [], 'decisions': {}}
    skip_remaining = False
    for team, paths in groups.items():
        if skip_remaining:
            selection['decisions'][team] = {'mode': 'skip_all', 'files': []}
            continue
        update = updates.get(team, {})
        print(f'\nProject {team}: {update.get("repository", "repository unknown")}')
        print(f'Last repo update: {update.get("commit_date", "unknown")} '
              f'commit {update.get("revision", "unknown")}')
        for name in paths:
            _show_file_diff(name, data, staging)
        while True:
            mode = input('Skip, skip all remaining updates, replace project, merge, select files, or quit? [s/a/r/m/f/q] ').strip().casefold() or 's'
            if mode in ('s', 'a', 'r', 'm', 'f', 'q'):
                break
        if mode == 'q':
            print('Cancelled; staging unchanged.')
            return {'files': [], 'decisions': {}, 'cancelled': True}
        if mode == 'a':
            skip_remaining = True
            selection['skip_all'] = True
            selection['decisions'][team] = {'mode': 'skip_all', 'files': []}
            print('Skipping remaining updates; continuing with current staged data '
                  'and any previously approved changes.')
            continue
        chosen = []
        if mode == 'r':
            chosen = paths.copy()
        elif mode == 'm':
            present = [name for name in paths if state['changes'][name]['candidate'] is not None]
            # Existing participant LVS configuration is normally locally maintained.
            protected = [name for name in present if name in state['baseline']
                         and (Path(name).name == 'lvs_config.json'
                              or name == update.get('lvs_config_path'))]
            chosen = [name for name in present if name not in protected]
            for name in protected:
                if _yes(f'Overwrite locally staged {name}?'):
                    chosen.append(name)
            print('Merge copies candidate files and retains files absent from the download.')
            for index, name in enumerate(chosen, 1):
                print(f'  {index}: {name}')
            while True:
                keep = input('Additional file numbers to preserve (comma-separated; Enter for none): ').strip()
                try:
                    indices = {int(value.strip()) for value in keep.split(',')} if keep else set()
                    if any(index < 1 or index > len(chosen) for index in indices):
                        raise ValueError()
                    break
                except ValueError:
                    print('Enter file numbers from the list.')
            chosen = [name for index, name in enumerate(chosen, 1) if index not in indices]
        elif mode == 'f':
            for name in paths:
                action = 'Delete' if state['changes'][name]['candidate'] is None else 'Copy'
                if _yes(f'{action} {name}?'):
                    chosen.append(name)
        if chosen:
            print('\nProposed changes:')
            for name in chosen:
                action = 'DELETE' if state['changes'][name]['candidate'] is None else 'COPY'
                print(f'  {action} {name}')
            if not _yes(f'Apply these changes for {team}?'):
                chosen = []
        selection['files'].extend(chosen)
        selection['decisions'][team] = {'mode': mode, 'files': chosen}
    save(run / 'selection.json', selection)
    return selection


def selected_project_report(source: Path, destination: Path, data_root: Path, teams) -> Path:
    from .gds_project_audit import parse_download_report
    lines = [f'Data root: {data_root}']
    for record in parse_download_report(source):
        if record.team in teams:
            lines.append(f'{record.team}: {record.repository}')
            lines.extend(f'  {key}: {value}' for key, value in record.fields.items() if key != 'project_root')
    destination.write_text('\n'.join(lines) + '\n')
    return destination


def standalone_project_configs(config, data, run, state, teams, kind):
    from .standalone_lvs import generate_standalone_configs
    from .paths import LVS_ROOT
    lvs_root = LVS_ROOT
    # Honor the same LVS tool override as the integration command.
    for command in config['commands'].get('integrate', []):
        if '--lvs-root' in command:
            lvs_root = Path(command[command.index('--lvs-root') + 1])
            if not lvs_root.is_absolute():
                lvs_root = Path(config['_cwd']) / lvs_root
    manifest = generate_standalone_configs(data, teams, run / kind, lvs_root=lvs_root)
    state[kind] = manifest
    save(run / 'state.json', state)
    ready = sum(project['status'] == 'ready' for project in manifest['projects'].values())
    failed = len(manifest['projects']) - ready
    print(f'{kind}: {ready} ready, {failed} errors; manifest: {run / kind / 'manifest.json'}', flush=True)
    for team, project in manifest['projects'].items():
        if project['status'] == 'error':
            print(f'[{team}] standalone LVS config: {project["error"]}', file=sys.stderr, flush=True)


def audit_staging(config: dict, staging: Path, run: Path, state: dict, values: dict) -> None:
    state['staged_hashes'] = scoped_staging_hashes(state['staged_hashes'], config)
    if staging_snapshot(staging, config) != state['staged_hashes']:
        raise ValueError('Staged inputs changed before audit')
    referenced = {team for chip in config['chips'] for team in chip['projects']}
    standalone_project_configs(config, staging, run, state,
                               [team for team in referenced if (staging / team).is_dir()], 'staged-project-configs')
    defs_config = dict(config)
    defs_config['commands'] = dict(config['commands'])
    if 'project_defs' not in defs_config['commands']:
        legacy = [command for command in config['commands'].get('integrate', [])
                  if 'chipathon-build-project-defs' in command]
        if legacy:
            defs_config['commands']['project_defs'] = legacy
    if defs_config['commands'].get('project_defs'):
        # DEF coverage is all configured chips, independently of staged selections.
        # Each per-chip command checks its exact team/variant pairs for freshness.
        for chip in config['chips']:
            commands(defs_config, 'project_defs',
                     {**values, 'chip': chip['name'], 'chip_config': chip['config'],
                      'base_chip': chip['base_chip']}, run, state)
    from .lvs import load_lvs_config, resolve_json_variables, normalize_repo_path, get_layout_file
    report = run / 'staging.report'
    lines = [f'Data root: {staging}']
    known = {team for chip in config['chips'] for team in chip['projects']}
    for team in sorted(known):
        root = staging / team
        if not root.is_dir():
            continue
        info_path = root / 'info.yaml'
        lvs_path = root / 'lvs_config.json'
        layout = root / '__missing_layout__.gds'
        top = ''
        error = None
        try:
            info = yaml.safe_load(info_path.read_text())
            lvs_path = root / normalize_repo_path(info['project']['lvs_config'])
            lvs = load_lvs_config(lvs_path)
            layout = root / normalize_repo_path(get_layout_file(lvs))
            top = resolve_json_variables(lvs).get('TOP_LAYOUT', '')
        except (IntegrationError, OSError, KeyError, TypeError, yaml.YAMLError, ValueError) as exc:
            error = ' '.join(str(exc).splitlines())
        lines.extend([f'{team}: staged files', f'  info.yaml: {info_path}',
                      f'  lvs_config: {lvs_path}', f'  TOP_LAYOUT: {top}',
                      f'  GDS saved: {layout}'])
        if error:
            lines.append(f'  ERROR: {error}')
    report.write_text('\n'.join(lines) + '\n')
    audit_config = dict(config)
    audit_config['commands'] = dict(config['commands'])
    if 'staging_audit' not in audit_config['commands']:
        # Keep existing workflow files working, including their PDK/audit options.
        audit_config['commands']['staging_audit'] = [
            [arg.replace('{data_root}/download.report', '{staging_report}')
                .replace('{run_root}/audit.csv', '{run_root}/staging-audit.csv')
             for arg in command] for command in config['commands']['audit']]
        for command in audit_config['commands']['staging_audit']:
            if Path(command[0]).name == 'chipathon-audit' and '--strict' not in command:
                command.append('--strict')
    if config['commands'].get('project_drc'):
        from .staging_checks import validate_projects
        validate_projects(audit_config, staging, run, state, values, report)
    else:
        commands(audit_config, 'staging_audit', {**values, 'staging_report': str(report)}, run, state)
    if staging_snapshot(staging, config) != state['staged_hashes']:
        raise ValueError('Staging audit modified staged inputs')


def record_stage_attempt(run: Path, state: dict, record: dict) -> int:
    attempts = state.setdefault('stage_attempts', [])
    number = len(attempts) + 1
    path = run / f'selection-{number}.json'
    save(path, record)
    attempts.append({'number': number, 'selection': str(path), 'files': record['files']})
    return number


def invalidate_staging_results(run: Path, state: dict) -> None:
    stale = {key: value for key, value in state['steps'].items()
             if not key.startswith(('download-', 'audit-'))}
    if stale:
        histories = state.setdefault('invalidated_results', [])
        archive = run / f'results-before-stage-{len(histories) + 1}'
        archive.mkdir()
        for value in stale.values():
            log = Path(value.get('log', ''))
            if log.is_file():
                shutil.copy2(log, archive / log.name)
        save(archive / 'steps.json', stale)
        histories.append(str(archive))
        state['steps'] = {key: value for key, value in state['steps'].items() if key not in stale}
    state.pop('status', None)


def update_workflow_lvs(config, run, state, values):
    from .fullchip_lvs import ensure_lvs_root
    from .paths import LVS_ROOT
    revisions = {}
    for template in config['commands'].get('integrate', []):
        if not any(Path(arg).name == 'chipathon-fullchip' for arg in template):
            continue
        root = LVS_ROOT
        if '--lvs-root' in template:
            root = Path(template[template.index('--lvs-root') + 1].format_map(values))
            if not root.is_absolute():
                root = Path(config['_cwd']) / root
        root = root.resolve()
        if str(root) not in revisions:
            revisions[str(root)] = ensure_lvs_root(root)
    if revisions:
        previous = state.get('lvs_tool_revisions')
        if previous != revisions:
            invalidate_staging_results(run, state)
        state['lvs_tool_revisions'] = revisions
        save(run / 'state.json', state)


def chip_outcome(config, state, chip, phase):
    templates = config['commands'].get(phase, [])
    steps = [state['steps'].get(f'{phase}-{chip}--{index}', {})
             for index in range(len(templates))]
    if any(step.get('status') == 'fail' for step in steps):
        return 'fail'
    if any(step.get('status') == 'running' for step in steps):
        return 'error'
    if steps and all(step.get('returncode') == 0 for step in steps):
        return 'pass'
    return 'not run'


def chip_fingerprint(chip, config, staging, state):
    from .lvs import resolve_project_data
    layouts = {}
    for team in chip['projects']:
        try:
            _, _, gds = resolve_project_data(staging, team)
            layouts[team] = layout_sha256(gds)
        except (IntegrationError, OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            layouts[team] = {'error': str(exc)}
    logo_libraries = {}
    for template in config['commands'].get('integrate', []):
        if not any(Path(arg).name == 'chipathon-fullchip' for arg in template):
            continue
        logo = REPOSITORY_ROOT / 'art/CHIPATHON_2026_LOGOS.gds'
        if '--logos-gds' in template:
            value = template[template.index('--logos-gds') + 1].format_map({
                'repo_root': str(REPOSITORY_ROOT), 'run_root': config['_run_root'],
                'staging_root': str(staging), 'chip': chip['name'],
                'chip_config': chip['config'], 'base_chip': chip['base_chip'],
                'block_data': config['_block_data']})
            logo = Path(value)
            if not logo.is_absolute():
                logo = Path(config['_cwd']) / logo
        logo_libraries[str(logo.resolve())] = layout_sha256(logo) if logo.is_file() else None
    inputs = {'version': 11, 'gds': layouts, 'logo_libraries': logo_libraries,
              'files': {name: content_sha256(staging / name)
                        if Path(name).suffix.lower() in ('.gds', '.gdsii') else digest
                        for name, digest in state['staged_hashes'].items()
                        if name.split('/')[0] in chip['projects']},
              'chip': hashlib.sha256(Path(chip['config']).read_bytes()).hexdigest(),
              'base_chip': hashlib.sha256(Path(chip['base_chip']).read_bytes()).hexdigest(),
              'block_data': hashlib.sha256(Path(config['_block_data']).read_bytes()).hexdigest(),
              'commands': {phase: config['commands'].get(phase) for phase in
                           ('integrate', 'top_drc', 'top_lvs')},
              'tools': state.get('lvs_tool_revisions', {})}
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest(), inputs


def chip_artifacts(config, chip, values, run, state):
    """Track retained outputs/logs so a cross-run hit never refers to lost data."""
    local = {**values, 'chip': chip['name'], 'chip_config': chip['config'],
             'base_chip': chip['base_chip']}
    paths = set()
    for phase in ('integrate', 'top_drc', 'top_lvs'):
        for template in config['commands'].get(phase, []):
            argv = [arg.format_map(local) for arg in template]
            for flag in ('--output-root', '--lvs-output-root', '--output'):
                if flag in argv:
                    root = Path(argv[argv.index(flag) + 1])
                    if not root.is_absolute():
                        root = Path(config['_cwd']) / root
                    if root.is_dir():
                        found = [path for path in root.rglob('*') if path.is_file()]
                        if flag == '--output-root' and any(Path(arg).name == 'chipathon-fullchip' for arg in argv):
                            found = [path for path in found if path.relative_to(root).parts[0].startswith(
                                (chip['name'] + '_', chip['name'] + '.'))]
                            if '--lvs-output-root' not in argv and (root / 'lvs').is_dir():
                                found.extend(path for path in (root / 'lvs').rglob('*') if path.is_file())
                        paths.update(found)
                    elif root.is_file():
                        paths.add(root)
        for key, step in state['steps'].items():
            if key.startswith(f'{phase}-{chip["name"]}--') and step.get('log'):
                paths.add(Path(step['log']))
    return {str(path.resolve()): content_sha256(path) for path in sorted(paths) if path.is_file()}


def save_shared_chip(path, record):
    """Publish atomically even when independent runs finish the same chip."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            json.dump(record, output, indent=2)
            output.write('\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def chip_artifacts_intact(record):
    if 'artifacts' not in record:
        return False
    try:
        return all(Path(name).is_file() and content_sha256(Path(name)) == digest
                   for name, digest in record['artifacts'].items())
    except OSError:
        return False


def inherited_chip_drc(chip, config, local, run, state):
    """Allow LVS only for completed DRC whose category counts match projects."""
    decision = {'matched': False, 'chip_counts': {}, 'project_counts': {}, 'reports': []}

    def counts(path):
        root = ET.parse(path).getroot()
        if root.find('.//items') is None:
            raise ValueError(f'Invalid DRC marker database: {path}')
        result = Counter()
        for item in root.findall('.//item'):
            category = item.findtext('category', '').strip() or 'Uncategorized'
            result[category] += 1
        return result

    try:
        top = Counter()
        for index, template in enumerate(config['commands']['top_drc']):
            step = state['steps'].get(f'top_drc-{chip["name"]}--{index}', {})
            if step.get('returncode') not in (0, 1):
                raise ValueError('Chip DRC did not complete normally')
            argv = [arg.format_map(local) for arg in template]
            if '--output' not in argv:
                raise ValueError('Chip DRC report location is unavailable')
            output = Path(argv[argv.index('--output') + 1])
            if not output.is_absolute():
                output = Path(config['_cwd']) / output
            status = json.loads((output / 'drc-status.json').read_text())
            expected = 'violations' if step['returncode'] == 1 else 'passed'
            if status.get('outcome') != expected:
                raise ValueError('Chip DRC execution error or inconsistent status')
            report = output / 'drc.lyrdb'
            top.update(counts(report))
            decision['reports'].append(str(report.resolve()))
        decision['chip_counts'] = dict(top)
        if not top:
            raise ValueError('Failed chip DRC has no reported violations')
        projects = Counter()
        for team in dict.fromkeys(chip['projects']):
            result = state.get('project_checks', {}).get(team, {})
            if result.get('drc_outcome') not in ('passed', 'violations'):
                raise ValueError(f'{team}: project DRC is unavailable or did not complete')
            reports = {Path(name) for name in result.get('artifacts', {}).get('drc', {})
                       if name.endswith('.lyrdb')}
            if not reports:
                raise ValueError(f'{team}: project DRC marker database is missing')
            for report in sorted(reports):
                projects.update(counts(report))
                decision['reports'].append(str(report.resolve()))
        decision['project_counts'] = dict(projects)
        decision['matched'] = top == projects
        decision['reason'] = ('Chip violations equal summed project violations by category'
                              if decision['matched'] else 'Chip/project DRC category counts differ')
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as exc:
        decision['reason'] = str(exc)
    with STATE_LOCK:
        state['chip_checks'][chip['name']]['drc_comparison'] = decision
        save(run / 'chips' / chip['name'] / 'drc-comparison.json', decision)
    return decision['matched']


def print_build_summary(config, state):
    """Report top-level checks separately from staged project checks."""
    from .staging_checks import project_result_sources
    print('Build summary:')
    for chip in config['chips']:
        print(f'Chip {chip["name"]}: DRC {chip_outcome(config, state, chip["name"], "top_drc")}; '
              f'LVS {chip_outcome(config, state, chip["name"], "top_lvs")}')
        for team in sorted(chip['projects']):
            record = state.get('project_checks', {}).get(team, {})
            status = record.get('status', 'not checked')
            print(f'  {team} [{status}]' + project_result_sources(record))


def parallel_tasks(tasks, jobs):
    with ThreadPoolExecutor(max_workers=jobs) as executor:
        futures = [executor.submit(task) for task in tasks]
        try:
            for future in as_completed(futures):
                future.result()
        except BaseException:
            for future in futures:
                future.cancel()
            raise


@contextmanager
def data_root_lock(data, run, action):
    """Serialize cooperating workflow writers/readers across run directories.

    Keep the lock outside data, which non-incremental downloads can recreate.
    Never unlink the lock file: waiters must always lock the same inode. Kernel
    locks release on normal exit and process termination, so stale files are safe.
    """
    data = data.resolve()
    directory = data.parent / '.chipathon-data-locks'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(str(data).encode()).hexdigest() + '.lock')
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, 'r+') as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            owner = stream.read().strip() or 'owner information not yet available'
            raise ValueError(f'Download data directory is in use: {data}\n'
                             f'Lock owner: {owner}\nLock file: {path}') from exc
        try:
            stream.seek(0)
            stream.truncate()
            json.dump({'pid': os.getpid(), 'host': socket.gethostname(),
                       'action': action, 'run': str(run.resolve()), 'data_root': str(data)}, stream)
            stream.write('\n')
            stream.flush()
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def refresh_preparation(run, state):
    """Archive review records before refreshing prepare, retaining staging backups."""
    index = 1
    while (run / f'prepare-before-{index}').exists():
        index += 1
    archive = run / f'prepare-before-{index}'
    archive.mkdir()
    paths = [path for path in run.iterdir() if path.is_file()
             and path.suffix in ('.json', '.log', '.csv', '.report')]
    paths.extend(run.glob('projects/*/status.json'))
    paths.extend(run.glob('chips/*/status.json'))
    paths.extend(run.glob('chips/*/drc-comparison.json'))
    for path in paths:
        destination = archive / path.relative_to(run)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
    if (run / 'imported-prepare').is_dir():
        shutil.copytree(run / 'imported-prepare', archive / 'imported-prepare')
    print(f'Previous preparation records: {archive}')
    # Keep check caches and historical review attempts; require stage to approve
    # the refreshed candidates before build can proceed.
    refreshed = {key: state[key] for key in ('stage_attempts', 'invalidated_results',
                'project_checks', 'chip_checks', 'lvs_tool_revisions', 'prepare_history') if key in state}
    refreshed.setdefault('prepare_history', []).append(str(archive))
    refreshed['steps'] = {}
    save(run / 'selection.json', {'files': []})
    save(run / 'state.json', refreshed)
    return refreshed


def execute(args) -> None:
    if args.import_prepare is not None and args.action != 'prepare':
        raise ValueError('--import-prepare is only supported for prepare')
    if args.accept_config_change and args.action != 'stage':
        raise ValueError('--accept-config-change is only supported for stage')
    if args.force_prepare and args.action != 'prepare':
        raise ValueError('--force is only supported for prepare')
    config_path = args.config.resolve()
    config = yaml.safe_load(config_path.read_text())
    config['_cwd'] = str(config_path.parent)
    config['_jobs'] = args.jobs if args.jobs is not None else config.get('jobs', 4)
    config['_force_checks'] = args.force_checks
    config['_progress'] = args.progress or config.get('progress', 'auto')
    if config['_progress'] not in ('auto', 'tty', 'plain'):
        raise ValueError('progress must be auto, tty, or plain')
    jobs = args.jobs if args.jobs is not None else config.get('jobs', 4)
    if type(jobs) is not int or jobs < 1:
        raise ValueError('jobs must be a positive integer')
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
    config['_block_data'] = str(block_data)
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
                          projects=[project.team for project in chip.projects],
                          project_variants=[{'team': project.team, 'variant': project.variant} for project in chip.projects]))
        for path in (chip_path, chip.base_chip.path):
            referenced_hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    config['chips'] = chips
    data = (config_path.parent / config.get('data_root', 'data')).resolve()
    staging = (config_path.parent / config.get('staging_root', 'integration-data')).resolve()
    run = args.run.resolve()
    config['_run_root'] = str(run)
    if data == staging or data in staging.parents or staging in data.parents:
        raise ValueError('Download and staging roots must be separate, non-nested directories')
    if any(root == run or root in run.parents for root in (data, staging)):
        raise ValueError("Run records must be outside download and staging roots")
    run.mkdir(parents=True, exist_ok=True)
    lock = run / '.lock'
    # Exclusive creation also protects against overlapping prepare/stage/build commands.
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    shared_locks = ExitStack()
    try:
        if args.action in ('prepare', 'stage'):
            shared_locks.enter_context(data_root_lock(data, run, args.action))
        state_path = run / 'state.json'
        state = json.loads(state_path.read_text()) if state_path.exists() else {'steps': {}}
        imported_preparation = None
        if args.import_prepare is not None:
            from .shared_prepare import validate_import
            imported_preparation = validate_import(args.import_prepare, run, data, config)
        if args.force_prepare and state_path.exists():
            state = refresh_preparation(run, state)
        identity = hashlib.sha256(config_path.read_bytes() + json.dumps(referenced_hashes, sort_keys=True).encode()
                                  + json.dumps(config['commands'], sort_keys=True).encode()).hexdigest()
        if state.get('config_hash', identity) != identity:
            if not args.accept_config_change:
                raise ValueError('Workflow configuration changed; use stage --accept-config-change '
                                 'to revalidate existing data, or prepare --force to download again')
            if 'candidates' not in state:
                raise ValueError('Run prepare before accepting configuration changes')
            index = 1
            while (run / f'config-before-{index}').exists():
                index += 1
            archive = run / f'config-before-{index}'
            archive.mkdir()
            shutil.copy2(state_path, archive / 'state.json')
            if (run / 'selection.json').is_file():
                shutil.copy2(run / 'selection.json', archive / 'selection.json')
            invalidate_staging_results(run, state)
            state.setdefault('config_changes', []).append({
                'previous': state.get('config_hash'), 'current': identity, 'archive': str(archive)})
            state['config_hash'] = identity
            state.pop('staged_hashes', None)
            save(state_path, state)
            print('Accepted configuration changes using existing data; '
                  f'previous run state: {archive}. Staging validation will run again.')
        if (args.action == 'prepare' and not args.force_prepare and
                ('candidates' in state or state.get('steps'))):
            state = refresh_preparation(run, state)
        state['config_hash'] = identity
        values = dict(data_root=str(data), staging_root=str(staging), run_root=str(run),
                      repo_root=str(REPOSITORY_ROOT), repo_list=str(repo_list), block_data=str(block_data))
        referenced = {team for chip in config['chips'] for team in chip['projects']}
        # Normalize older run records without treating unrelated files as changes.
        for key in ('baseline', 'staged_hashes', 'candidates'):
            if key in state:
                state[key] = scoped_staging_hashes(state[key], config)
        if args.action == 'prepare':
            if imported_preparation is not None:
                from .shared_prepare import import_preparation
                import_preparation(imported_preparation, run, data, staging, config, state)
                return
            manifest_path = data / 'download_manifest.json'
            report_path = data / 'download.report'
            for template in config['commands']['download']:
                argv = [arg.format_map(values) for arg in template]
                if '--report' in argv:
                    report_path = Path(argv[argv.index('--report') + 1])
                    if not report_path.is_absolute():
                        report_path = config_path.parent / report_path
            previous_files = {path: path.stat().st_mtime_ns if path.exists() else None
                              for path in (manifest_path, report_path)}
            try:
                commands(config, 'download', values, run, state)
            except ValueError:
                fresh = all(path.is_file() and path.stat().st_mtime_ns != timestamp
                            for path, timestamp in previous_files.items())
                manifest = json.loads(manifest_path.read_text()) if fresh else {}
                if (not fresh or manifest.get('status') != 'partial' or not manifest.get('failures')
                        or Path(manifest.get('data_root', '')).resolve() != data):
                    raise
                state['download_failures'] = manifest['failures']
                print('Download partially completed; preserving staged versions of failed projects: '
                      + ', '.join(entry['team'] for entry in manifest['failures']))
            downloaded = referenced - unavailable_projects(data)
            if manifest_path.is_file():
                downloaded = {entry['team'] for entry in json.loads(manifest_path.read_text()).get('projects', [])}
            standalone_project_configs(config, data, run, state, downloaded, 'download-project-configs')
            # Download validation covers the complete report, including reused projects.
            values['download_audit_report'] = str(report_path)
            values['download_audit_csv'] = str(data / 'audit.csv')
            audit_config = {**config, 'commands': dict(config['commands']), '_prepare_audit': True}
            audit_config['commands']['audit'] = [
                [arg.replace('{run_root}/audit.csv', '{download_audit_csv}')
                 for arg in command]
                for command in config['commands']['audit']]
            audit_csv = data / 'audit.csv'
            previous_audit = audit_csv.stat().st_mtime_ns if audit_csv.is_file() else None
            audit_snapshot_written = False
            try:
                commands(audit_config, 'audit', values, run, state)
            finally:
                # Do not label another run's stale CSV as this invocation's output.
                if audit_csv.is_file() and audit_csv.stat().st_mtime_ns != previous_audit:
                    shutil.copy2(audit_csv, run / 'audit.csv')
                    audit_snapshot_written = True
            candidates, baseline = staging_snapshot(data, config), staging_snapshot(staging, config)
            # Operational metadata/history are not participant staging inputs.
            unavailable = unavailable_projects(data)
            state['unavailable_projects'] = sorted(unavailable)
            candidates = {k: v for k, v in candidates.items()
                          if available_candidate(k, unavailable, referenced)}
            changes = {k: {'candidate': candidates.get(k), 'staged': baseline.get(k)}
                       for k in sorted(candidates.keys() | baseline.keys())
                       if available_candidate(k, unavailable, referenced) and candidates.get(k) != baseline.get(k)}
            updates = {}
            manifest_path = data / 'download_manifest.json'
            if manifest_path.exists():
                manifest = json.loads(manifest_path.read_text())
                for project in manifest.get('projects', []):
                    update = {key: project.get(key, 'unknown') for key in
                              ('repository', 'commit_date', 'revision')}
                    lvs_path = project.get('lvs_config', {}).get('local_path')
                    if lvs_path:
                        update['lvs_config_path'] = Path(lvs_path).resolve().relative_to(data).as_posix()
                    updates[project['team']] = update
            state.update(candidates=candidates, baseline=baseline, changes=changes,
                         repository_updates=updates)
            save(run / 'state.json', state)
            save(run / 'selection.json', {'files': []})
            from .shared_prepare import record_preparation
            record_preparation(run, data, downloaded, state, audit_available=audit_snapshot_written)
            print('Preparation complete. Run stage to review projects interactively.')
        elif args.action == 'stage':
            if 'candidates' not in state:
                raise ValueError('Run prepare before staging')
            repeated = state.get('staged_hashes') is not None or bool(state.get('stage_attempts'))
            previous_staged = state.get('staged_hashes')
            baseline = staging_snapshot(staging, config)
            unavailable = unavailable_projects(data)
            state['unavailable_projects'] = sorted(unavailable)
            current = {name: digest for name, digest in staging_snapshot(data, config).items()
                       if available_candidate(name, unavailable, referenced)}
            review_changed = current != state['candidates'] or baseline != state['baseline']
            state.update(candidates=current, baseline=baseline,
                         changes={name: {'candidate': current.get(name), 'staged': baseline.get(name)}
                                  for name in sorted(current.keys() | baseline.keys())
                                  if available_candidate(name, unavailable, referenced) and current.get(name) != baseline.get(name)})
            # Refresh repository dates for each new review.
            state['repository_updates'] = {}
            if previous_staged is not None and baseline != previous_staged:
                invalidate_staging_results(run, state)
                external = {name for name in baseline.keys() | previous_staged.keys()
                            if participant_path(name) and baseline.get(name) != previous_staged.get(name)}
                state['selected'] = sorted(set(state.get('selected', [])) | external)
                state['staged_hashes'] = baseline
            save(state_path, state)
            if not state['changes']:
                print('No file differences remain.')
                if staging.is_dir():
                    state['staged_hashes'] = baseline
                    state.setdefault('selected', [])
                    save(state_path, state)
                    shared_locks.close()
                    audit_staging(config, staging, run, state, values)
                return
            selection_path = run / 'selection.json'
            record = json.loads(selection_path.read_text()) if selection_path.exists() else {'files': []}
            record['files'] = [name for name in record.get('files', [])
                               if available_candidate(name, unavailable, referenced)]
            if repeated or review_changed or args.interactive or not record.get('files'):
                record = interactive_selection(state, data, staging, run)
                if not record['files']:
                    print('No files selected; staging unchanged.')
                    if not record.get('cancelled'):
                        if staging_snapshot(staging, config) != baseline:
                            raise ValueError('Staging changed during review; rerun stage')
                        record_stage_attempt(run, state, record)
                        if staging.is_dir():
                            state['staged_hashes'] = baseline
                            state.setdefault('selected', [])
                            save(state_path, state)
                            shared_locks.close()
                            audit_staging(config, staging, run, state, values)
                        else:
                            save(state_path, state)
                    return
            selection = record['files']
            if not selection or len(selection) != len(set(selection)):
                raise ValueError('Select a nonempty list of unique changed relative paths')
            if staging_snapshot(staging, config) != state['baseline']:
                raise ValueError('Staging changed since review; prepare a new run')
            for name in selection:
                if name not in state['changes']:
                    raise ValueError(f'Not a reviewed changed path: {name}')
                expected = state['changes'][name]['candidate']
                source = data / name
                if source.is_symlink() or (hashlib.sha256(source.read_bytes()).hexdigest() if source.exists() else None) != expected:
                    raise ValueError(f'Candidate changed since review: {name}')
            attempt = record_stage_attempt(run, state, record)
            backup = run / ('staging-before' if not (run / 'staging-before').exists()
                            else f'staging-before-{attempt}')
            state['stage_attempts'][-1]['backup'] = str(backup)
            save(state_path, state)
            shutil.copytree(staging, backup) if staging.exists() else backup.mkdir()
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
                shutil.copytree(backup, staging)
                raise
            invalidate_staging_results(run, state)
            state.update(selected=sorted(set(state.get('selected', [])) | set(selection)),
                         staged_hashes=staging_snapshot(staging, config))
            save(state_path, state)
            shared_locks.close()
            audit_staging(config, staging, run, state, values)
        else:
            if 'staged_hashes' not in state or staging_snapshot(staging, config) != state['staged_hashes']:
                raise ValueError('Stage reviewed changes first; staged files must remain unchanged')
            update_workflow_lvs(config, run, state, values)
            audit_staging(config, staging, run, state, values)
            known_teams = {team for chip in config['chips'] for team in chip['projects']}
            teams = set()
            unrelated_exports = []
            for name in state['selected']:
                owner = name.split('/')[0]
                if owner == 'export_control':
                    matches = [team for team in known_teams if Path(name).name.startswith(team + '_')]
                    if not matches:
                        unrelated_exports.append(name)
                        continue
                    if len(matches) != 1:
                        raise ValueError(f'Cannot determine export document owner: {name}')
                    owner = matches[0]
                teams.add(owner)
            affected = []
            chip_records = state.setdefault('chip_checks', {})
            chip_shared = (staging.parent / '.chipathon-chip-cache' /
                           hashlib.sha256(str(staging.resolve()).encode()).hexdigest())
            for chip in config['chips']:
                name = chip['name']
                fingerprint, inputs = chip_fingerprint(chip, config, staging, state)
                previous = chip_records.get(name, {})
                shared_path = chip_shared / name / f'{fingerprint}.json'
                if (previous.get('fingerprint') != fingerprint or
                        (previous.get('status') == 'pass' and not chip_artifacts_intact(previous))):
                    try:
                        shared = json.loads(shared_path.read_text())
                    except (OSError, ValueError):
                        shared = {}
                    if (isinstance(shared, dict) and shared.get('fingerprint') == fingerprint and shared.get('status') == 'pass'
                            and chip_artifacts_intact(shared)):
                        previous = shared
                        print(f'{name}: reusing chip results from {shared.get("source_run", "shared cache")}')
                    elif previous.get('fingerprint') == fingerprint:
                        previous = {}
                if previous.get('fingerprint') != fingerprint:
                    for key in list(state['steps']):
                        if any(key.startswith(f'{phase}-{name}--') for phase in
                               ('integrate', 'top_drc', 'top_lvs')):
                            state['steps'].pop(key)
                    previous = {'fingerprint': fingerprint, 'inputs': inputs,
                                'status': 'outdated' if previous else 'not run', 'steps': {}}
                    chip_records[name] = previous
                else:
                    # Staging invalidation can remove records for unchanged chips.
                    state['steps'].update(previous.get('steps', {}))
                chip_records[name] = previous
                if config.get('_force_checks'):
                    for key in list(state['steps']):
                        if any(key.startswith(f'{phase}-{name}--') for phase in
                               (('integrate', 'top_drc', 'top_lvs') if previous.get('source_run') != str(run)
                                else ('top_drc', 'top_lvs'))):
                            state['steps'].pop(key)
                if any(chip_outcome(config, state, name, phase) != 'pass'
                       for phase in ('integrate', 'top_drc', 'top_lvs')):
                    affected.append(chip)
                directory = run / 'chips' / name
                directory.mkdir(parents=True, exist_ok=True)
                save(directory / 'status.json', previous)
            ignored = sorted(teams - known_teams)
            if ignored:
                print('Skipping projects/directories outside this workflow: ' + ', '.join(ignored))
            if unrelated_exports:
                print('Skipping export documents outside this workflow: ' + ', '.join(unrelated_exports))
            teams.intersection_update(known_teams)
            state['unreferenced_selections'] = ignored + unrelated_exports
            state['affected_chips'] = [chip['name'] for chip in affected]
            save(state_path, state)
            if not affected:
                print('No configured chips are affected; no integration or DRC/LVS required.')
            integration_locks = {}
            build_errors = []
            def persist_chip(chip):
                name = chip['name']
                with STATE_LOCK:
                    record = chip_records[name]
                    record.update(integration=chip_outcome(config, state, name, 'integrate'),
                                  drc=chip_outcome(config, state, name, 'top_drc'),
                                  lvs=chip_outcome(config, state, name, 'top_lvs'))
                    record['status'] = 'pass' if all(record[key] == 'pass' for key in
                                                              ('integration', 'drc', 'lvs')) else 'incomplete'
                    record['steps'] = {key: value for key, value in state['steps'].items()
                                       if any(key.startswith(f'{phase}-{name}--') for phase in
                                              ('integrate', 'top_drc', 'top_lvs'))}
                    if record['status'] == 'pass':
                        record['source_run'] = str(run)
                        record['artifacts'] = chip_artifacts(config, chip, values, run, state)
                    save(run / 'chips' / name / 'status.json', record)
                    save(state_path, state)
            def task(chip, phases, display, team=None):
                local = {**values, 'chip': chip['name'], 'chip_config': chip['config'],
                         'base_chip': chip['base_chip']}
                if team is not None:
                    local['team'] = team
                shared = []
                if 'integrate' in phases:
                    for template in config['commands']['integrate']:
                        argv = [arg.format_map(local) for arg in template]
                        if '--lvs-output-root' in argv:
                            shared.append(argv[argv.index('--lvs-output-root') + 1])
                        elif '--output-root' in argv:
                            shared.append(str(Path(argv[argv.index('--output-root') + 1]) / 'lvs'))
                locks = [integration_locks.setdefault(root, threading.Lock()) for root in sorted(set(shared))]
                def run_task():
                    for lock in locks:
                        lock.acquire()
                    try:
                        display.update(chip['name'], 'integrating')
                        commands({**config, '_quiet': True}, 'integrate', local, run, state)
                        from .staging_checks import concurrent_checks
                        tasks = {}
                        for name, phase in [('drc', 'top_drc'), ('lvs', 'top_lvs')]:
                            if chip_outcome(config, state, chip['name'], phase) != 'pass':
                                tasks[name] = lambda phase=phase: commands(
                                    {**config, '_quiet': True}, phase, local, run, state)
                        checked = concurrent_checks(tasks, lambda status: display.update(chip['name'], status))
                        failures = [str(value) for value in checked.values() if isinstance(value, Exception)]
                        if chip_outcome(config, state, chip['name'], 'top_drc') == 'fail':
                            inherited_chip_drc(chip, config, local, run, state)
                        with STATE_LOCK:
                            build_errors.extend(failures)
                        display.update(chip['name'], 'failed' if failures else 'completed')
                    except (IntegrationError, OSError, ValueError, KeyError, TypeError) as exc:
                        display.update(chip['name'], 'failed')
                        with STATE_LOCK:
                            build_errors.append(str(exc))
                    finally:
                        persist_chip(chip)
                        for lock in reversed(locks):
                            lock.release()
                return run_task
            from .staging_checks import Display
            display = Display([chip['name'] for chip in affected],
                              config.get('_progress', config.get('progress', 'auto')),
                              jobs=jobs,
                              active_statuses=('integrating', 'drc checking', 'lvs checking', 'drc & lvs checking'))
            display.start()
            try:
                parallel_tasks([task(chip, ['integrate', 'top_drc', 'top_lvs'], display)
                                for chip in affected], jobs)
            finally:
                display.finish(show_results=False)
                print_build_summary(config, state)
            if staging_snapshot(staging, config) != state['staged_hashes']:
                raise ValueError('A command modified staged inputs; results cannot be accepted')
            for chip in affected:
                record = chip_records[chip['name']]
                if record.get('status') == 'pass':
                    save_shared_chip(chip_shared / chip['name'] / f'{record["fingerprint"]}.json', record)
            if build_errors:
                raise ValueError('Build tasks failed:\n' + '\n'.join(f'  {error}' for error in build_errors))
            state['status'] = 'pass'
            save(state_path, state)
    finally:
        try:
            shared_locks.close()
        finally:
            lock.unlink()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'stage', 'build'])
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--run', required=True, type=Path)
    parser.add_argument('--progress', choices=['auto', 'tty', 'plain'], help='staging/build progress rendering (default: auto)')
    parser.add_argument('--force', dest='force_prepare', action='store_true',
                        help='refresh prepare in this run, archiving prior records and resetting review')
    parser.add_argument('--import-prepare', type=Path, metavar='SOURCE_RUN',
                        help='prepare from a completed shared run without downloads or global audits')
    parser.add_argument('--accept-config-change', action='store_true',
                        help='stage existing data with changed chip/workflow configuration, without downloads')
    parser.add_argument('--force-checks', action='store_true', help='rerun cached staging audits and DRC')
    parser.add_argument('--jobs', type=int, help='parallel build tasks (default: workflow jobs, or 4)')
    parser.add_argument('--interactive', action='store_true', help='review project choices even when a selection file is populated')
    args = parser.parse_args(argv)
    try:
        execute(args)
        return 0
    except (IntegrationError, OSError, ValueError, KeyError, TypeError, EOFError, yaml.YAMLError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
