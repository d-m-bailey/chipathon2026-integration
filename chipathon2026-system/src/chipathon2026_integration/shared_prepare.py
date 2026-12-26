"""Completed download snapshots that can initialize independent chip runs."""
import hashlib
import json
import shutil
from pathlib import Path


def record_preparation(run, data, teams, state, *, audit_available):
    from .workflow import save, staging_snapshot, unavailable_projects
    teams = sorted(set(teams) - unavailable_projects(data))
    hashes = staging_snapshot(data, {'chips': [{'projects': teams}]})
    artifacts = {}
    logs = [Path(value['log']) for key, value in state['steps'].items()
            if key.startswith('audit-') and value.get('log')]
    for path in ([run / 'audit.csv'] if audit_available else []) + logs:
        if path.is_file():
            artifacts[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    record = {'schema_version': 1, 'data_root': str(data.resolve()), 'projects': teams,
              'candidates': hashes, 'repository_updates': state.get('repository_updates', {}),
              'audit_steps': {key: value for key, value in state['steps'].items() if key.startswith('audit-')},
              'artifacts': artifacts}
    save(run / 'prepare.json', record)
    state['prepare_snapshot_sha256'] = hashlib.sha256((run / 'prepare.json').read_bytes()).hexdigest()
    save(run / 'state.json', state)


def validate_import(source, run, data, config):
    from .workflow import scoped_staging_hashes, staging_snapshot, unavailable_projects
    source = source.resolve()
    if source == run.resolve():
        raise ValueError('Shared prepare source and destination runs must differ')
    path = source / 'prepare.json'
    if not path.is_file():
        raise ValueError(f'No completed shared preparation snapshot: {path}; run prepare there with the updated tools')
    if path.is_symlink():
        raise ValueError(f'Shared prepare snapshot must not be a symlink: {path}')
    raw = path.read_bytes()
    source_state = json.loads((source / 'state.json').read_text())
    if source_state.get('prepare_snapshot_sha256') != hashlib.sha256(raw).hexdigest():
        raise ValueError(f'Source run has no current completed preparation: {source}')
    record = json.loads(raw)
    if record.get('schema_version') != 1 or not isinstance(record.get('candidates'), dict):
        raise ValueError(f'Invalid shared preparation snapshot: {path}')
    if Path(record.get('data_root', '')).resolve() != data.resolve():
        raise ValueError('Shared prepare import requires the same download data directory')
    teams = {team for chip in config['chips'] for team in chip['projects']}
    missing = teams - set(record.get('projects', []))
    if missing:
        raise ValueError('Shared prepare does not cover projects: ' + ', '.join(sorted(missing)))
    unavailable = teams & unavailable_projects(data)
    if unavailable:
        raise ValueError('Shared prepare projects currently unavailable: ' + ', '.join(sorted(unavailable)))
    expected = scoped_staging_hashes(record['candidates'], config)
    current = staging_snapshot(data, config)
    changed = sorted(name for name in expected.keys() | current.keys() if expected.get(name) != current.get(name))
    if changed:
        raise ValueError('Downloaded files changed since shared prepare: ' + ', '.join(changed)
                         + '; refresh the source preparation before importing')
    artifacts = {}
    for name, digest in record.get('artifacts', {}).items():
        if Path(name).name != name:
            raise ValueError(f'Invalid shared prepare artifact path: {name}')
        artifact = source / name
        if artifact.is_symlink() or not artifact.is_file() or hashlib.sha256(artifact.read_bytes()).hexdigest() != digest:
            raise ValueError(f'Shared prepare audit artifact changed or missing: {artifact}')
        artifacts[name] = artifact.read_bytes()
    return source, raw, record, expected, artifacts


def import_preparation(validated, run, data, staging, config, state):
    from .workflow import save, staging_snapshot, available_candidate
    source, raw, record, candidates, artifacts = validated
    baseline = staging_snapshot(staging, config)
    teams = {team for chip in config['chips'] for team in chip['projects']}
    state.update(candidates=candidates, baseline=baseline,
        changes={name: {'candidate': candidates.get(name), 'staged': baseline.get(name)}
                 for name in sorted(candidates.keys() | baseline.keys())
                 if available_candidate(name, set(), teams) and candidates.get(name) != baseline.get(name)},
        repository_updates={team: value for team, value in record.get('repository_updates', {}).items() if team in teams},
        unavailable_projects=[],
        imported_prepare={'source_run': str(source), 'snapshot_sha256': hashlib.sha256(raw).hexdigest(),
                          'audit_steps': record.get('audit_steps', {})})
    destination = run / 'imported-prepare'
    if destination.is_symlink():
        raise ValueError(f'Imported preparation directory must not be a symlink: {destination}')
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir()
    (destination / 'prepare.json').write_bytes(raw)
    if 'audit.csv' not in artifacts:
        (run / 'audit.csv').unlink(missing_ok=True)
    for name, contents in artifacts.items():
        (destination / name).write_bytes(contents)
        if name == 'audit.csv':
            (run / name).write_bytes(contents)
    save(run / 'state.json', state)
    save(run / 'selection.json', {'files': []})
    print(f'Imported preparation from {source}; no downloads or global audit run.')
    print('Preparation complete. Run stage to review projects interactively.')
