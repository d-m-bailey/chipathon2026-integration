"""Parallel, fingerprinted audit/DRC pipelines for staged projects."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import sys
import threading
import time
import xml.etree.ElementTree as ET

from .errors import IntegrationError
from .layout_hash import content_sha256, layout_sha256
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED


def reconcile_drc(record, expected_reports=()):
    """Normalize old cache meanings and mark unavailable reports as errors."""
    record = dict(record)
    artifacts = record.get('artifacts', {})
    reports = [Path(path) for path in artifacts if path.endswith('.lyrdb')]
    if not reports:
        reports = list(expected_reports)
    missing = [str(path) for path in reports if not path.is_file()]
    if missing or (record.get('result') in ('fail', 'error') and not reports):
        record.update(result='error', outcome='execution_error',
                      error='Missing DRC marker database: ' + (', '.join(missing) or 'no report recorded'))
    elif record.get('outcome') == 'execution_error':
        record['result'] = 'error'
    elif record.get('result') in ('fail', 'error'):
        violations = False
        for path in reports:
            try:
                violations |= bool(ET.parse(path).findall('.//items/item'))
            except (OSError, ET.ParseError):
                record.update(result='error', outcome='execution_error', error=f'Invalid DRC marker database: {path}')
                return record
        record['result'] = 'fail' if violations else 'error'
        record['outcome'] = 'violations' if violations else 'execution_error'
    return record


def lvs_input_fingerprint(staging, team, modified, generated, project_files, run, gds_sha256):
    root = staging / team
    paths = {Path(path) for path in generated.get('hashes', {})
             if Path(path).resolve() != (root / 'info.yaml').resolve()}
    if generated.get('original_config'):
        paths.add(Path(generated['original_config']))
    # Include HDL/SPICE include files, even when only their parent source is listed.
    source_suffixes = {'.sp', '.spice', '.spi', '.cir', '.cdl', '.v', '.sv', '.vh', '.svh'}
    if not generated.get('hashes'):
        paths.update(root / name for name in project_files if Path(name).suffix.lower() in source_suffixes)
    if not generated.get('original_config'):
        candidate = root / 'lvs_config.json'
        try:
            import yaml
            from .lvs import normalize_repo_path
            info = yaml.safe_load((root / 'info.yaml').read_text())
            candidate = root / normalize_repo_path(info['project']['lvs_config'])
        except (OSError, ValueError, KeyError, TypeError, IntegrationError, yaml.YAMLError):
            pass
        if candidate.is_file():
            paths.add(candidate)
    if modified.is_file():
        try:
            from .lvs import load_lvs_config, resolve_json_variables
            from .fullchip_lvs import SOURCE_KEYS, _as_list
            resolved = resolve_json_variables(load_lvs_config(modified), uprj_root=str(root.resolve()))
            for key in SOURCE_KEYS:
                for reference in _as_list(resolved.get(key), key):
                    reference = os.path.expandvars(reference)
                    if '$' not in reference:
                        path = Path(reference)
                        paths.add(path if path.is_absolute() else root / path)
        except (OSError, ValueError, KeyError, TypeError, IntegrationError):
            pass
    pending = list(paths)
    visited = set()
    while pending:
        source = pending.pop().resolve()
        if source in visited or source.suffix.lower() in ('.gds', '.oas', '.json', '.yaml', '.yml') or not source.is_file():
            continue
        visited.add(source)
        for match in re.finditer(r'''(?im)^\s*\.(?:include|inc)\s+(?:"([^"]+)"|'([^']+)'|(\S+))''',
                                 source.read_text(errors='replace')):
            reference = next(value for value in match.groups() if value is not None)
            reference = reference.replace('${UPRJ_ROOT}', str(root.resolve())).replace('$UPRJ_ROOT', str(root.resolve()))
            reference = os.path.expandvars(reference)
            if '$' in reference:
                continue
            child = Path(reference)
            child = (child if child.is_absolute() else source.parent / child).resolve()
            paths.add(child)
            pending.append(child)
    files = {str(path.resolve()).replace(str(run.resolve()), '<RUN>'): content_sha256(path) if path.is_file() else None
             for path in sorted(paths)}
    config_content = modified.read_text().replace(str(run.resolve()), '<RUN>') if modified.is_file() else None
    transformed = [item.get('generated_sha256') for item in generated.get('source_transformations', [])]
    payload = {'layout': gds_sha256, 'files': files, 'config': config_content, 'prepared_sources': transformed}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def concurrent_checks(tasks, update):
    """Coordinate two check processes on the owning worker's display row."""
    results = {}
    if not tasks:
        return results
    def status(names):
        update('drc & lvs checking' if len(names) == 2 else next(iter(names)) + ' checking')
    with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
        status(tasks)
        pending = {executor.submit(task): name for name, task in tasks.items()}
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                name = pending.pop(future)
                try:
                    results[name] = future.result()
                except Exception as exc:
                    results[name] = exc
            if pending:
                status(set(pending.values()))
    return results


def project_result_sources(record):
    """Format independent provenance for the results actually used in this run."""
    sources = []
    for phase in ('drc', 'lvs'):
        if record.get(phase) not in ('pass', 'fail', 'error'):
            continue
        if phase == 'drc' and record.get('drc_outcome') == 'not_run':
            continue
        source = record.get(phase + '_cache', {}).get('source_run')
        if source:
            path = Path(source)
            label = str(Path('runs') / path.name) if path.parent.name == 'runs' else str(path)
            sources.append(f'{phase} {label}')
    return (' ' + ', '.join(sources)) if sources else ''


class Display:
    def __init__(self, teams, mode='auto', jobs=4, chips=None, active_statuses=None):
        self.rows = dict.fromkeys(teams)
        self.final_details = {}
        self.chips = chips
        self.active_statuses = active_statuses or ('auditing', 'drc checking', 'lvs checking', 'drc & lvs checking')
        self.lock = threading.Lock()
        self.drawn = False
        self.emitted = {}
        self.workers = {}
        self.slots = min(jobs, len(self.rows))
        self.width = max(1, shutil.get_terminal_size(fallback=(80, 24)).columns - 1)
        self.terminal = mode == 'tty' or (mode == 'auto' and sys.stdout.isatty())
        self.finished = False
        self.started = {}
        self.active = {}
        self.stop_refresh = threading.Event()
        self.refresh_thread = None

    def start(self):
        """Refresh idle subprocess progress without waiting for new output."""
        if self.refresh_thread is None:
            self.refresh_thread = threading.Thread(target=self._refresh_loop, daemon=True)
            self.refresh_thread.start()

    def _refresh_loop(self):
        while not self.stop_refresh.wait(60):
            self.refresh()

    def _render(self, team, slot):
        status = self.rows[team]
        line = f'{team} [{status}]'
        if team in self.active:
            minutes = int(max(0, time.monotonic() - self.started[team]) // 60)
            line += f' elapsed time {minutes // 60:02}:{minutes % 60:02}'
        if self.terminal:
            if not self.drawn:
                sys.stdout.write('\r\n' * self.slots)
                self.drawn = True
            distance = self.slots - slot
            visible = line if team in self.active else ''
            sys.stdout.write(f'\033[{distance}F\033[2K' + visible[:self.width]
                             + f'\033[{distance}E')
        elif self.emitted.get(team) != line:
            print(line)
            self.emitted[team] = line

    def refresh(self):
        with self.lock:
            if self.finished:
                return
            for team, slot in self.active.items():
                self._render(team, slot)
            sys.stdout.flush()

    def update(self, team, status, *, worker=None):
        with self.lock:
            if self.finished:
                return
            self.rows[team] = status
            worker = threading.get_ident() if worker is None else worker
            if worker not in self.workers:
                self.workers[worker] = len(self.workers)
            slot = self.workers[worker]
            if status in self.active_statuses:
                self.started.setdefault(team, time.monotonic())
                # A worker can move directly to another project (including cache hits).
                self.active = {name: index for name, index in self.active.items()
                               if index != slot}
                self.active[team] = slot
            else:
                self.active.pop(team, None)
            self._render(team, slot)
            sys.stdout.flush()

    def finish(self, show_results=True):
        self.stop_refresh.set()
        if self.refresh_thread is not None:
            self.refresh_thread.join()
        with self.lock:
            if self.finished:
                return
            self.finished = True
            if self.terminal and self.drawn:
                sys.stdout.write(f'\033[{self.slots}F')
                for _ in range(self.slots):
                    sys.stdout.write('\r\033[2K\r\n')
                sys.stdout.write(f'\033[{self.slots}F')
            prefix = '\r\033[2K' if self.terminal else ''
            ending = '\r\n' if self.terminal else '\n'
            groups = [(None, self.rows)] if self.chips is None else [
                (chip['name'], set(chip['projects']) & self.rows.keys())
                for chip in self.chips]
            for chip, teams in groups if show_results else []:
                if chip is not None:
                    sys.stdout.write(f'{prefix}Chip {chip}:' + ending)
                for team in sorted(teams):
                    status = self.rows[team]
                    if status is not None:
                        indent = '  ' if chip is not None else ''
                        sys.stdout.write(f'{prefix}{indent}{team} [{status}]' + self.final_details.get(team, '') + ending)
            sys.stdout.flush()


def merge_audit_csvs(csvs, destination):
    """Preserve full diagnostic fields, including reports beyond csv's 128 KiB default."""
    csv.field_size_limit(sys.maxsize)
    header = None
    rows = []
    for path in csvs:
        if path.exists():
            with path.open(newline='') as handle:
                reader = csv.DictReader(handle)
                header = header or reader.fieldnames
                rows.extend(reader)
    if header:
        with destination.open('w', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            writer.writerows(rows)


def validate_projects(config, staging, run, state, values, report):
    from .workflow import commands, snapshot, save, STATE_LOCK
    from .gds_project_audit import parse_download_report
    records = parse_download_report(report)
    teams = [record.team for record in records]
    jobs = config.get('_jobs', config.get('jobs', 4))
    display = Display(teams, config.get('_progress', config.get('progress', 'auto')), jobs=jobs,
                      chips=config.get('chips'))
    cache = state.setdefault('project_checks', {})
    # Process inputs and validation code invalidate cached results when changed.
    pdk_files = {}
    pdk = None
    for command in config['commands']['staging_audit']:
        if '--tech-pdk' in command:
            pdk = Path(command[command.index('--tech-pdk') + 1])
    for path in ([*pdk.rglob('*.lef'), *pdk.rglob('*.lyp'), *pdk.rglob('*.drc'), *pdk.rglob('*.rb')] if pdk and pdk.is_dir() else []):
        pdk_files[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    tools = {}
    for command in config['commands']['staging_audit'] + config['commands']['project_drc'] + config['commands'].get('project_lvs', []):
        executable = shutil.which(command[0])
        if executable and Path(executable).is_file():
            tools[executable] = hashlib.sha256(Path(executable).read_bytes()).hexdigest()
    klayout = shutil.which('klayout')
    if klayout and Path(klayout).is_file():
        tools[klayout] = hashlib.sha256(Path(klayout).read_bytes()).hexdigest()
    code = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (Path(__file__), Path(__file__).with_name('gds_project_audit.py'),
                         Path(__file__).with_name('klayout_gds_inspect.py'),
                         Path(__file__).with_name('workflow_check.py'),
                         Path(__file__).resolve().parents[2] / 'scripts/find_zero_area.py')}

    def check(record):
        team = record.team
        directory = run / 'projects' / team
        directory.mkdir(parents=True, exist_ok=True)
        project_report = directory / 'staging.report'
        project_report.write_text(f'Data root: {staging}\n{team}: staged files\n' + ''.join(
            f'  {key}: {value}\n' for key, value in record.fields.items() if key != 'project_root'))
        chip = next((chip for chip in config['chips'] if team in chip['projects']), None)
        local = {**values, 'team': team, 'chip': chip['name'] if chip else team,
                 'staging_report': str(project_report),
                 'project_lvs_config': str(run / 'staged-project-configs' / team / 'lvs_config.json')}
        audit_commands = []
        for template in config['commands']['staging_audit']:
            command = list(template)
            if '-o' in command:
                command[command.index('-o') + 1] = str(directory / 'audit.csv')
            elif '--output' in command:
                command[command.index('--output') + 1] = str(directory / 'audit.csv')
            elif any(Path(arg).name == 'chipathon-audit' for arg in command):
                command.extend(['-o', str(directory / 'audit.csv')])
            if any(Path(arg).name == 'chipathon-audit' for arg in command) and '--strict' not in command:
                command.append('--strict')
            if any(Path(arg).name == 'chipathon-audit' for arg in command) and '--project-def-root' not in command and '--project-def' not in command:
                roots = [run / 'padframes']
                for definition in config['commands'].get('project_defs', []):
                    if '--output-dir' in definition:
                        root = Path(definition[definition.index('--output-dir') + 1].format_map(local))
                        roots.insert(0, root if root.is_absolute() else Path(config.get('_cwd', '.')) / root)
                for root in roots:
                    if (root / team / 'project_defs').is_dir():
                        variants = list(dict.fromkeys(pair['variant'] for chip in config['chips']
                            for pair in chip.get('project_variants', []) if pair['team'] == team))
                        if variants:
                            for variant in variants:
                                command.extend(['--project-def', str(root / team / 'project_defs' / variant / f'{team}_{variant}.def')])
                        else:
                            command.extend(['--project-def-root', str(root)])
                        break
            audit_commands.append(command)
        drc_commands = []
        for template in config['commands']['project_drc']:
            command = list(template)
            if '--manifest' in command and any(Path(arg).name == 'chipathon-workflow-check' for arg in command):
                index = command.index('--manifest')
                command[index:index + 2] = ['--data-root', str(staging)]
                command += ['--pdk-root', os.environ.get('PDK_ROOT', str(pdk.parent) if pdk else '/foss/pdks'),
                            '--pdk', os.environ.get('PDK', pdk.name if pdk else 'gf180mcuD')]
            drc_commands.append(command)
        lvs_commands = []
        for template in config['commands'].get('project_lvs', []):
            command = list(template)
            if '--manifest' in command and any(Path(arg).name == 'chipathon-workflow-check' for arg in command):
                index = command.index('--manifest')
                command[index:index + 2] = ['--config', '{project_lvs_config}']
            lvs_commands.append(command)
        lvs_file = Path(local['project_lvs_config'])
        expected_lvs_netlists = []
        lvs_outputs_available = True
        for command in lvs_commands:
            if '--output' in command:
                from .fullchip_lvs import project_layout_netlist
                output = Path(command[command.index('--output') + 1].format_map(local))
                if not output.is_absolute():
                    output = Path(config.get('_cwd', Path.cwd())) / output
                try:
                    path = project_layout_netlist(lvs_file, output / 'work')
                    expected_lvs_netlists.append(path)
                    if output.is_dir() and (not path.is_file() or path.stat().st_size == 0):
                        lvs_outputs_available = False
                except (OSError, ValueError, IntegrationError):
                    if output.is_dir():
                        lvs_outputs_available = False
        fingerprints = {}
        project_files = snapshot(staging / team)
        gds_sha256 = None
        try:
            from .lvs import resolve_project_data
            _, _, gds_path = resolve_project_data(staging, team)
            gds_sha256 = layout_sha256(gds_path)
        except (OSError, ValueError, KeyError, TypeError, IntegrationError):
            # An unresolved layout can still produce a cached execution failure.
            pass
        for phase, templates in [('audit', audit_commands), ('drc', drc_commands)]:
            phase_code = {name: digest for name, digest in code.items()
                          if name == 'staging_checks.py' or
                          (phase == 'audit' and name in ('gds_project_audit.py', 'klayout_gds_inspect.py', 'source_port_audit.py',
                                                       'fullchip_lvs.py', 'virtual_def.py', 'constants.py', 'lvs.py',
                                                       'defparse.py', 'package_lvs.py', 'signal_names.py', 'find_zero_area.py')) or
                          (phase == 'drc' and name == 'workflow_check.py')}
            payload = {'files': project_files,
                       'commands': templates, 'pdk': pdk_files, 'code': phase_code, 'tools': tools}
            if phase == 'audit':
                payload['project_defs'] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                    for command in audit_commands if '--project-def-root' in command
                    for path in (Path(command[command.index('--project-def-root') + 1]) / team / 'project_defs').glob('*/*.def')}
                for command in audit_commands:
                    for index, argument in enumerate(command[:-1]):
                        if argument == '--project-def':
                            path = Path(command[index+1])
                            payload['project_defs'][str(path)] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            fingerprints[phase] = (gds_sha256 if phase == 'drc' else
                                   hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest())
        if lvs_commands:
            fingerprints['lvs'] = lvs_input_fingerprint(staging, team, lvs_file,
                state.get('staged-project-configs', {}).get('projects', {}).get(team, {}),
                project_files, run, gds_sha256)
        previous = cache.get(team, {})
        shared_root = staging.parent / '.chipathon-drc-cache' / hashlib.sha256(str(staging.resolve()).encode()).hexdigest()
        shared_path = shared_root / f'{team}.json'
        lvs_shared = staging.parent / '.chipathon-lvs-cache' / hashlib.sha256(str(staging.resolve()).encode()).hexdigest() / f'{team}.json'
        lvs_cache = previous.get('lvs_cache', {})
        if lvs_shared.is_file():
            try:
                saved_lvs = json.loads(lvs_shared.read_text())
                if not lvs_cache or saved_lvs.get('fingerprint') == fingerprints.get('lvs'):
                    lvs_cache = saved_lvs
            except (OSError, ValueError):
                pass
        reuse_lvs = (lvs_outputs_available and not config.get('_force_checks') and lvs_cache.get('fingerprint') == fingerprints.get('lvs')
                     and lvs_cache.get('result') in ('pass', 'fail'))
        candidates = [('run state', previous.get('drc_cache', {}))]
        for source, path in [('project status', directory / 'status.json'), ('shared cache', shared_path)]:
            if path.is_file():
                try:
                    saved = json.loads(path.read_text())
                    record_cache = saved.get('drc_cache', {}) if source == 'project status' else saved
                    if isinstance(record_cache, dict):
                        candidates.append((source, record_cache))
                except (OSError, ValueError):
                    pass
        matching = [(source, saved) for source, saved in candidates
                    if 'gds_sha256' in saved and saved['gds_sha256'] == gds_sha256
                    and saved.get('result') in ('pass', 'fail', 'error')]
        source, drc_cache = (matching[0] if matching else
                             next(((source, saved) for source, saved in candidates if saved), ('none', {})))
        expected_reports = [Path(command[command.index('--output') + 1].format_map(local)) / 'drc.lyrdb'
                            for command in drc_commands if '--output' in command]
        if matching:
            drc_cache = reconcile_drc(drc_cache, expected_reports)
        selected_gds = str(gds_path.resolve()) if gds_sha256 is not None else drc_cache.get('gds_file')
        if selected_gds is None and record.gds_saved:
            path = Path(record.gds_saved)
            selected_gds = str((path if path.is_absolute() else staging / team / path).resolve())
        if matching:
            drc_cache['gds_file'] = selected_gds
        forced = bool(config.get('_force_checks'))
        reuse_drc = bool(matching) and not forced
        reason = ('unchanged GDS; reusing result' if reuse_drc else
                  'forced by --force-checks' if forced else
                  'no GDS-keyed result exists' if 'gds_sha256' not in drc_cache else
                  'unable to resolve current GDS' if gds_sha256 is None else
                  'GDS contents changed' if drc_cache.get('gds_sha256') != gds_sha256 else
                  'cached result is incomplete')
        decision = {'action': 'reuse' if reuse_drc else 'run', 'reason': reason,
                    'gds_path': str(gds_path.resolve()) if gds_sha256 is not None else None,
                    'current_sha256': gds_sha256, 'cached_sha256': drc_cache.get('gds_sha256'),
                    'cache_source': source, 'forced': forced}
        result = {'audit': None, 'drc': None, 'lvs': None, 'lvs_config': str(lvs_file), 'fingerprints': fingerprints,
                  'status': 'auditing', 'report': str(directory / 'audit.csv'), 'artifacts': {},
                  'drc_cache': drc_cache, 'lvs_cache': lvs_cache, 'drc_decision': decision,
                  'gds_file': selected_gds}
        def persist():
            with STATE_LOCK:
                cache[team] = dict(result)
                save(run / 'state.json', state)
                save(directory / 'status.json', result)
                save(directory / 'drc-decision.json', result['drc_decision'])
        def execute(phase, templates):
            if phase == 'lvs' and reuse_lvs:
                result['lvs'] = lvs_cache['result']
                result['lvs_reused'] = True
                result['artifacts']['lvs'] = lvs_cache.get('artifacts', {})
                if lvs_cache.get('error'):
                    result['lvs_error'] = lvs_cache['error']
                return result['lvs'] == 'pass'
            if phase == 'drc' and reuse_drc:
                result['drc_reused'] = True
                result['drc'] = drc_cache['result']
                result['artifacts']['drc'] = drc_cache.get('artifacts', {})
                if drc_cache.get('error'):
                    result['drc_error'] = drc_cache['error']
                return drc_cache['result'] == 'pass'
            if phase == 'lvs' and gds_sha256 is not None:
                extracted_gds = lvs_cache.get('gds_sha256', previous.get('drc_cache', {}).get('gds_sha256'))
                if extracted_gds != gds_sha256:
                    for path in expected_lvs_netlists:
                        # Never reuse extraction/hierarchy built from a different layout.
                        path.unlink(missing_ok=True)
                        (path.parent.parent / 'layout.cells').unlink(missing_ok=True)
            artifact_paths = ([directory / 'audit.csv'] if phase == 'audit' else
                              expected_lvs_netlists if phase == 'lvs' else [])
            if phase == 'drc':
                for command in templates:
                    if '--output' in command:
                        artifact_paths.append(Path(command[command.index('--output') + 1].format_map(local)) / 'drc.lyrdb')
            if phase == 'drc':
                for path in artifact_paths:
                    path.unlink(missing_ok=True)
                    path.with_name('drc-status.json').unlink(missing_ok=True)
            previous_artifacts = previous.get('artifacts', {}).get(phase, {})
            artifacts_intact = all(Path(path).is_file() and hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest
                                   for path, digest in previous_artifacts.items())
            if (phase == 'audit' and not config.get('_force_checks') and artifacts_intact and previous.get('fingerprints', {}).get(phase) == fingerprints[phase]
                    and previous.get(phase) in ('pass', 'fail')):
                result[phase] = previous[phase]
                if previous.get(f'{phase}_error'):
                    result[f'{phase}_error'] = previous[f'{phase}_error']
                if phase == 'lvs':
                    result['lvs_reused'] = True
                result['artifacts'][phase] = previous_artifacts
                return previous[phase] == 'pass'
            phase_name = 'staging_audit' if phase == 'audit' else 'project_lvs' if phase == 'lvs' else 'project_drc'
            with STATE_LOCK:
                for key in list(state['steps']):
                    if key.startswith(f'{phase_name}-{local["chip"]}-{team}-'):
                        state['steps'].pop(key)
            isolated = {**config, '_quiet': True, 'commands': {phase_name: templates}}
            try:
                commands(isolated, phase_name, local, run, state)
                with STATE_LOCK:
                    result[phase] = 'pass'
                    result['artifacts'][phase] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                                                  for path in artifact_paths if path.is_file()}
                return True
            except (OSError, ValueError) as exc:
                with STATE_LOCK:
                    result[phase] = 'fail'
                    result['artifacts'][phase] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                                                  for path in artifact_paths if path.is_file()}
                    result[f'{phase}_error'] = str(exc)
                return False
        display.update(team, 'auditing')
        if not execute('audit', audit_commands):
            result['status'] = 'audit error'
            result['drc'] = 'error'
            result['drc_outcome'] = 'not_run'
            result['drc_error'] = 'DRC not run because audit failed'
            if matching:
                shared_root.mkdir(parents=True, exist_ok=True)
                save(shared_path, drc_cache)
            result['drc_decision'] = {**decision, 'action': 'not run', 'reason': 'audit failed'}
            persist()
            display.update(team, result['status'])
            return False
        persist()
        def update_checks(status):
            result['status'] = status
            display.update(team, status)
            persist()
        tasks = {}
        passed = execute('drc', drc_commands) if reuse_drc else None
        lvs_passed = execute('lvs', lvs_commands) if lvs_commands and reuse_lvs else None
        if not reuse_drc:
            tasks['drc'] = lambda: execute('drc', drc_commands)
        if lvs_commands and not reuse_lvs:
            tasks['lvs'] = lambda: execute('lvs', lvs_commands)
        checked = concurrent_checks(tasks, update_checks)
        for value in checked.values():
            if isinstance(value, Exception):
                raise value
        passed = checked.get('drc', passed)
        lvs_passed = checked.get('lvs', lvs_passed)
        outcome = 'passed' if passed else drc_cache.get('outcome') if reuse_drc else None
        if not passed and not reuse_drc:
            for command in drc_commands:
                if '--output' in command:
                    status_path = Path(command[command.index('--output') + 1].format_map(local)) / 'drc-status.json'
                    try:
                        outcome = json.loads(status_path.read_text()).get('outcome')
                    except (OSError, ValueError):
                        pass
        if not passed and not outcome:
            # Older cached results have no explicit execution/violation outcome.
            outcome = 'execution_error'
            for path in result['artifacts'].get('drc', {}):
                try:
                    if ET.parse(path).findall('.//items/item'):
                        outcome = 'violations'
                        break
                except (OSError, ET.ParseError):
                    pass
        result['drc_outcome'] = outcome
        result['drc_cache'] = {'gds_sha256': gds_sha256, 'result': result['drc'], 'outcome': outcome,
                               'artifacts': result['artifacts'].get('drc', {}),
                               'error': result.get('drc_error'),
                               'source_run': drc_cache.get('source_run', str(run))
                               if result.get('drc_reused') else str(run)}
        result['drc_cache']['gds_file'] = result['gds_file']
        result['drc_cache'] = reconcile_drc(result['drc_cache'], expected_reports)
        result['drc'] = result['drc_cache']['result']
        result['drc_outcome'] = result['drc_cache'].get('outcome')
        if result['drc_cache'].get('error'):
            result['drc_error'] = result['drc_cache']['error']
        passed = result['drc'] == 'pass'
        shared_root.mkdir(parents=True, exist_ok=True)
        save(shared_path, result['drc_cache'])
        failures = [] if passed else ['drc fail' if result['drc'] == 'fail' else 'drc error']
        persist()
        if lvs_commands:
            if not lvs_passed:
                failures.append('lvs fail')
            with STATE_LOCK:
                result['artifacts']['lvs'] = {**result['artifacts'].get('lvs', {}), **{entry['log']: hashlib.sha256(Path(entry['log']).read_bytes()).hexdigest()
                    for key, entry in state['steps'].items()
                    if key.startswith(f'project_lvs-{local["chip"]}-{team}-') and Path(entry.get('log', '')).is_file()}}
            result['lvs_cache'] = {'fingerprint': fingerprints['lvs'], 'result': result['lvs'],
                                   'gds_sha256': gds_sha256,
                                   'error': result.get('lvs_error'), 'artifacts': result['artifacts'].get('lvs', {}),
                                   'source_run': lvs_cache.get('source_run', str(run)) if reuse_lvs else str(run)}
            lvs_shared.parent.mkdir(parents=True, exist_ok=True)
            save(lvs_shared, result['lvs_cache'])
        result['status'] = '; '.join(failures) if failures else 'passed'
        display.final_details[team] = project_result_sources(result)
        persist()
        display.update(team, result['status'])
        # Audit passed: DRC/LVS outcomes remain visible but do not gate assembly.
        return True

    display.start()
    try:
        with ThreadPoolExecutor(max_workers=jobs) as executor:
            results = list(executor.map(check, records))
    finally:
        display.finish()
    # Keep the combined staging CSV alongside per-project reports.
    csvs = [run / 'projects' / team / 'audit.csv' for team in teams]
    merge_audit_csvs(csvs, run / 'staging-audit.csv')
    if not all(results):
        raise ValueError('Staged project audit checks failed; see projects/<team>/status.json and per-project logs')
