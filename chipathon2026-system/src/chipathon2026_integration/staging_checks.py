"""Parallel, fingerprinted audit/DRC pipelines for staged projects."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
from pathlib import Path
import sys
import threading

from .errors import IntegrationError
from concurrent.futures import ThreadPoolExecutor


class Display:
    def __init__(self, teams, mode='auto', jobs=4):
        self.rows = dict.fromkeys(teams)
        self.lock = threading.Lock()
        self.drawn = False
        self.emitted = {}
        self.workers = {}
        self.slots = min(jobs, len(self.rows))
        self.width = max(1, shutil.get_terminal_size(fallback=(80, 24)).columns - 1)
        self.terminal = mode == 'tty' or (mode == 'auto' and sys.stdout.isatty())
        self.finished = False

    def update(self, team, status):
        with self.lock:
            self.rows[team] = status
            if self.terminal:
                if not self.drawn:
                    sys.stdout.write('\r\n' * self.slots)
                    self.drawn = True
                worker = threading.get_ident()
                if worker not in self.workers:
                    self.workers[worker] = len(self.workers)
                slot = self.workers[worker]
                distance = self.slots - slot
                line = '' if status in ('passed', 'audit error', 'drc error') else f'{team} [{status}]'
                # Each pool worker owns one reusable row; clear it before writing.
                sys.stdout.write(f'\033[{distance}F\033[2K' + line[:self.width]
                                 + f'\033[{distance}E')
            elif self.emitted.get(team) != status:
                print(f'{team} [{status}]')
                self.emitted[team] = status
            sys.stdout.flush()

    def finish(self):
        with self.lock:
            if self.finished:
                return
            self.finished = True
            if self.terminal and self.drawn:
                sys.stdout.write(f'\033[{self.slots}F')
                for _ in range(self.slots):
                    sys.stdout.write('\r\033[2K\r\n')
                sys.stdout.write(f'\033[{self.slots}F')
            for team in sorted(self.rows):
                status = self.rows[team]
                if status is not None:
                    prefix = '\r\033[2K' if self.terminal else ''
                    ending = '\r\n' if self.terminal else '\n'
                    sys.stdout.write(f'{prefix}{team} [{status}]' + ending)
            sys.stdout.flush()


def validate_projects(config, staging, run, state, values, report):
    from .workflow import commands, snapshot, save, STATE_LOCK
    from .gds_project_audit import parse_download_report
    records = parse_download_report(report)
    teams = [record.team for record in records]
    jobs = config.get('_jobs', config.get('jobs', 4))
    display = Display(teams, config.get('_progress', config.get('progress', 'auto')), jobs=jobs)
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
    for command in config['commands']['staging_audit'] + config['commands']['project_drc']:
        executable = shutil.which(command[0])
        if executable and Path(executable).is_file():
            tools[executable] = hashlib.sha256(Path(executable).read_bytes()).hexdigest()
    klayout = shutil.which('klayout')
    if klayout and Path(klayout).is_file():
        tools[klayout] = hashlib.sha256(Path(klayout).read_bytes()).hexdigest()
    code = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (Path(__file__), Path(__file__).with_name('gds_project_audit.py'),
                         Path(__file__).with_name('klayout_gds_inspect.py'),
                         Path(__file__).with_name('workflow_check.py'))}

    def check(record):
        team = record.team
        directory = run / 'projects' / team
        directory.mkdir(parents=True, exist_ok=True)
        project_report = directory / 'staging.report'
        project_report.write_text(f'Data root: {staging}\n{team}: staged files\n' + ''.join(
            f'  {key}: {value}\n' for key, value in record.fields.items() if key != 'project_root'))
        chip = next((chip for chip in config['chips'] if team in chip['projects']), None)
        local = {**values, 'team': team, 'chip': chip['name'] if chip else team,
                 'staging_report': str(project_report)}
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
        fingerprints = {}
        project_files = snapshot(staging / team)
        gds_sha256 = None
        try:
            from .lvs import resolve_project_data
            _, _, gds_path = resolve_project_data(staging, team)
            gds_sha256 = hashlib.sha256(gds_path.read_bytes()).hexdigest()
        except (OSError, ValueError, KeyError, TypeError, IntegrationError):
            # An unresolved layout can still produce a cached execution failure.
            pass
        for phase, templates in [('audit', audit_commands), ('drc', drc_commands)]:
            phase_code = {name: digest for name, digest in code.items()
                          if name == 'staging_checks.py' or
                          (phase == 'audit' and name in ('gds_project_audit.py', 'klayout_gds_inspect.py')) or
                          (phase == 'drc' and name == 'workflow_check.py')}
            payload = {'files': project_files,
                       'commands': templates, 'pdk': pdk_files, 'code': phase_code, 'tools': tools}
            fingerprints[phase] = (gds_sha256 if phase == 'drc' else
                                   hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest())
        previous = cache.get(team, {})
        shared_root = staging.parent / '.chipathon-drc-cache' / hashlib.sha256(str(staging.resolve()).encode()).hexdigest()
        shared_path = shared_root / f'{team}.json'
        drc_cache = previous.get('drc_cache', {})
        if shared_path.is_file():
            try:
                drc_cache = json.loads(shared_path.read_text())
            except (OSError, ValueError):
                pass
        result = {'audit': None, 'drc': None, 'fingerprints': fingerprints,
                  'status': 'auditing', 'report': str(directory / 'audit.csv'), 'artifacts': {},
                  'drc_cache': drc_cache}
        def persist():
            with STATE_LOCK:
                cache[team] = dict(result)
                save(run / 'state.json', state)
                save(directory / 'status.json', result)
        def execute(phase, templates):
            if (phase == 'drc' and not config.get('_force_checks')
                    and 'gds_sha256' in drc_cache and drc_cache['gds_sha256'] == gds_sha256
                    and drc_cache.get('result') in ('pass', 'fail')):
                result['drc_reused'] = True
                result['drc'] = drc_cache['result']
                result['artifacts']['drc'] = drc_cache.get('artifacts', {})
                if drc_cache.get('error'):
                    result['drc_error'] = drc_cache['error']
                return drc_cache['result'] == 'pass'
            artifact_paths = [directory / 'audit.csv'] if phase == 'audit' else []
            if phase == 'drc':
                for command in templates:
                    if '--output' in command:
                        artifact_paths.append(Path(command[command.index('--output') + 1].format_map(local)) / 'drc.lyrdb')
            previous_artifacts = previous.get('artifacts', {}).get(phase, {})
            artifacts_intact = all(Path(path).is_file() and hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest
                                   for path, digest in previous_artifacts.items())
            if (phase != 'drc' and not config.get('_force_checks') and artifacts_intact and previous.get('fingerprints', {}).get(phase) == fingerprints[phase]
                    and previous.get(phase) in ('pass', 'fail')):
                result[phase] = previous[phase]
                result['artifacts'][phase] = previous_artifacts
                return previous[phase] == 'pass'
            phase_name = 'staging_audit' if phase == 'audit' else 'project_drc'
            with STATE_LOCK:
                for key in list(state['steps']):
                    if key.startswith(f'{phase_name}-{local["chip"]}-{team}-'):
                        state['steps'].pop(key)
            isolated = {**config, '_quiet': True, 'commands': {phase_name: templates}}
            try:
                commands(isolated, phase_name, local, run, state)
                result[phase] = 'pass'
                result['artifacts'][phase] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                                              for path in artifact_paths if path.is_file()}
                return True
            except (OSError, ValueError) as exc:
                result[phase] = 'fail'
                result['artifacts'][phase] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                                              for path in artifact_paths if path.is_file()}
                result[f'{phase}_error'] = str(exc)
                return False
        display.update(team, 'auditing')
        if not execute('audit', audit_commands):
            result['status'] = 'audit error'
            persist()
            display.update(team, result['status'])
            return False
        persist()
        display.update(team, 'drc checking')
        result['status'] = 'drc checking'
        persist()
        passed = execute('drc', drc_commands)
        result['drc_cache'] = {'gds_sha256': gds_sha256, 'result': result['drc'],
                               'artifacts': result['artifacts'].get('drc', {}),
                               'error': result.get('drc_error'),
                               'source_run': drc_cache.get('source_run', str(run))
                               if result.get('drc_reused') else str(run)}
        shared_root.mkdir(parents=True, exist_ok=True)
        save(shared_path, result['drc_cache'])
        result['status'] = 'passed' if passed else 'drc error'
        persist()
        display.update(team, result['status'])
        return passed

    try:
        with ThreadPoolExecutor(max_workers=jobs) as executor:
            results = list(executor.map(check, records))
    finally:
        display.finish()
    # Keep the combined staging CSV alongside per-project reports.
    csvs = [run / 'projects' / team / 'audit.csv' for team in teams]
    header = None
    rows = []
    for path in csvs:
        if path.exists():
            with path.open(newline='') as handle:
                reader = csv.DictReader(handle)
                header = header or reader.fieldnames
                rows.extend(reader)
    if header:
        with (run / 'staging-audit.csv').open('w', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            writer.writerows(rows)
    if not all(results):
        raise ValueError('Staged project checks failed; see projects/<team>/status.json and per-project logs')
