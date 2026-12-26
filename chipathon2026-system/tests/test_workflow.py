import json
import sys
from pathlib import Path

import yaml
import pytest

from chipathon2026_integration.workflow import main


def setup(tmp_path):
    (tmp_path / 'data/A01').mkdir(parents=True)
    (tmp_path / 'data/A01/info.yaml').write_text('new')
    script = tmp_path / 'record.py'
    script.write_text('import sys\nfrom pathlib import Path\np=Path("order")\np.open("a").write(sys.argv[1]+"\\n")\n')
    phases = ['download', 'audit', 'audit', 'project_drc', 'project_lvs', 'integrate', 'top_drc', 'top_lvs']
    examples = Path(__file__).resolve().parents[1] / 'examples'
    (tmp_path / 'base_chip.yaml').write_bytes((examples / 'base_chip.yaml').read_bytes())
    (tmp_path / 'chip.yaml').write_text(yaml.safe_dump(dict(
        schema_version=2, base_chip='base_chip.yaml',
        chip=dict(name='chip', minimum_project_gap_um=10),
        projects=[dict(team='A01', variant='A', quadrant='NW')],
    )))
    config = tmp_path / 'workflow.yaml'
    config.write_text(yaml.safe_dump(dict(chips=[dict(config='chip.yaml')],
                                        commands={p: [[sys.executable, str(script), p]] for p in phases})))
    run = tmp_path / 'run'
    def invoke(action, force=False):
        return main([action, '--config', str(config), '--run', str(run)] + (['--force-checks'] if force else []))
    return run, invoke


def test_order_and_resume(tmp_path):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    assert (tmp_path / 'integration-data/A01/info.yaml').read_text() == 'new'
    assert invoke('build') == 0
    assert invoke('build') == 0
    order = (tmp_path / 'order').read_text().splitlines()
    assert order[:3] == ['download', 'audit', 'audit']
    assert set(order[3:5]) == {'project_drc', 'project_lvs'}
    assert order[5] == 'integrate'
    assert set(order[6:]) == {'top_drc', 'top_lvs'}
    assert len(order) == 8


def test_review_hash_guard(tmp_path):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    (tmp_path / 'data/A01/info.yaml').write_text('changed after review')
    assert invoke('stage') == 1
    assert not (tmp_path / 'integration-data').exists()


def test_staged_hash_guard(tmp_path):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    (tmp_path / 'integration-data/A01/info.yaml').write_text('modified')
    assert invoke('build') == 1
    order = (tmp_path / 'order').read_text().splitlines()
    assert order[:3] == ['download', 'audit', 'audit']
    assert sorted(order[3:]) == ['project_drc', 'project_lvs']


def test_project_lvs_failure_does_not_block_build(tmp_path):
    run, invoke = setup(tmp_path)
    config = tmp_path / 'workflow.yaml'
    value = yaml.safe_load(config.read_text())
    value['commands']['project_lvs'] = [[sys.executable, '-c', 'raise SystemExit(7)']]
    config.write_text(yaml.safe_dump(value))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    assert invoke('build') == 0
    assert 'top_drc' in (tmp_path / 'order').read_text()
    state = json.loads((run / 'state.json').read_text())
    assert state['steps']['project_lvs-chip-A01-0']['returncode'] == 7

    status = json.loads((run / 'projects/A01/status.json').read_text())
    assert status['lvs'] == 'fail'
    assert status['status'] == 'lvs fail'


def test_incremental_reuses_only_intact_files(tmp_path, monkeypatch):
    import hashlib
    from chipathon2026_integration import fullchip_lvs as module
    repo_list = tmp_path / 'repo.list'
    repo_list.write_text('A01 owner/repo\n')
    data = tmp_path / 'data'
    (data / 'A01').mkdir(parents=True)
    info = data / 'A01/info.yaml'
    info.write_text('original')
    cached = {'team': 'A01', 'repository': 'owner/repo', 'revision': 'abc',
              'info': {'local_path': str(info), 'sha256': hashlib.sha256(info.read_bytes()).hexdigest()}}
    (data / 'download_manifest.json').write_text(json.dumps({'projects': [cached]}))
    monkeypatch.setattr(module, 'resolve_default_branch', lambda repo: 'main')
    monkeypatch.setattr(module, 'resolve_repo_revision', lambda repo, branch: 'abc')
    calls = []
    def download(*args, **kwargs):
        calls.append(kwargs)
        return cached
    monkeypatch.setattr(module, '_download_project', download)
    assert module.download_projects(repo_list, data, incremental=True)['projects'] == [cached]
    assert not calls
    info.write_text('modified')
    module.download_projects(repo_list, data, incremental=True)
    assert len(calls) == 1
    assert calls[0]['resolved_revision'] == 'abc'
    assert list((data / '.history').rglob('info.yaml'))


def test_drc_report_violations_fail_and_public_top(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow_check
    layout = tmp_path / 'chip.gds'
    layout.write_bytes(b'layout')
    config = tmp_path / 'lvs.json'
    config.write_text(json.dumps({'LAYOUT_FILE': str(layout), 'TOP_LAYOUT': 'chip_lvs'}))
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'hashes': {}, 'top_config': str(config), 'chip_name': 'chip',
        'environment': {'PDK_ROOT': str(tmp_path), 'PDK': 'gf180mcuD'}}))
    def run(argv, **kwargs):
        assert 'topcell=chip' in argv
        assert 'decks=all,-cup' in argv
        report = Path(next(a.removeprefix('report=') for a in argv if a.startswith('report=')))
        report.write_text('<report-database><items><item/></items></report-database>')
        from types import SimpleNamespace
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(workflow_check.subprocess, 'run', run)
    assert workflow_check.main(['drc', '--manifest', str(manifest), '--output', str(tmp_path / 'checks')]) == 1


def test_incremental_cli_rewrites_complete_report_in_repo_order(tmp_path, monkeypatch):
    import hashlib
    from chipathon2026_integration import fullchip_lvs as downloader
    from chipathon2026_integration.fullchip_lvs_cli import download_main, write_download_report

    data = tmp_path / 'data'
    def project(team):
        root = data / team
        root.mkdir(parents=True)
        entry = {'team': team, 'repository': f'owner/{team}', 'ref': 'main',
                 'revision': 'unchanged', 'commit_date': '2026-12-05',
                 'top_layout': f'{team}_core', 'export_control': None,
                 'source_warnings': [{'repository_path': 'core.v', 'message': 'retained warning'}]}
        for key, filename in [('info', 'info.yaml'), ('lvs_config', 'lvs_config.json'), ('layout_file', 'core.gds')]:
            path = root / filename
            path.write_text(team + filename)
            entry[key] = {'local_path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        return entry

    first, second, changed = [project(team) for team in ['A01', 'B02', 'C03']]
    (data / 'download_manifest.json').write_text(json.dumps({'projects': [first, second]}))
    repo_list = tmp_path / 'repo.list'
    repo_list.write_text('B02 owner/B02\nC03 owner/C03\nA01 owner/A01\nD04 owner/D04\n')
    monkeypatch.setattr(downloader, 'resolve_default_branch', lambda repo: 'main')
    monkeypatch.setattr(downloader, 'resolve_repo_revision', lambda repo, branch: 'unchanged')
    calls = []
    def download(session, repo, root, fields, **kwargs):
        calls.append(repo.team)
        if repo.team == 'D04':
            raise downloader.ConfigError('missing info.yaml')
        return project('C03')
    monkeypatch.setattr(downloader, '_download_project', download)
    report = data / 'download.report'
    report.write_text('stale report')
    assert download_main([str(repo_list), '--data-root', str(data), '--incremental']) == 1
    assert calls == ['C03', 'D04']
    text = report.read_text()
    assert text.index('B02:') < text.index('C03:') < text.index('A01:') < text.index('D04:')
    for team in ['B02', 'C03', 'A01']:
        block = text.split(f'{team}: owner/')[1].split('\n\n')[0]
        fields = ['  info.yaml:', '  lvs_config:', '  export_control:', '  TOP_LAYOUT:', '  GDS saved:', '  WARNING:']
        positions = [block.index(field) for field in fields]
        assert positions == sorted(positions)
    assert 'Successful: 3\nFailed: 1\n' in text
    # Both the default report and an explicit owner-facing report are refreshed.
    explicit = tmp_path / 'owners.report'
    explicit.write_text('stale')
    assert download_main([str(repo_list), '--data-root', str(data), '--incremental', '--report', str(explicit)]) == 1
    manifest = json.loads((data / 'download_manifest.json').read_text())
    expected = tmp_path / 'expected.report'
    write_download_report(expected, manifest)
    assert explicit.read_text() == expected.read_text()


def test_chip_yaml_change_invalidates_run(tmp_path):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    chip_path = tmp_path / 'chip.yaml'
    chip = yaml.safe_load(chip_path.read_text())
    chip['chip']['name'] = 'renamed_chip'
    chip_path.write_text(yaml.safe_dump(chip))
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 1
    assert not (tmp_path / 'integration-data').exists()


def test_workflow_rejects_duplicate_chip_metadata(tmp_path):
    run, invoke = setup(tmp_path)
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['chips'][0]['projects'] = ['B02']
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 1
    assert not (tmp_path / 'order').exists()


def test_tool_defaults_follow_package_repository_from_other_directory(tmp_path, monkeypatch):
    from chipathon2026_integration.fullchip_cli import parser as integration_parser
    from chipathon2026_integration.fullchip_lvs_cli import parser as lvs_parser
    from chipathon2026_integration.paths import REPOSITORY_ROOT
    monkeypatch.chdir(tmp_path)
    args = integration_parser().parse_args([
        'chip.yaml', '--tech-pdk', '/pdks/gf180mcuD', '--output-root', 'output'])
    assert args.padring == REPOSITORY_ROOT / 'build/padring'
    assert args.lvs_root == REPOSITORY_ROOT / 'build/tools/extra_be_checks'
    assert lvs_parser().parse_args(['run', 'chip.yaml']).lvs_root == args.lvs_root
    overridden = integration_parser().parse_args([
        'chip.yaml', '--tech-pdk', '/pdks/gf180mcuD', '--output-root', 'output',
        '--padring', '/custom/padring', '--lvs-root', '/custom/lvs'])
    assert overridden.padring == Path('/custom/padring')
    assert overridden.lvs_root == Path('/custom/lvs')


def test_environment_expansion_and_resume_guard(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['commands']['download'][0].extend(['${PDK_ROOT}/${PDK}'])
    path.write_text(yaml.safe_dump(config))
    monkeypatch.setenv('PDK_ROOT', '/pdks with spaces/{literal}')
    monkeypatch.setenv('PDK', 'gf180mcuD')
    assert invoke('prepare') == 0
    state = json.loads((run / 'state.json').read_text())
    assert state['steps']['download---0']['argv'][-1] == '/pdks with spaces/{literal}/gf180mcuD'
    monkeypatch.setenv('PDK', 'other')
    assert invoke('stage') == 1


def test_missing_environment_fails_before_commands(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['commands']['integrate'][0].append('$PDK_ROOT')
    path.write_text(yaml.safe_dump(config))
    monkeypatch.delenv('PDK_ROOT', raising=False)
    assert invoke('prepare') == 1
    assert not (tmp_path / 'order').exists()


def test_workflow_base_chip_override_used_for_discovery_and_integration(tmp_path):
    run, invoke = setup(tmp_path)
    chip_path = tmp_path / 'chip.yaml'
    chip = yaml.safe_load(chip_path.read_text())
    chip['base_chip'] = '/missing/original/base.yaml'
    chip_path.write_text(yaml.safe_dump(chip))
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['base_chip'] = 'base_chip.yaml'
    config['commands']['integrate'][0].extend(['--base-chip', '{base_chip}'])
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    assert invoke('build') == 0
    state = json.loads((run / 'state.json').read_text())
    assert state['steps']['integrate-chip--0']['argv'][-2:] == [
        '--base-chip', str(tmp_path / 'base_chip.yaml')]


def test_explicit_repo_list_and_block_table_parameters(tmp_path):
    run, invoke = setup(tmp_path)
    table = Path(__file__).resolve().parents[1] / 'src/chipathon2026_integration/blocks.data'
    (tmp_path / 'custom.blocks').write_bytes(table.read_bytes())
    (tmp_path / 'custom.repos').write_text('A01 owner/repo\n')
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config.update(repo_list='custom.repos', block_data='custom.blocks')
    config['commands']['download'][0].extend(['{repo_list}', '{block_data}'])
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    state = json.loads((run / 'state.json').read_text())
    assert state['steps']['download---0']['argv'][-2:] == [
        str(tmp_path / 'custom.repos'), str(tmp_path / 'custom.blocks')]
    (tmp_path / 'custom.repos').write_text('A01 owner/changed\n')
    assert invoke('stage') == 1


def test_command_output_reaches_screen_and_log_with_failure_status(tmp_path, capsys):
    from chipathon2026_integration.workflow import commands
    config = {'_cwd': str(tmp_path), 'commands': {'audit': [[sys.executable, '-c',
        'import sys; print("progress", flush=True); print("diagnostic", file=sys.stderr); sys.exit(7)']]}}
    state = {'steps': {}}
    import pytest
    with pytest.raises(ValueError, match=r'failed \(7\)'):
        commands(config, 'audit', {}, tmp_path, state)
    screen = capsys.readouterr().out
    log = (tmp_path / 'audit---0.log').read_text()
    assert log == 'progress\ndiagnostic\n'
    assert log in screen
    assert state['steps']['audit---0']['returncode'] == 7


def test_download_warning_summary_and_complete_project_log(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    from chipathon2026_integration import fullchip_lvs as downloader
    def download(*args, **kwargs):
        print('downloading A02')
        downloader._print_source_warnings('A02', 'core.v', [
            {'message': 'first missing supply'}, {'message': 'second missing supply'}])
        downloader._print_source_warnings('A02', 'other.v', [{'message': 'single warning'}])
        return {'team': 'A02'}
    monkeypatch.setattr(downloader, '_download_project', download)
    downloader._download_with_log(None, SimpleNamespace(team='A02'), tmp_path, {})
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        '[A02] WARNING: core.v: first missing supply ...',
        '[A02] WARNING: other.v: single warning']
    log = (tmp_path / '.download_logs/A02.log').read_text()
    assert log.splitlines() == ['downloading A02',
        '[A02] WARNING: core.v: first missing supply',
        '[A02] WARNING: core.v: second missing supply',
        '[A02] WARNING: other.v: single warning']


def test_interactive_merge_preserves_local_config_and_obsolete_files(tmp_path, monkeypatch, capsys):
    run, invoke = setup(tmp_path)
    staging = tmp_path / 'integration-data/A01'
    staging.mkdir(parents=True)
    (staging / 'lvs_config.json').write_text('local config')
    (staging / 'obsolete.v').write_text('keep me')
    (tmp_path / 'data/A01/lvs_config.json').write_text('downloaded config')
    manifest = {'projects': [{'team': 'A01', 'repository': 'owner/repo',
        'commit_date': '2026-12-09', 'revision': 'abc123',
        'lvs_config': {'local_path': str(tmp_path / 'data/A01/lvs_config.json')}}]}
    (tmp_path / 'data/download_manifest.json').write_text(json.dumps(manifest))
    assert invoke('prepare') == 0
    answers = iter(['m', '', '', 'y'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    assert invoke('stage') == 0
    assert (staging / 'lvs_config.json').read_text() == 'local config'
    assert (staging / 'obsolete.v').read_text() == 'keep me'
    assert (staging / 'info.yaml').read_text() == 'new'
    assert json.loads((run / 'selection.json').read_text())['files'] == ['A01/info.yaml']
    screen = capsys.readouterr().out
    assert '2026-12-09 commit abc123' in screen


def test_interactive_replace_deletes_obsolete_files(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    staging = tmp_path / 'integration-data/A01'
    staging.mkdir(parents=True)
    (staging / 'obsolete.v').write_text('remove me')
    assert invoke('prepare') == 0
    answers = iter(['r', 'y'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    assert invoke('stage') == 0
    assert not (staging / 'obsolete.v').exists()
    assert (run / 'staging-before/A01/obsolete.v').read_text() == 'remove me'


def test_interactive_decline_makes_no_staging_changes(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    answers = iter(['r', 'n'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    assert invoke('stage') == 0
    assert not (tmp_path / 'integration-data').exists()
    assert json.loads((run / 'selection.json').read_text())['files'] == []


def test_staging_report_resolves_preserved_local_layout(tmp_path):
    from chipathon2026_integration.workflow import audit_staging, snapshot
    from chipathon2026_integration.gds_project_audit import parse_download_report
    staging = tmp_path / 'staged'
    project = staging / 'A01'
    project.mkdir(parents=True)
    (project / 'info.yaml').write_text('project:\n  lvs_config: local.json\n')
    (project / 'local.json').write_text(json.dumps({'TOP_LAYOUT': 'local_top',
        'LAYOUT_FILE': '$UPRJ_ROOT/local.gds'}))
    (project / 'local.gds').write_bytes(b'local layout')
    state = {'steps': {}, 'staged_hashes': snapshot(staging)}
    config = {'_cwd': str(tmp_path), 'chips': [{'projects': ['A01']}],
              'commands': {'staging_audit': [[sys.executable, '-c', 'pass']]}}
    audit_staging(config, staging, tmp_path, state, {})
    records = parse_download_report(tmp_path / 'staging.report')
    assert records[0].top_layout == 'local_top'
    assert records[0].gds_saved == str(project / 'local.gds')
    assert records[0].fields['lvs_config'] == str(project / 'local.json')


def test_staging_audit_failure_blocks_build_and_can_resume(tmp_path):
    run, invoke = setup(tmp_path)
    sentinel = tmp_path / 'fail-audit'
    sentinel.touch()
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['commands']['staging_audit'] = [[sys.executable, '-c',
        'from pathlib import Path; raise SystemExit(5 if Path("fail-audit").exists() else 0)']]
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 1
    assert (tmp_path / 'integration-data/A01/info.yaml').read_text() == 'new'
    assert invoke('build') == 1
    assert 'integrate' not in (tmp_path / 'order').read_text()
    sentinel.unlink()
    assert invoke('stage', force=True) == 0
    assert invoke('build') == 0


def test_staged_download_report_is_not_a_candidate_or_review_guard(tmp_path):
    run, invoke = setup(tmp_path)
    staging = tmp_path / 'integration-data'
    staging.mkdir()
    (staging / 'download.report').write_text('previous operational report')
    (tmp_path / 'data/download.report').write_text('current operational report')
    assert invoke('prepare') == 0
    state = json.loads((run / 'state.json').read_text())
    assert 'download.report' not in state['changes']
    # Simulate state produced before the operational-file filtering fix.
    state['baseline']['download.report'] = 'legacy operational hash'
    state['changes']['download.report'] = {'candidate': None, 'staged': state['baseline']['download.report']}
    (run / 'state.json').write_text(json.dumps(state))
    (tmp_path / 'data/download.report').write_text('regenerated operational report')
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    assert (staging / 'download.report').read_text() == 'previous operational report'
    assert (staging / 'A01/info.yaml').read_text() == 'new'


def test_restage_refreshes_diffs_preserves_backups_and_invalidates_checks(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    assert invoke('build') == 0
    (tmp_path / 'data/A01/info.yaml').write_text('new revision')
    answers = iter(['r', 'y'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    assert invoke('stage') == 0
    assert (tmp_path / 'integration-data/A01/info.yaml').read_text() == 'new revision'
    assert (run / 'staging-before-2/A01/info.yaml').read_text() == 'new'
    assert (run / 'selection-1.json').exists()
    assert (run / 'selection-2.json').exists()
    state = json.loads((run / 'state.json').read_text())
    assert 'status' not in state
    assert state['invalidated_results']
    assert not any(key.startswith('integrate-') for key in state['steps'])
    assert invoke('build') == 0
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 2


def test_restage_skipped_files_are_prompted_again(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    answers = iter(['s'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    assert invoke('stage') == 0
    (tmp_path / 'data/A01/info.yaml').write_text('latest candidate')
    answers = iter(['r', 'y'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    assert invoke('stage') == 0
    assert (tmp_path / 'integration-data/A01/info.yaml').read_text() == 'latest candidate'


def test_files_changed_during_restage_review_are_rejected(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    answers = iter(['r', 'y'])
    def answer(prompt):
        reply = next(answers)
        if reply == 'y':
            (tmp_path / 'data/A01/info.yaml').write_text('changed during confirmation')
        return reply
    monkeypatch.setattr('builtins.input', answer)
    assert invoke('stage') == 1
    assert not (tmp_path / 'integration-data').exists()


def test_build_skips_unreferenced_projects_and_deleted_backups(tmp_path, capsys):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    path = run / 'state.json'
    state = json.loads(path.read_text())
    state['selected'].extend(['A56.1205/old.gds', 'B11.1205/old.gds',
                              'D04/info.yaml', 'export_control/D04_export.pdf'])
    path.write_text(json.dumps(state))
    assert invoke('build') == 0
    state = json.loads(path.read_text())
    assert state['affected_chips'] == ['chip']
    assert 'D04' in state['unreferenced_selections']
    assert 'A56.1205' in capsys.readouterr().out
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 1


def test_build_with_no_referenced_selections_checks_chips_missing_status(tmp_path, capsys):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    path = run / 'state.json'
    state = json.loads(path.read_text())
    state['selected'] = ['D04/info.yaml']
    path.write_text(json.dumps(state))
    assert invoke('build') == 0
    assert 'integrate' in (tmp_path / 'order').read_text()
    assert invoke('build') == 0
    assert 'No configured chips are affected' in capsys.readouterr().out
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 1


def test_example_generates_project_defs_before_chip_assembly():
    from chipathon2026_integration.project_defs_cli import parser as defs_parser
    from chipathon2026_integration.fullchip_cli import parser as chip_parser
    path = Path(__file__).resolve().parents[1] / 'examples/workflow.yaml'
    config = yaml.safe_load(path.read_text())
    commands = config['commands']['project_defs'] + config['commands']['integrate']
    assert commands[0][2] == 'chipathon-build-project-defs'
    assert commands[1][2] == 'chipathon-fullchip'
    values = dict(chip='test_chip', chip_config='/work/chip.yaml', base_chip='/work/base.yaml',
                  block_data='/work/blocks.data', staging_root='/work/staging', run_root='/work/run')
    def arguments(command):
        return [arg.replace('${PDK_ROOT}', '/pdks').replace('${PDK}', 'gf180mcuD').format_map(values)
                for arg in command[3:]]
    defs = defs_parser().parse_args(arguments(commands[0]))
    chip = chip_parser().parse_args(arguments(commands[1]))
    assert defs.output_dir == chip.project_root
    assert defs.data_root == chip.data_root
    assert defs.base_chip == chip.base_chip
    assert commands[0][1] == commands[1][1] == 'CHIPATHON_BLOCK_DATA={block_data}'


def test_project_defs_created_before_failing_staging_audit(tmp_path):
    run, invoke = setup(tmp_path)
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['commands']['project_defs'] = [[sys.executable, '-c',
        'from pathlib import Path; Path("canonical.def").write_text("interface")']]
    config['commands']['staging_audit'] = [[sys.executable, '-c',
        'from pathlib import Path; assert Path("canonical.def").exists(); raise SystemExit(3)']]
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 1
    assert (tmp_path / 'canonical.def').read_text() == 'interface'
    assert 'integrate' not in (tmp_path / 'order').read_text()
    state = json.loads((run / 'state.json').read_text())
    assert state['steps']['project_defs-chip--0']['returncode'] == 0
    assert state['steps']['staging_audit-chip-A01-0']['returncode'] == 3


def test_project_def_cli_requests_only_integration_variants(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chipathon2026_integration import project_defs_cli as cli
    monkeypatch.setattr(cli, 'load_chip_request', lambda *args, **kwargs: SimpleNamespace(
        projects=[SimpleNamespace(team='A43', variant='ACV'), SimpleNamespace(team='A20', variant='BH')]))
    called = []
    monkeypatch.setattr(cli, 'input_fingerprint', lambda *args: {'test': 'inputs'})
    def build(argv, **kwargs):
        called.append(argv)
        for target in argv:
            if target.startswith('project-def-'):
                team, variant = target.removeprefix('project-def-').split('/')
                root = tmp_path / team / 'project_defs' / variant
                root.mkdir(parents=True, exist_ok=True)
                (root / f'{team}_{variant}.def').write_text('DEF')
                (root / f'{team}_{variant}_interface.yaml').write_text('interface')
                (root / f'{team}_{variant}_stub.v').write_text('verilog stub')
                (root / f'{team}_{variant}_stub.spice').write_text('spice stub')
    monkeypatch.setattr(cli.subprocess, 'run', build)
    monkeypatch.setenv('CHIPATHON_BLOCK_DATA', str(tmp_path / 'custom.blocks'))
    assert cli.main(['chip.yaml', '--output-dir', str(tmp_path)]) == 0
    targets = [value for command in called for value in command if value.startswith('project-def-')]
    assert targets == ['project-def-A43/ACV', 'project-def-A20/BH']
    assert f'BLOCK_DATA={tmp_path / "custom.blocks"}' in called[0]
    assert cli.main(['chip.yaml', '--output-dir', str(tmp_path)]) == 0
    assert len(called) == 2


def test_def_freshness_tracks_gds_geometry_and_missing_outputs(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chipathon2026_integration import project_defs_cli as cli
    inputs = [tmp_path / name for name in ('info.yaml', 'lvs.json', 'project.gds')]
    for path in inputs:
        path.write_text('original')
    base = tmp_path / 'base.yaml'
    base.write_text('base')
    geometry = ['small']
    chip = SimpleNamespace(projects=[SimpleNamespace(team='A43', variant='ACV')],
                           base_chip=SimpleNamespace(path=base, variant=lambda code: geometry[0]))
    monkeypatch.setattr(cli, 'load_chip_request', lambda *args, **kwargs: chip)
    monkeypatch.setattr(cli, 'resolve_project_data', lambda *args: inputs)
    builds = []
    root = tmp_path / 'out/A43/project_defs/ACV'
    def build(argv, **kwargs):
        builds.append(argv)
        root.mkdir(parents=True, exist_ok=True)
        (root / 'A43_ACV.def').write_text('DEF')
        (root / 'A43_ACV_interface.yaml').write_text('interface')
        (root / 'A43_ACV_stub.v').write_text('verilog stub')
        (root / 'A43_ACV_stub.spice').write_text('spice stub')
    monkeypatch.setattr(cli.subprocess, 'run', build)
    arguments = ['chip.yaml', '--output-dir', str(tmp_path / 'out'), '--tech-pdk', str(tmp_path / 'pdk')]
    assert cli.main(arguments) == 0
    assert cli.main(arguments) == 0
    assert len(builds) == 1
    inputs[2].write_text('changed GDS')
    assert cli.main(arguments) == 0
    assert len(builds) == 2
    geometry[0] = 'larger'
    assert cli.main(arguments) == 0
    assert len(builds) == 3
    (root / 'A43_ACV.def').unlink()
    assert cli.main(arguments) == 0
    assert len(builds) == 4


def test_resumed_build_pulls_tools_and_invalidates_on_revision_change(tmp_path, monkeypatch):
    from chipathon2026_integration.workflow import update_workflow_lvs
    from chipathon2026_integration import fullchip_lvs
    calls = []
    revisions = iter(['old', 'old', 'new'])
    def ensure(root):
        calls.append(root)
        return next(revisions)
    monkeypatch.setattr(fullchip_lvs, 'ensure_lvs_root', ensure)
    config = {'_cwd': str(tmp_path), 'commands': {'integrate': [
        ['chipathon-fullchip', '{chip_config}', '--lvs-root', 'tools']]}}
    state = {'steps': {}}
    update_workflow_lvs(config, tmp_path, state, {})
    state['steps']['integrate-chip--0'] = {'returncode': 0}
    update_workflow_lvs(config, tmp_path, state, {})
    assert 'integrate-chip--0' in state['steps']
    update_workflow_lvs(config, tmp_path, state, {})
    assert 'integrate-chip--0' not in state['steps']
    assert calls == [tmp_path / 'tools'] * 3


def test_project_drc_resolves_home_in_generated_layout_path(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chipathon2026_integration import workflow_check
    monkeypatch.setenv('HOME', str(tmp_path))
    layout = tmp_path / 'integration-data/A23/design.gds'
    layout.parent.mkdir(parents=True)
    layout.write_bytes(b'GDS')
    config = tmp_path / 'A23_lvs_config.json'
    config.write_text(json.dumps({'A23_ROOT': '$HOME/integration-data/A23',
                                 'LAYOUT_FILE': '$A23_ROOT/design.gds', 'TOP_LAYOUT': 'sar_adc'}))
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'hashes': {}, 'project_configs': [str(config)],
        'environment': {'PDK_ROOT': str(tmp_path / 'pdks'), 'PDK': 'gf180mcuD'}}))
    def run(argv, **kwargs):
        assert f'input={layout}' in argv
        assert 'topcell=sar_adc' in argv
        assert 'decks=all,-cup,-density,-dummy' in argv
        report = Path(next(arg.removeprefix('report=') for arg in argv if arg.startswith('report=')))
        report.write_text('<report-database><items/></report-database>')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(workflow_check.subprocess, 'run', run)
    assert workflow_check.main(['drc', '--team', 'A23', '--manifest', str(manifest),
                                '--output', str(tmp_path / 'checks')]) == 0


def test_parallel_tasks_overlap_and_finish_before_return():
    import threading
    from chipathon2026_integration.workflow import parallel_tasks
    barrier = threading.Barrier(2)
    finished = []
    def task():
        barrier.wait(timeout=5)
        finished.append(True)
    parallel_tasks([task, task], 2)
    assert len(finished) == 2


def test_parallel_failure_stops_later_phase():
    import pytest
    from chipathon2026_integration.workflow import parallel_tasks
    phases = []
    def fail():
        raise ValueError('check failure')
    with pytest.raises(ValueError, match='check failure'):
        parallel_tasks([fail], 2)
        phases.append('top checks')
    assert phases == []


def test_stage_parallel_project_checks_continue_after_failure_and_cache(tmp_path, monkeypatch, capsys):
    from chipathon2026_integration.staging_checks import validate_projects
    from chipathon2026_integration.workflow import snapshot
    import threading
    import chipathon2026_integration.workflow as workflow
    staging = tmp_path / 'staging'
    report = tmp_path / 'staging.report'
    lines = [f'Data root: {staging}']
    for team in ['A01', 'B02']:
        (staging / team).mkdir(parents=True)
        (staging / team / 'info.yaml').write_text('original')
        lines.extend([f'{team}: staged', '  info.yaml: info.yaml', '  TOP_LAYOUT: core', '  GDS saved: core.gds'])
    report.write_text('\n'.join(lines) + '\n')
    barrier = threading.Barrier(2)
    calls = []
    def command(config, phase, values, run, state):
        team = values['team']
        calls.append((team, phase))
        if phase == 'staging_audit':
            barrier.wait(timeout=5)
            if team == 'A01':
                raise ValueError('pin mismatch')
    monkeypatch.setattr(workflow, 'commands', command)
    config = {'chips': [{'name': 'chip', 'projects': ['A01', 'B02']}], '_jobs': 2,
              'commands': {'staging_audit': [['audit', '{staging_report}']], 'project_drc': [['drc']]}}
    state = {'steps': {}, 'staged_hashes': snapshot(staging)}
    import pytest
    with pytest.raises(ValueError, match='checks failed'):
        validate_projects(config, staging, tmp_path, state, {}, report)
    assert state['project_checks']['A01']['audit'] == 'fail'
    assert state['project_checks']['A01']['drc'] == 'error'
    assert state['project_checks']['B02']['audit'] == 'pass'
    assert state['project_checks']['B02']['drc'] == 'pass'
    assert ('A01', 'project_drc') not in calls
    assert ('B02', 'project_drc') in calls
    count = len(calls)
    with pytest.raises(ValueError):
        validate_projects(config, staging, tmp_path, state, {}, report)
    assert len(calls) == count
    assert 'A01 [audit error]' in capsys.readouterr().out
    # Only the changed project's checks rerun.
    (staging / 'A01/info.yaml').write_text('corrected pins')
    def success(config, phase, values, run, state):
        calls.append((values['team'], phase))
    monkeypatch.setattr(workflow, 'commands', success)
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert calls[count:] == [('A01', 'staging_audit'), ('A01', 'project_drc')]
    assert state['project_checks']['A01']['status'] == 'passed'


def test_staged_drc_works_without_integrated_manifest(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow_check
    from types import SimpleNamespace
    project = tmp_path / 'staging/A01'
    project.mkdir(parents=True)
    info = project / 'info.yaml'
    config = project / 'lvs.json'
    layout = project / 'core.gds'
    layout.write_bytes(b'GDS')
    config.write_text(json.dumps({'LAYOUT_FILE': '$UPRJ_ROOT/core.gds', 'TOP_LAYOUT': 'core'}))
    monkeypatch.setattr(workflow_check, 'resolve_project_data', lambda *args: (info, config, layout))
    def run(argv, **kwargs):
        assert f'input={layout}' in argv
        report = Path(next(value.removeprefix('report=') for value in argv if value.startswith('report=')))
        report.write_text('<report-database><items/></report-database>')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(workflow_check.subprocess, 'run', run)
    assert workflow_check.main(['drc', '--data-root', str(project.parent), '--team', 'A01',
        '--pdk-root', str(tmp_path / 'pdks'), '--pdk', 'gf180mcuD', '--output', str(tmp_path / 'drc')]) == 0


def test_stage_records_drc_failure_and_reuses_it_without_rerun(tmp_path):
    run, invoke = setup(tmp_path)
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['commands']['project_drc'] = [[sys.executable, '-c', 'raise SystemExit(7)']]
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    status = json.loads((run / 'projects/A01/status.json').read_text())
    assert status['audit'] == 'pass'
    assert status['drc'] == 'error'
    assert status['status'] == 'drc error'
    log = run / 'project_drc-chip-A01-0.log'
    previous = log.stat().st_mtime_ns
    assert invoke('build') == 0
    assert log.stat().st_mtime_ns == previous
    assert 'integrate' in (tmp_path / 'order').read_text()


def test_project_status_display_repaints_terminal(monkeypatch):
    import io
    from chipathon2026_integration.staging_checks import Display
    class Terminal(io.StringIO):
        def isatty(self):
            return True
    terminal = Terminal()
    monkeypatch.setattr(sys, 'stdout', terminal)
    display = Display(['A01', 'B02'], mode='tty')
    display.update('A01', 'auditing')
    display.update('B02', 'drc checking')
    display.update('A01', 'audit error')
    assert '\033[2F' in terminal.getvalue()
    assert terminal.getvalue().count('B02 [auditing]') == 0
    assert terminal.getvalue().count('B02 [drc checking]') == 1
    assert 'B02 [drc checking]' in terminal.getvalue()
    display.finish()
    assert 'A01 [audit error]' in terminal.getvalue()


def test_staging_cache_rechecks_only_needed_phase_and_missing_artifacts(tmp_path, monkeypatch):
    from chipathon2026_integration.staging_checks import validate_projects
    from chipathon2026_integration import workflow, lvs
    staging = tmp_path / 'staging'
    project = staging / 'A01'
    project.mkdir(parents=True)
    info = project / 'info.yaml'
    info.write_text('pins v1')
    config_path = project / 'lvs.json'
    config_path.write_text(json.dumps({'TOP_LAYOUT': 'core', 'LAYOUT_FILE': '$UPRJ_ROOT/core.gds'}))
    gds = project / 'core.gds'
    gds.write_bytes(b'unchanged GDS')
    monkeypatch.setattr(lvs, 'resolve_project_data', lambda *args: (info, config_path, gds))
    report = tmp_path / 'staging.report'
    report.write_text(f'Data root: {staging}\nA01: staged\n  info.yaml: info.yaml\n  TOP_LAYOUT: core\n  GDS saved: core.gds\n')
    calls = []
    def command(config, phase, values, run, state):
        calls.append(phase)
        if phase == 'staging_audit':
            (run / 'projects/A01/audit.csv').write_text('Team,errors\nA01,\n')
        else:
            output = run / 'drc'
            output.mkdir(exist_ok=True)
            (output / 'drc.lyrdb').write_text('<report/>')
    monkeypatch.setattr(workflow, 'commands', command)
    config = {'chips': [], '_jobs': 1, 'commands': {
        'staging_audit': [['audit', '-o', 'audit.csv']],
        'project_drc': [['drc', '--output', '{run_root}/drc']]}}
    state = {'steps': {}}
    values = {'run_root': str(tmp_path)}
    validate_projects(config, staging, tmp_path, state, values, report)
    assert calls == ['staging_audit', 'project_drc']
    info.write_text('pins v2')
    validate_projects(config, staging, tmp_path, state, values, report)
    assert calls == ['staging_audit', 'project_drc', 'staging_audit']
    (tmp_path / 'drc/drc.lyrdb').unlink()
    validate_projects(config, staging, tmp_path, state, values, report)
    assert state['project_checks']['A01']['drc'] == 'error'
    assert len(calls) == 3  # Missing marker DB does not rerun unchanged GDS.
    config['_force_checks'] = True
    validate_projects(config, staging, tmp_path, state, values, report)
    assert calls[-1] == 'project_drc'
    assert len(calls) == 5


def test_prepare_partial_download_allows_staging_good_projects(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    staging = tmp_path / 'integration-data/B02'
    staging.mkdir(parents=True)
    (staging / 'info.yaml').write_text('known good staged data')
    script = tmp_path / 'partial.py'
    script.write_text('''import json
from pathlib import Path
data = Path('data').resolve()
(data / 'B02_failed').mkdir(exist_ok=True)
(data / 'B02_failed/info.yaml').write_text('incomplete')
(data / 'download_manifest.json').write_text(json.dumps({
    'status': 'partial', 'data_root': str(data), 'projects': [],
    'failures': [{'team': 'B02', 'error': 'download failed'}]}))
(data / 'download.report').write_text('partial report')
raise SystemExit(1)
''')
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['commands']['download'] = [[sys.executable, str(script)]]
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    state = json.loads((run / 'state.json').read_text())
    assert state['unavailable_projects'] == ['B02']
    assert set(state['changes']) == {'A01/info.yaml'}
    assert state['steps']['download---0']['returncode'] == 1
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    assert (staging / 'info.yaml').read_text() == 'known good staged data'
    assert not (tmp_path / 'integration-data/B02_failed').exists()


def test_prepare_does_not_accept_stale_manifest_after_download_failure(tmp_path):
    run, invoke = setup(tmp_path)
    data = tmp_path / 'data'
    (data / 'download_manifest.json').write_text(json.dumps({
        'status': 'partial', 'data_root': str(data), 'failures': [{'team': 'B02'}]}))
    (data / 'download.report').write_text('stale')
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['commands']['download'] = [[sys.executable, '-c', 'raise SystemExit(1)']]
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 1
    assert 'candidates' not in json.loads((run / 'state.json').read_text())


def test_progress_dumb_terminal_uses_only_changed_status_lines(monkeypatch):
    import io
    from chipathon2026_integration.staging_checks import Display
    class Terminal(io.StringIO):
        def isatty(self):
            return True
    terminal = Terminal()
    monkeypatch.setattr(sys, 'stdout', terminal)
    monkeypatch.setenv('TERM', 'dumb')
    display = Display(['A01', 'B02'], mode='plain')
    display.update('A01', 'auditing')
    display.update('A01', 'auditing')
    display.update('B02', 'auditing')
    display.update('A01', 'passed')
    assert terminal.getvalue().splitlines() == ['A01 [auditing] elapsed time 00:00', 'B02 [auditing] elapsed time 00:00', 'A01 [passed]']
    assert '\033' not in terminal.getvalue()


def test_live_display_reuses_worker_slots_then_prints_sorted_results(monkeypatch):
    import io
    import threading
    from chipathon2026_integration.staging_checks import Display
    from concurrent.futures import ThreadPoolExecutor
    terminal = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', terminal)
    display = Display(['C03', 'B02', 'A01'], mode='tty', jobs=2)
    barrier = threading.Barrier(2)
    def active(team):
        display.update(team, 'auditing')
        barrier.wait(timeout=5)
        display.update(team, 'passed')
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(active, ['C03', 'B02']))
        executor.submit(lambda: (display.update('A01', 'drc checking'), display.update('A01', 'drc error'))).result()
    assert display.slots == 2
    assert len(display.workers) == 2
    before = len(terminal.getvalue())
    display.finish()
    final = terminal.getvalue()[before:]
    assert final.index('A01 [drc error]') < final.index('B02 [passed]') < final.index('C03 [passed]')
    assert final.count('\033[2K') == 5  # Clear both active rows, then every final row.
    assert '\033[3F' not in terminal.getvalue()


def test_progress_uses_jobs_rows_regardless_of_project_count_or_terminal_height(monkeypatch):
    import io
    import os
    from chipathon2026_integration import staging_checks
    terminal = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', terminal)
    monkeypatch.setattr(staging_checks.shutil, 'get_terminal_size', lambda **kwargs: os.terminal_size((40, 2)))
    display = staging_checks.Display([f'A{index:02}' for index in range(30)], mode='tty', jobs=2)
    assert display.terminal
    assert display.slots == 2
    display.update('A00', 'auditing')
    assert terminal.getvalue().count('\r\n') == 2
    assert 'A29' not in terminal.getvalue()


def test_staged_drc_normalizes_missing_layout_prefix_like_integration(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chipathon2026_integration import workflow_check
    from chipathon2026_integration.lvs import resolve_project_data
    from chipathon2026_integration import lvs
    team_root = tmp_path / 'staging/B29'
    (team_root / 'gds').mkdir(parents=True)
    layout = team_root / 'gds/core.gds'
    layout.write_bytes(b'GDS')
    (team_root / 'info.yaml').write_text('project:\n  lvs_config: lvs.json\npins: []\n')
    # Isolate pin-schema validation; exercise the real integration path resolver.
    monkeypatch.setattr(lvs, 'load_info', lambda path: {'project': {'lvs_config': 'lvs.json'}})
    monkeypatch.setattr(workflow_check, 'resolve_project_data', resolve_project_data)
    monkeypatch.chdir(tmp_path)
    seen = []
    def run(argv, **kwargs):
        seen.append(argv)
        assert f'input={layout}' in argv
        report = Path(next(arg.removeprefix('report=') for arg in argv if arg.startswith('report=')))
        report.write_text('<report-database><items/></report-database>')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(workflow_check.subprocess, 'run', run)
    for reference in ['gds/$TOP_SOURCE.gds', './gds/core.gds', '$UPRJ_ROOT/gds/core.gds', '${UPRJ_ROOT}/gds/core.gds']:
        (team_root / 'lvs.json').write_text(json.dumps({
            'LAYOUT_FILE': reference, 'TOP_SOURCE': 'core', 'TOP_LAYOUT': 'core'}))
        assert workflow_check.main(['drc', '--data-root', str(team_root.parent), '--team', 'B29',
            '--pdk-root', str(tmp_path / 'pdks'), '--pdk', 'gf180mcuD', '--output', str(tmp_path / 'checks')]) == 0
    assert len(seen) == 4


def test_drc_cache_depends_only_on_gds_across_metadata_tools_and_runs(tmp_path, monkeypatch):
    from chipathon2026_integration.staging_checks import validate_projects
    from chipathon2026_integration import workflow, lvs
    staging = tmp_path / 'staging'
    project = staging / 'A01'
    project.mkdir(parents=True)
    info = project / 'info.yaml'
    info.write_text('metadata')
    lvs_path = project / 'lvs.json'
    lvs_path.write_text('{}')
    gds = project / 'core.gds'
    gds.write_bytes(b'original layout')
    monkeypatch.setattr(lvs, 'resolve_project_data', lambda *args: (info, lvs_path, gds))
    pdk = tmp_path / 'pdk'
    pdk.mkdir()
    deck = pdk / 'rules.drc'
    deck.write_text('rules v1')
    report = tmp_path / 'staging.report'
    report.write_text(f'Data root: {staging}\nA01: staged\n  info.yaml: info.yaml\n  GDS saved: core.gds\n')
    calls = []
    def command(config, phase, values, run, state):
        calls.append(phase)
    monkeypatch.setattr(workflow, 'commands', command)
    config = {'chips': [], '_jobs': 1, 'commands': {
        'staging_audit': [['audit', '--tech-pdk', str(pdk)]], 'project_drc': [['drc']]}}
    first = tmp_path / 'run1'
    first.mkdir()
    state = {'steps': {}}
    validate_projects(config, staging, first, state, {}, report)
    assert calls.count('project_drc') == 1
    info.write_text('changed metadata')
    lvs_path.write_text('{"TOP_LAYOUT": "renamed"}')
    deck.write_text('changed rules')
    config['commands']['project_drc'][0].append('--changed-tool-option')
    validate_projects(config, staging, first, state, {}, report)
    assert calls.count('project_drc') == 1
    second = tmp_path / 'run2'
    second.mkdir()
    validate_projects(config, staging, second, {'steps': {}}, {}, report)
    assert calls.count('project_drc') == 1
    gds.write_bytes(b'changed layout')
    validate_projects(config, staging, second, {'steps': {}}, {}, report)
    assert calls.count('project_drc') == 2
    config['_force_checks'] = True
    validate_projects(config, staging, second, {'steps': {}}, {}, report)
    assert calls.count('project_drc') == 3


def test_matching_run_drc_cache_is_not_overridden_by_stale_shared_cache(tmp_path, monkeypatch):
    import hashlib
    from chipathon2026_integration.staging_checks import validate_projects
    from chipathon2026_integration import workflow, lvs
    staging = tmp_path / 'staging'
    team = staging / 'A01'
    team.mkdir(parents=True)
    info, lvs_path, gds = [team / name for name in ('info.yaml', 'lvs.json', 'core.gds')]
    for path in (info, lvs_path, gds):
        path.write_text('current')
    monkeypatch.setattr(lvs, 'resolve_project_data', lambda *args: (info, lvs_path, gds))
    digest = hashlib.sha256(gds.read_bytes()).hexdigest()
    cache = {'gds_sha256': digest, 'result': 'fail', 'artifacts': {}, 'source_run': str(tmp_path)}
    state = {'steps': {}, 'project_checks': {'A01': {'drc_cache': cache}}}
    shared = staging.parent / '.chipathon-drc-cache' / hashlib.sha256(str(staging.resolve()).encode()).hexdigest()
    shared.mkdir(parents=True)
    (shared / 'A01.json').write_text(json.dumps({**cache, 'gds_sha256': 'old layout'}))
    report = tmp_path / 'staging.report'
    report.write_text(f'Data root: {staging}\nA01: staged\n  GDS saved: core.gds\n')
    phases = []
    monkeypatch.setattr(workflow, 'commands', lambda config, phase, *args: phases.append(phase))
    config = {'chips': [], '_jobs': 1, 'commands': {'staging_audit': [['audit']], 'project_drc': [['drc']]}}
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert phases == ['staging_audit']
    result = state['project_checks']['A01']
    assert result['drc_reused'] is True
    assert result['drc_decision']['action'] == 'reuse'
    assert result['drc_decision']['cache_source'] == 'run state'
    assert (tmp_path / 'projects/A01/drc-decision.json').exists()


def test_def_freshness_ignores_unrelated_repo_and_base_table_changes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chipathon2026_integration import project_defs_cli as cli
    inputs = [tmp_path / name for name in ('info.yaml', 'lvs.json', 'project.gds')]
    for path in inputs:
        path.write_text('stable')
    monkeypatch.setattr(cli, 'resolve_project_data', lambda *args: inputs)
    system = tmp_path / 'system'
    package = system / 'src/chipathon2026_integration'
    package.mkdir(parents=True)
    unrelated = package / 'workflow_check.py'
    unrelated.write_text('old DRC code')
    generator = package / 'virtual_def.py'
    generator.write_text('DEF generator')
    table = tmp_path / 'blocks.data'
    table.write_text('whole table v1')
    base = tmp_path / 'base.yaml'
    base.write_text('whole base v1')
    chip = SimpleNamespace(base_chip=SimpleNamespace(path=base, variant=lambda code: 'same selected geometry'))
    project = SimpleNamespace(team='A20', variant='BH')
    monkeypatch.setattr(cli, 'SYSTEM_ROOT', system)
    monkeypatch.setenv('CHIPATHON_BLOCK_DATA', str(table))
    args = cli.parser().parse_args(['chip.yaml', '--tech-pdk', str(tmp_path / 'pdk')])
    original = cli.input_fingerprint(args, chip, project)
    unrelated.write_text('new DRC code')
    base.write_text('another chip base with same selected geometry')
    table.write_text('other rows changed')
    current = cli.input_fingerprint(args, chip, project)
    assert current == original
    output = tmp_path / 'A20_BH.def'
    output.write_text('DEF')
    # Legacy broad stamp should not force regeneration just to remove dependencies.
    legacy = {**original, 'files': {**original['files'], str(unrelated): 'old hash',
                                  str(base): 'old base hash', str(table): 'old table hash'}}
    previous = {'inputs': legacy, 'outputs': cli.output_hashes([output])}
    assert cli.rebuild_reasons(previous, current, [output]) == []
    generator.write_text('changed DEF generator')
    changed = cli.input_fingerprint(args, chip, project)
    reasons = cli.rebuild_reasons(previous, changed, [output])
    assert reasons == [f'input changed: {generator}']


def test_completed_drc_with_violations_displays_drc_error(tmp_path):
    run, invoke = setup(tmp_path)
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    script = '''from pathlib import Path
import sys, json
output = Path(sys.argv[sys.argv.index('--output') + 1])
output.mkdir(parents=True, exist_ok=True)
(output / 'drc.lyrdb').write_text('<report-database><items><item/></items></report-database>')
(output / 'drc-status.json').write_text(json.dumps(dict(outcome='violations', violations=1)))
raise SystemExit(1)
'''
    config['commands']['project_drc'] = [[sys.executable, '-c', script, '--output', '{run_root}/drc']]
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    status = json.loads((run / 'projects/A01/status.json').read_text())
    assert status['status'] == 'drc fail'
    assert status['drc'] == 'fail'
    assert status['drc_outcome'] == 'violations'
    assert status['drc_cache']['outcome'] == 'violations'


def test_missing_cached_violation_report_updates_error_without_rerunning(tmp_path, monkeypatch):
    import hashlib
    from chipathon2026_integration.staging_checks import validate_projects
    from chipathon2026_integration import workflow, lvs
    staging = tmp_path / 'staging'
    project = staging / 'A01'
    project.mkdir(parents=True)
    gds = project / 'core.gds'
    gds.write_bytes(b'unchanged layout')
    monkeypatch.setattr(lvs, 'resolve_project_data', lambda *args: (project / 'info.yaml', project / 'lvs.json', gds))
    missing = tmp_path / 'removed/drc.lyrdb'
    cached = {'gds_sha256': hashlib.sha256(gds.read_bytes()).hexdigest(), 'result': 'fail',
              'outcome': 'violations', 'artifacts': {str(missing): 'previous report hash'}}
    state = {'steps': {}, 'project_checks': {'A01': {'drc_cache': cached}}}
    report = tmp_path / 'staging.report'
    report.write_text(f'Data root: {staging}\nA01: staged\n  GDS saved: core.gds\n')
    calls = []
    monkeypatch.setattr(workflow, 'commands', lambda config, phase, *args: calls.append(phase))
    config = {'chips': [], '_jobs': 1, 'commands': {'staging_audit': [['audit']], 'project_drc': [['drc']]}}
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert calls == ['staging_audit']
    saved = json.loads((tmp_path / 'projects/A01/status.json').read_text())
    assert saved['drc'] == 'error'
    assert saved['status'] == 'drc error'
    assert saved['drc_cache']['result'] == 'error'
    assert saved['drc_reused'] is True
    assert saved['gds_file'] == str(gds)
    assert saved['drc_cache']['gds_file'] == str(gds)
    assert 'Missing DRC marker database' in saved['drc_error']


def test_cached_violations_use_fail_and_execution_errors_use_error(tmp_path):
    from chipathon2026_integration.staging_checks import reconcile_drc
    marker = tmp_path / 'drc.lyrdb'
    marker.write_text('<report-database><items><item/></items></report-database>')
    record = {'result': 'fail', 'outcome': 'violations', 'artifacts': {str(marker): 'hash'}}
    assert reconcile_drc(record)['result'] == 'fail'
    record['outcome'] = 'execution_error'
    assert reconcile_drc(record)['result'] == 'error'


def test_def_checks_visit_all_chip_yamls_independent_of_selected_projects(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    staging = tmp_path / 'staging'
    (staging / 'A01').mkdir(parents=True)
    (staging / 'A01/info.yaml').write_text('project: {}')
    chips = [dict(name='first', config='/chips/first.yaml', base_chip='/base.yaml', projects=['A01']),
             dict(name='second', config='/chips/second.yaml', base_chip='/base.yaml', projects=['B26']),
             dict(name='third', config='/chips/third.yaml', base_chip='/base.yaml', projects=['D08'])]
    config = {'chips': chips, 'commands': {'project_defs': [['defs', '{chip_config}']],
                                         'staging_audit': [['audit', '{staging_report}']]}}
    state = {'steps': {}, 'selected': ['A01/info.yaml'], 'staged_hashes': workflow.snapshot(staging)}
    called = []
    monkeypatch.setattr(workflow, 'commands', lambda config, phase, values, *args:
                        called.append((phase, values.get('chip_config'))))
    workflow.audit_staging(config, staging, tmp_path, state, {})
    assert called == [('project_defs', '/chips/first.yaml'), ('project_defs', '/chips/second.yaml'),
                      ('project_defs', '/chips/third.yaml'), ('staging_audit', None)]
    # A stage invocation with no selections still covers all chip files.
    state['selected'] = []
    called.clear()
    workflow.audit_staging(config, staging, tmp_path, state, {})
    assert [value for phase, value in called if phase == 'project_defs'] == [chip['config'] for chip in chips]


def test_standalone_configs_preserve_originals_and_do_not_need_integration(tmp_path, monkeypatch):
    from chipathon2026_integration.standalone_lvs import generate_standalone_configs
    from chipathon2026_integration import lvs
    root = tmp_path / 'data/A01'
    (root / 'checks').mkdir(parents=True)
    (root / 'rtl').mkdir()
    info = root / 'info.yaml'
    info.write_text('project:\n  lvs_config: checks/lvs.json\n')
    original = {'TOP_LAYOUT': 'original_top', 'TOP_SOURCE': 'original_source',
                'LAYOUT_FILE': 'design.gds', 'LVS_VERILOG_FILES': ['$UPRJ_ROOT/rtl/design.v']}
    config_path = root / 'checks/lvs.json'
    config_path.write_text(json.dumps(original))
    (root / 'design.gds').write_bytes(b'GDS')
    (root / 'rtl/design.v').write_text('module original_source; endmodule')
    monkeypatch.setattr(lvs, 'load_info', lambda path: {'project': {'lvs_config': 'checks/lvs.json'}})
    before = config_path.read_bytes()
    output = tmp_path / 'standalone'
    manifest = generate_standalone_configs(root.parent, ['A01'], output)
    assert manifest['projects']['A01']['status'] == 'ready'
    modified = json.loads((output / 'A01/lvs_config.json').read_text())
    assert modified['TOP_LAYOUT'] == 'original_top'
    assert modified['TOP_SOURCE'] == 'original_source'
    assert modified['A01_ROOT'] == str(root)
    assert modified['LAYOUT_FILE'] == '$A01_ROOT/design.gds'
    assert modified['LVS_VERILOG_FILES'] == ['$A01_ROOT/rtl/design.v']
    assert config_path.read_bytes() == before
    assert not (tmp_path / 'integrated').exists()


def test_download_audit_report_filters_to_referenced_projects(tmp_path):
    from chipathon2026_integration.workflow import selected_project_report
    from chipathon2026_integration.gds_project_audit import parse_download_report
    source = tmp_path / 'download.report'
    text = 'Data root: data\nA01: owner/a01\n  info.yaml: info.yaml\n  GDS saved: a.gds\nB02: owner/b02\n  GDS saved: b.gds\n'
    source.write_text(text)
    filtered = selected_project_report(source, tmp_path / 'audit.report', tmp_path / 'data', {'A01'})
    assert [record.team for record in parse_download_report(filtered)] == ['A01']
    assert source.read_text() == text


def test_staging_audit_excludes_projects_outside_chip_yamls(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    from chipathon2026_integration.gds_project_audit import parse_download_report
    staging = tmp_path / 'staging'
    for team in ['A01', 'B02']:
        (staging / team).mkdir(parents=True)
        (staging / team / 'info.yaml').write_text('project: {}')
    config = {'chips': [{'projects': ['A01']}], 'commands': {'staging_audit': [['audit']]}}
    state = {'steps': {}, 'staged_hashes': workflow.snapshot(staging)}
    monkeypatch.setattr(workflow, 'commands', lambda *args: None)
    workflow.audit_staging(config, staging, tmp_path, state, {})
    assert [record.team for record in parse_download_report(tmp_path / 'staging.report')] == ['A01']


def test_standalone_lvs_checker_uses_modified_project_config(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow_check
    config = tmp_path / 'staged-project-configs/A01/lvs_config.json'
    config.parent.mkdir(parents=True)
    root, pdk = tmp_path / 'tools', tmp_path / 'pdks'
    config.write_text(json.dumps({'LVS_ROOT': str(root), 'PDK_ROOT': str(pdk), 'PDK': 'gf180mcuD',
                                 'TOP_LAYOUT': 'original_top', 'TOP_SOURCE': 'original_source'}))
    ensured, checked = [], []
    monkeypatch.setattr(workflow_check, 'ensure_lvs_root', lambda path: ensured.append(path))
    def run(selected, lvs_root, work, logs, signoff, pdk_root, process, **kwargs):
        checked.append(selected)
        assert selected == config
        assert lvs_root == root
        assert pdk_root == pdk
        assert 'force_extraction' not in kwargs
        return 0
    monkeypatch.setattr(workflow_check, 'run_project_lvs', run)
    assert workflow_check.main(['lvs', '--config', str(config), '--team', 'A01',
                                '--output', str(tmp_path / 'checks/A01/lvs')]) == 0
    assert checked == [config]
    assert ensured == [root]


def test_stage_audit_then_concurrent_drc_lvs_and_cache_lvs_inputs(tmp_path, monkeypatch):
    import threading
    from chipathon2026_integration.staging_checks import validate_projects
    from chipathon2026_integration import workflow
    staging = tmp_path / 'staging'
    lines = [f'Data root: {staging}']
    for team in ['A01', 'B02']:
        (staging / team).mkdir(parents=True)
        (staging / team / 'info.yaml').write_text('metadata')
        modified = tmp_path / 'staged-project-configs' / team
        modified.mkdir(parents=True)
        (modified / 'lvs_config.json').write_text('modified config')
        lines.extend([f'{team}: staged', '  GDS saved: core.gds'])
    report = tmp_path / 'staging.report'
    report.write_text('\n'.join(lines) + '\n')
    config = {'chips': [], '_jobs': 2, 'commands': {'staging_audit': [['audit']],
        'project_drc': [['drc']], 'project_lvs': [['lvs', '--config', '{project_lvs_config}']]}}
    calls = []
    check_barriers = {team: threading.Barrier(2) for team in ('A01', 'B02')}
    barrier = threading.Barrier(2)
    def commands(config, phase, values, run, state):
        team = values['team']
        calls.append((team, phase, threading.get_ident()))
        if phase == 'staging_audit':
            barrier.wait(timeout=5)
        if phase in ('project_drc', 'project_lvs'):
            check_barriers[team].wait(timeout=5)
        if phase == 'project_lvs':
            assert Path(values['project_lvs_config']).read_text() == 'modified config'
    monkeypatch.setattr(workflow, 'commands', commands)
    state = {'steps': {}}
    validate_projects(config, staging, tmp_path, state, {}, report)
    for team in ['A01', 'B02']:
        own = [entry for entry in calls if entry[0] == team]
        assert own[0][1] == 'staging_audit'
        assert {entry[1] for entry in own[1:]} == {'project_drc', 'project_lvs'}
        assert own[1][2] != own[2][2]
        assert state['project_checks'][team]['lvs'] == 'pass'
    assert len({entry[2] for entry in calls if entry[1] == 'staging_audit'}) == 2
    count = len(calls)
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert len(calls) == count
    assert state['project_checks']['A01']['lvs_reused'] is True
    (tmp_path / 'staged-project-configs/A01/lvs_config.json').write_text('updated config')
    monkeypatch.setattr(workflow, 'commands', lambda config, phase, values, *args:
                        calls.append((values['team'], phase, threading.get_ident())))
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert [entry[:2] for entry in calls[count:]] == [('A01', 'project_lvs')]


def test_new_run_skip_all_updates_still_validates_existing_staging(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    staged = tmp_path / 'integration-data/A01'
    staged.mkdir(parents=True)
    (staged / 'info.yaml').write_text('locally maintained metadata')
    assert invoke('prepare') == 0
    monkeypatch.setattr('builtins.input', lambda prompt: 's')
    assert invoke('stage') == 0
    state = json.loads((run / 'state.json').read_text())
    assert state['selected'] == []
    assert state['staged_hashes']
    assert state['project_checks']['A01']['audit'] == 'pass'
    assert state['project_checks']['A01']['drc'] == 'pass'
    assert state['project_checks']['A01']['lvs'] == 'pass'
    assert (staged / 'info.yaml').read_text() == 'locally maintained metadata'
    order = (tmp_path / 'order').read_text().splitlines()
    assert order[:3] == ['download', 'audit', 'audit']
    assert set(order[3:]) == {'project_drc', 'project_lvs'}
    assert len(order) == 5


def test_new_run_no_differences_still_validates_existing_staging(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    staged = tmp_path / 'integration-data/A01'
    staged.mkdir(parents=True)
    (staged / 'info.yaml').write_text('new')
    assert invoke('prepare') == 0
    monkeypatch.setattr('builtins.input', lambda prompt: (_ for _ in ()).throw(AssertionError('No prompt expected')))
    assert invoke('stage') == 0
    state = json.loads((run / 'state.json').read_text())
    assert state['project_checks']['A01']['status'] == 'passed'


def test_lvs_fingerprint_tracks_only_config_sources_and_layout(tmp_path):
    from chipathon2026_integration.staging_checks import lvs_input_fingerprint
    from chipathon2026_integration.workflow import snapshot
    staging = tmp_path / 'staging'
    project = staging / 'A01'
    project.mkdir(parents=True)
    info, config, source, include, gds = [project / name for name in
        ('info.yaml', 'custom.json', 'core.spice', 'leaf.model', 'core.gds')]
    info.write_text('project:\n  lvs_config: custom.json\n')
    config.write_text('{"TOP_SOURCE":"core"}')
    source.write_text('.include leaf.model\n.subckt core a b\n.ends core\n')
    include.write_text('model v1')
    gds.write_bytes(b'layout v1')
    run = tmp_path / 'run1'
    modified = run / 'staged-project-configs/A01/lvs_config.json'
    modified.parent.mkdir(parents=True)
    modified.write_text('{"TOP_SOURCE":"core"}')
    generated = {'original_config': str(config), 'hashes': {str(path): 'hash' for path in (info, config, source, gds)}}
    def fingerprint():
        import hashlib
        return lvs_input_fingerprint(staging, 'A01', modified, generated, snapshot(project), run,
                                     hashlib.sha256(gds.read_bytes()).hexdigest())
    original = fingerprint()
    info.write_text('project:\n  lvs_config: custom.json\n# unrelated description\n')
    (project / 'README.md').write_text('documentation')
    (project / 'unused.spice').write_text('not selected')
    (project / 'lvs_config.json').write_text('unused old config')
    assert fingerprint() == original
    for path in (config, source, include, gds):
        before = fingerprint()
        path.write_bytes(path.read_bytes() + b'\nchanged')
        assert fingerprint() != before


def test_lvs_results_reused_across_runs_until_sources_change(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    from chipathon2026_integration.staging_checks import validate_projects
    staging = tmp_path / 'staging'
    project = staging / 'A01'
    project.mkdir(parents=True)
    (project / 'core.spice').write_text('source v1')
    report = tmp_path / 'staging.report'
    report.write_text(f'Data root: {staging}\nA01: staged\n  GDS saved: core.gds\n')
    config = {'chips': [], '_jobs': 1, 'commands': {'staging_audit': [['audit']],
        'project_drc': [['drc']], 'project_lvs': [['lvs']]}}
    calls = []
    monkeypatch.setattr(workflow, 'commands', lambda config, phase, *args: calls.append(phase))
    for name in ('run1', 'run2'):
        run = tmp_path / name
        modified = run / 'staged-project-configs/A01/lvs_config.json'
        modified.parent.mkdir(parents=True)
        modified.write_text('modified config')
        validate_projects(config, staging, run, {'steps': {}}, {}, report)
    assert calls.count('project_lvs') == 1
    (project / 'core.spice').write_text('source v2')
    run = tmp_path / 'run2'
    validate_projects(config, staging, run, {'steps': {}}, {}, report)
    assert calls.count('project_lvs') == 2
    assert calls.count('project_drc') == 1


def test_prepare_audits_complete_download_report_in_data_root(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    monkeypatch.setattr(workflow, 'standalone_project_configs', lambda *args: None)
    run, invoke = setup(tmp_path)
    report = tmp_path / 'data/download.report'
    report.write_text('A01: owner/a01\nB02: owner/b02\n')
    (tmp_path / 'data/B02').mkdir()
    (tmp_path / 'data/B02/info.yaml').write_text('unchanged project outside chip')
    script = tmp_path / 'audit.py'
    script.write_text(
        'import sys\nfrom pathlib import Path\n'
        'text = Path(sys.argv[1]).read_text()\n'
        'assert "A01:" in text and "B02:" in text\n'
        'Path(sys.argv[3]).write_text("Team,errors\\nA01,\\nB02,\\n")\n')
    config = tmp_path / 'workflow.yaml'
    value = yaml.safe_load(config.read_text())
    value['commands']['audit'] = [[sys.executable, str(script),
                                   '{download_audit_report}', '-o', '{run_root}/audit.csv']]
    config.write_text(yaml.safe_dump(value))
    assert invoke('prepare') == 0
    assert (tmp_path / 'data/audit.csv').read_text() == 'Team,errors\nA01,\nB02,\n'
    assert (run / 'audit.csv').read_bytes() == (tmp_path / 'data/audit.csv').read_bytes()
    state = json.loads((run / 'state.json').read_text())
    assert 'audit.csv' not in state['candidates']
    assert 'audit.csv' not in state['changes']
    assert 'B02/info.yaml' not in state['candidates']


def test_stage_diff_output_is_bounded(tmp_path, capsys, monkeypatch):
    from chipathon2026_integration import workflow
    data, staging = tmp_path / 'data', tmp_path / 'staging'
    data.mkdir()
    staging.mkdir()
    (staging / 'large.txt').write_text(''.join(f'old {i}\n' for i in range(10000)))
    (data / 'large.txt').write_text(''.join(f'new {i}\n' for i in range(10000)))
    original = workflow.difflib.unified_diff

    def bounded_diff(old, new, **kwargs):
        assert len(old) == 10000 and len(new) == 10000
        yield from original(old, new, **kwargs)

    monkeypatch.setattr(workflow.difflib, 'unified_diff', bounded_diff)
    workflow._show_file_diff('large.txt', data, staging)
    output = capsys.readouterr().out
    assert 'Diff truncated' in output
    assert len(output.splitlines()) <= 105
    assert '9999' not in output


def test_stage_diff_small_and_binary_files(tmp_path, capsys):
    from chipathon2026_integration.workflow import _show_file_diff
    data, staging = tmp_path / 'data', tmp_path / 'staging'
    data.mkdir()
    staging.mkdir()
    (staging / 'file').write_text('old\n')
    (data / 'file').write_text('new\n')
    _show_file_diff('file', data, staging)
    output = capsys.readouterr().out
    assert '-old' in output and '+new' in output
    assert 'truncated' not in output
    (data / 'file').write_bytes(b'\x00binary')
    _show_file_diff('file', data, staging)
    assert 'Binary files differ (4 -> 7 bytes)' in capsys.readouterr().out


def test_stage_diff_keeps_complete_long_utf8_lines(tmp_path, capsys):
    from chipathon2026_integration.workflow import _show_file_diff
    data, staging = tmp_path / 'data', tmp_path / 'staging'
    data.mkdir()
    staging.mkdir()
    # Long lines remain complete; only the number of output lines is limited.
    (staging / 'file').write_text('aa' + '界' * 100000)
    (data / 'file').write_text('bb' + '界' * 100000)
    _show_file_diff('file', data, staging)
    output = capsys.readouterr().out
    assert 'Diff truncated' not in output
    assert 'Binary files' not in output
    assert '-aa' + '界' * 100000 in output
    assert '+bb' + '界' * 100000 in output


def test_stage_reviews_and_copies_only_referenced_projects(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    run, invoke = setup(tmp_path)
    data, staging = tmp_path / 'data', tmp_path / 'integration-data'
    for root in (data, staging):
        (root / 'B02').mkdir(parents=True)
        (root / 'export_control').mkdir()
    (data / 'B02/info.yaml').write_text('unrelated download')
    (staging / 'B02/info.yaml').write_text('preserve local unrelated file')
    (staging / 'B02/local.txt').write_text('preserve staged-only unrelated file')
    (data / 'export_control/A01_export.pdf').write_text('referenced export')
    (data / 'export_control/B02_export.pdf').write_text('unrelated export')
    (staging / 'export_control/B02_export.pdf').write_text('preserve unrelated export')
    assert invoke('prepare') == 0
    state = json.loads((run / 'state.json').read_text())
    expected = {'A01/info.yaml', 'export_control/A01_export.pdf'}
    assert set(state['changes']) == expected
    assert set(state['candidates']) == expected
    # Simulate selection and candidate records from an older, unfiltered run.
    state['candidates']['B02/info.yaml'] = 'old hash'
    (run / 'state.json').write_text(json.dumps(state))
    (run / 'selection.json').write_text(json.dumps({'files': [*expected, 'B02/info.yaml']}))
    def review(state, *_):
        assert set(state['changes']) == expected
        return {'files': sorted(expected)}
    monkeypatch.setattr(workflow, 'interactive_selection', review)
    monkeypatch.setattr(workflow, 'audit_staging', lambda *args: None)
    assert invoke('stage') == 0
    assert (staging / 'A01/info.yaml').read_text() == 'new'
    assert (staging / 'export_control/A01_export.pdf').read_text() == 'referenced export'
    assert (staging / 'B02/info.yaml').read_text() == 'preserve local unrelated file'
    assert (staging / 'B02/local.txt').read_text() == 'preserve staged-only unrelated file'
    assert (staging / 'export_control/B02_export.pdf').read_text() == 'preserve unrelated export'


def test_final_stage_results_grouped_by_chip(monkeypatch):
    import io
    from chipathon2026_integration.staging_checks import Display
    chips = [{'name': 'second', 'projects': ['C03', 'A01']},
             {'name': 'first', 'projects': ['B02', 'A01']}]
    for mode in ('plain', 'tty'):
        output = io.StringIO()
        monkeypatch.setattr(sys, 'stdout', output)
        display = Display(['C03', 'B02', 'A01'], mode=mode, jobs=1, chips=chips)
        display.update('C03', 'passed')
        display.update('B02', 'drc fail; lvs fail')
        display.update('A01', 'audit error')
        start = len(output.getvalue())
        display.finish()
        final = output.getvalue()[start:]
        clean = final.replace('\r', '').replace('\033[2K', '').replace('\033[1F', '')
        assert clean.strip().splitlines() == [
            'Chip second:', '  A01 [audit error]', '  C03 [passed]',
            'Chip first:', '  A01 [audit error]', '  B02 [drc fail; lvs fail]']
        display.finish()
        assert output.getvalue()[start:] == final


def test_skip_all_updates_continues_staged_validation(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    run, invoke = setup(tmp_path)
    staging = tmp_path / 'integration-data/A01'
    staging.mkdir(parents=True)
    (staging / 'info.yaml').write_text('current staged data')
    assert invoke('prepare') == 0
    prompts = []
    def answer(prompt):
        prompts.append(prompt)
        return 'a'
    monkeypatch.setattr('builtins.input', answer)
    validations = []
    monkeypatch.setattr(workflow, 'audit_staging', lambda *args: validations.append(True))
    assert invoke('stage') == 0
    assert len(prompts) == 1
    assert validations == [True]
    assert (staging / 'info.yaml').read_text() == 'current staged data'
    selection = json.loads((run / 'selection.json').read_text())
    assert selection['skip_all'] is True
    assert selection['files'] == []
    assert selection['decisions']['A01']['mode'] == 'skip_all'
    assert (run / 'selection-1.json').is_file()


def test_skip_all_preserves_prior_approvals_and_skips_previews(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    run = tmp_path / 'run'
    run.mkdir()
    names = ['A01/info.yaml', 'B02/info.yaml', 'C03/info.yaml']
    state = {'changes': {name: {'candidate': 'new', 'staged': 'old'} for name in names},
             'baseline': {}, 'repository_updates': {}}
    answers = iter(['r', 'y', 'a'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    previews = []
    monkeypatch.setattr(workflow, '_show_file_diff', lambda name, *_: previews.append(name))
    selection = workflow.interactive_selection(state, tmp_path / 'data', tmp_path / 'staging', run)
    assert selection['files'] == ['A01/info.yaml']
    assert previews == names[:2]
    assert selection['decisions']['B02'] == {'mode': 'skip_all', 'files': []}
    assert selection['decisions']['C03'] == {'mode': 'skip_all', 'files': []}
    assert json.loads((run / 'selection.json').read_text()) == selection


def test_build_output_is_logged_and_summary_groups_chip_results(tmp_path, capsys):
    run, invoke = setup(tmp_path)
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    second = yaml.safe_load((tmp_path / 'chip.yaml').read_text())
    second['chip']['name'] = 'other'
    (tmp_path / 'other.yaml').write_text(yaml.safe_dump(second))
    config['chips'].append({'config': 'other.yaml'})
    for phase in ('integrate', 'top_drc', 'top_lvs'):
        config['commands'][phase] = [[sys.executable, '-c',
            'import sys; print("PRIVATE-OUTPUT", sys.argv[1]); '
            'print("PRIVATE-ERROR", file=sys.stderr)', '{chip}']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    capsys.readouterr()
    assert invoke('build') == 0
    output = capsys.readouterr().out
    assert 'PRIVATE-OUTPUT' not in output and 'PRIVATE-ERROR' not in output
    assert 'chip [integrating]' in output and 'other [lvs checking]' in output
    summary = output.split('Build summary:')[1]
    assert summary.splitlines()[:5] == [
        '', 'Chip chip: DRC pass; LVS pass', f'  A01 [passed] drc {run}, lvs {run}',
        'Chip other: DRC pass; LVS pass', f'  A01 [passed] drc {run}, lvs {run}']
    for chip in ('chip', 'other'):
        for phase in ('integrate', 'top_drc', 'top_lvs'):
            log = (run / f'{phase}-{chip}--0.log').read_text()
            assert f'PRIVATE-OUTPUT {chip}' in log and 'PRIVATE-ERROR' in log
    # Resumed commands keep their logs and still report cached chip outcomes.
    assert invoke('build') == 0
    assert 'Chip other: DRC pass; LVS pass' in capsys.readouterr().out


def test_build_drc_failure_still_reports_concurrent_lvs(tmp_path, capsys):
    run, invoke = setup(tmp_path)
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    config['commands']['top_drc'] = [[sys.executable, '-c',
        'print("PRIVATE-FAILURE"); raise SystemExit(3)']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    capsys.readouterr()
    assert invoke('build') == 1
    captured = capsys.readouterr()
    output = captured.out
    assert captured.err.splitlines()[-2:] == [
        'ERROR: Build tasks failed:',
        f'  top_drc-chip--0 failed (3); see {run}/top_drc-chip--0.log']
    assert 'PRIVATE-FAILURE' not in output
    assert 'Chip chip: DRC fail; LVS pass\n  A01 [passed]' in output
    assert 'top_lvs' in (tmp_path / 'order').read_text()
    assert 'PRIVATE-FAILURE' in (run / 'top_drc-chip--0.log').read_text()


def test_worker_elapsed_refresh_and_slot_reuse(monkeypatch):
    import io
    from chipathon2026_integration import staging_checks
    for mode in ('plain', 'tty'):
        for first_status in ('auditing', 'integrating'):
            output = io.StringIO()
            monkeypatch.setattr(sys, 'stdout', output)
            now = [10.0]
            monkeypatch.setattr(staging_checks.time, 'monotonic', lambda: now[0])
            display = staging_checks.Display(['A01', 'B02'], mode=mode, jobs=1,
                active_statuses=('auditing', 'integrating', 'drc checking'))
            display.update('A01', first_status)
            assert 'elapsed time 00:00' in output.getvalue()
            now[0] += 60
            display.refresh()
            assert f'A01 [{first_status}] elapsed time 00:01' in output.getvalue()
            display.update('A01', 'drc checking')
            assert 'A01 [drc checking] elapsed time 00:01' in output.getvalue()
            now[0] += 3600
            display.refresh()
            assert 'elapsed time 01:01' in output.getvalue()
            display.update('A01', 'passed')
            display.update('B02', first_status)
            start = len(output.getvalue())
            now[0] += 60
            display.refresh()
            refreshed = output.getvalue()[start:]
            assert 'B02' in refreshed and 'elapsed time 00:01' in refreshed
            assert 'A01' not in refreshed
            display.finish()
            finished = output.getvalue()
            display.refresh()
            assert output.getvalue() == finished


def test_worker_timer_refreshes_every_minute_and_stops(monkeypatch):
    from chipathon2026_integration.staging_checks import Display
    display = Display(['chip'], mode='plain')
    waits = []
    refreshes = []
    class Stop:
        def wait(self, seconds):
            waits.append(seconds)
            return len(waits) > 1
    display.stop_refresh = Stop()
    monkeypatch.setattr(display, 'refresh', lambda: refreshes.append(True))
    display._refresh_loop()
    assert waits == [60, 60]
    assert refreshes == [True]
    # Real shutdown wakes the timer immediately instead of waiting a minute.
    real = Display([], mode='plain')
    real.start()
    real.finish()
    assert not real.refresh_thread.is_alive()


def test_chip_status_rebuilds_only_chips_with_updated_gds(tmp_path, monkeypatch):
    from chipathon2026_integration import lvs, workflow
    run, invoke = setup(tmp_path)
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    second = yaml.safe_load((tmp_path / 'chip.yaml').read_text())
    second['chip']['name'] = 'other'
    second['projects'][0]['team'] = 'B02'
    (tmp_path / 'other.yaml').write_text(yaml.safe_dump(second))
    config['chips'].append({'config': 'other.yaml'})
    config_path.write_text(yaml.safe_dump(config))
    (tmp_path / 'data/B02').mkdir()
    (tmp_path / 'data/B02/info.yaml').write_text('new')
    for team in ('A01', 'B02'):
        (tmp_path / 'data' / team / 'core.gds').write_bytes(b'original')
    monkeypatch.setattr(lvs, 'resolve_project_data', lambda root, team:
        (root / team / 'info.yaml', root / team / 'lvs.json', root / team / 'core.gds'))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': [
        f'{team}/{name}' for team in ('A01', 'B02') for name in ('info.yaml', 'core.gds')]}))
    assert invoke('stage') == 0
    assert invoke('build') == 0
    original_other = (run / 'chips/other/status.json').read_bytes()
    assert json.loads(original_other)['status'] == 'pass'
    assert invoke('build') == 0
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 2
    # Simulate a reviewed staged GDS update with no selected project hints.
    (tmp_path / 'integration-data/A01/core.gds').write_bytes(b'changed')
    state = json.loads((run / 'state.json').read_text())
    state['staged_hashes'] = workflow.snapshot(tmp_path / 'integration-data')
    state['selected'] = []
    (run / 'state.json').write_text(json.dumps(state))
    assert invoke('build') == 0
    state = json.loads((run / 'state.json').read_text())
    assert state['affected_chips'] == ['chip']
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 3
    assert (run / 'chips/other/status.json').read_bytes() == original_other
    assert state['chip_checks']['chip']['inputs']['gds']['A01'] != state['chip_checks']['other']['inputs']['gds']['B02']


def test_failed_chip_does_not_block_checks_on_integrated_chip(tmp_path):
    run, invoke = setup(tmp_path)
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    second = yaml.safe_load((tmp_path / 'chip.yaml').read_text())
    second['chip']['name'] = 'other'
    (tmp_path / 'other.yaml').write_text(yaml.safe_dump(second))
    config['chips'].append({'config': 'other.yaml'})
    config['commands']['integrate'] = [[sys.executable, '-c',
        'import sys; raise SystemExit(1 if sys.argv[1] == "chip" else 0)', '{chip}']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    assert invoke('build') == 1
    failed = json.loads((run / 'chips/chip/status.json').read_text())
    passed = json.loads((run / 'chips/other/status.json').read_text())
    assert failed['integration'] == 'fail'
    assert failed['drc'] == failed['lvs'] == 'not run'
    assert passed['integration'] == passed['drc'] == passed['lvs'] == 'pass'
    assert invoke('build') == 1
    state = json.loads((run / 'state.json').read_text())
    assert state['affected_chips'] == ['chip']


def test_chip_drc_starts_before_other_integration_finishes(tmp_path, monkeypatch):
    import threading
    from chipathon2026_integration import workflow
    run, invoke = setup(tmp_path)
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    second = yaml.safe_load((tmp_path / 'chip.yaml').read_text())
    second['chip']['name'] = 'other'
    (tmp_path / 'other.yaml').write_text(yaml.safe_dump(second))
    config['chips'].append({'config': 'other.yaml'})
    config['jobs'] = 2
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    original = workflow.commands
    other_integrating, first_drc = threading.Event(), threading.Event()
    events = []
    check_barriers = {name: threading.Barrier(2) for name in ('chip', 'other')}
    def command(config, phase, values, run, state):
        if phase not in ('integrate', 'top_drc', 'top_lvs'):
            return original(config, phase, values, run, state)
        chip = values['chip']
        if phase == 'integrate':
            if chip == 'other':
                other_integrating.set()
                assert first_drc.wait(5), 'Other integration blocked the first chip DRC'
            else:
                assert other_integrating.wait(5)
        if phase in ('top_drc', 'top_lvs'):
            check_barriers[chip].wait(timeout=5)
        with workflow.STATE_LOCK:
            events.append((chip, phase))
            state['steps'][f'{phase}-{chip}--0'] = {'status': 'pass', 'returncode': 0}
            if phase == 'top_drc' and chip == 'chip':
                first_drc.set()
    monkeypatch.setattr(workflow, 'commands', command)
    assert invoke('build') == 0
    assert events.index(('chip', 'top_drc')) < events.index(('other', 'integrate'))
    for chip in ('chip', 'other'):
        own = [phase for name, phase in events if name == chip]
        assert own[0] == 'integrate'
        assert set(own[1:]) == {'top_drc', 'top_lvs'}
        assert json.loads((run / 'chips' / chip / 'status.json').read_text())['status'] == 'pass'


def test_chip_shared_cache_across_runs_and_timestamp_only_updates(tmp_path, monkeypatch):
    import hashlib
    from test_layout_hash import gds
    from chipathon2026_integration import lvs, workflow
    run, invoke = setup(tmp_path)
    monkeypatch.setattr(lvs, 'resolve_project_data', lambda root, team:
        (root / team / 'info.yaml', root / team / 'lvs.json', root / team / 'core.gds'))
    layout = tmp_path / 'data/A01/core.gds'
    layout.write_bytes(gds())
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    config['commands']['integrate'] = [[sys.executable, '-c',
        'import sys; from pathlib import Path; import shutil; '
        'root=Path(sys.argv[2]); root.mkdir(parents=True,exist_ok=True); '
        'shutil.copy2("integration-data/A01/core.gds", root/"chip.gds"); '
        'Path("order").open("a").write("integrate\\n")',
        '--output-root', '{run_root}/integrated']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml', 'A01/core.gds']}))
    assert invoke('stage') == 0
    assert invoke('build') == 0
    scope = hashlib.sha256(str((tmp_path / 'integration-data').resolve()).encode()).hexdigest()
    assert len(list((tmp_path / '.chipathon-chip-cache' / scope / 'chip').glob('*.json'))) == 1
    original = json.loads((run / 'chips/chip/status.json').read_text())
    # Timestamp-only output changes keep the cached artifacts valid too.
    (run / 'integrated/chip.gds').write_bytes(gds(timestamp=2))
    assert workflow.chip_artifacts_intact(original)
    layout.write_bytes(gds(timestamp=3))
    new_run = tmp_path / 'new-run'
    def again(action, force=False):
        return main([action, '--config', str(config_path), '--run', str(new_run)]
                    + (['--force-checks'] if force else []))
    assert again('prepare') == 0
    (new_run / 'selection.json').write_text(json.dumps({'files': ['A01/core.gds']}))
    assert again('stage') == 0
    assert again('build') == 0
    reused = json.loads((new_run / 'chips/chip/status.json').read_text())
    assert reused['source_run'] == str(run)
    assert reused['fingerprint'] == original['fingerprint']
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 1
    # Missing retained artifacts require a fresh pipeline in the current run.
    (run / 'integrated/chip.gds').unlink()
    assert again('build') == 0
    assert (new_run / 'integrated/chip.gds').is_file()
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 2
    assert json.loads((new_run / 'chips/chip/status.json').read_text())['source_run'] == str(new_run)
    assert again('build', force=True) == 0
    assert (tmp_path / 'order').read_text().splitlines().count('top_drc') == 3

    # Real geometry changes invalidate the input-keyed chip cache.
    staged_gds = tmp_path / 'integration-data/A01/core.gds'
    staged_gds.write_bytes(gds(coordinate=25))
    state = json.loads((new_run / 'state.json').read_text())
    state['staged_hashes'] = workflow.snapshot(tmp_path / 'integration-data')
    (new_run / 'state.json').write_text(json.dumps(state))
    assert again('build') == 0
    changed = json.loads((new_run / 'chips/chip/status.json').read_text())
    assert changed['fingerprint'] != original['fingerprint']
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 3

    # Force a check in another new run: integration must produce that run's inputs.
    layout.write_bytes(gds(coordinate=25))
    forced_run = tmp_path / 'forced-run'
    def forced(action):
        return main([action, '--config', str(config_path), '--run', str(forced_run), '--force-checks'])
    assert forced('prepare') == 0
    assert forced('stage') == 0
    assert forced('build') == 0
    assert (forced_run / 'integrated/chip.gds').is_file()
    assert json.loads((forced_run / 'chips/chip/status.json').read_text())['source_run'] == str(forced_run)
    assert (tmp_path / 'order').read_text().splitlines().count('integrate') == 4


def test_project_checks_reuse_timestamp_only_gds_rewrites(tmp_path, monkeypatch):
    from test_layout_hash import gds
    from chipathon2026_integration import workflow, lvs
    from chipathon2026_integration.staging_checks import validate_projects
    staging = tmp_path / 'staging'
    root = staging / 'A01'
    root.mkdir(parents=True)
    (root / 'info.yaml').write_text('project: {lvs_config: lvs.json}\npins: []\n')
    config_file = root / 'lvs.json'
    config_file.write_text(json.dumps({'TOP_LAYOUT': 'cell', 'LAYOUT_FILE': 'core.gds'}))
    layout = root / 'core.gds'
    layout.write_bytes(gds())
    modified = tmp_path / 'staged-project-configs/A01'
    modified.mkdir(parents=True)
    (modified / 'lvs_config.json').write_bytes(config_file.read_bytes())
    monkeypatch.setattr(lvs, 'resolve_project_data', lambda *args:
        (root / 'info.yaml', config_file, layout))
    report = tmp_path / 'staging.report'
    report.write_text(f'Data root: {staging}\nA01: staged\n  GDS saved: core.gds\n')
    phases = []
    monkeypatch.setattr(workflow, 'commands', lambda config, phase, *args: phases.append(phase))
    config = {'chips': [], '_jobs': 1, 'commands': {'staging_audit': [['audit']],
              'project_drc': [['drc']], 'project_lvs': [['lvs', '--config', '{project_lvs_config}']]}}
    state = {'steps': {}}
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert phases[0] == 'staging_audit'
    assert set(phases[1:]) == {'project_drc', 'project_lvs'}
    phases.clear()
    layout.write_bytes(gds(timestamp=2))
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert phases == ['staging_audit']
    assert state['project_checks']['A01']['drc_reused']
    assert state['project_checks']['A01']['lvs_reused']
    phases.clear()
    layout.write_bytes(gds(coordinate=100))
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert phases[0] == 'staging_audit'
    assert set(phases[1:]) == {'project_drc', 'project_lvs'}


def test_chip_lvs_runs_concurrently_regardless_of_drc_categories(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    original_audit = workflow.audit_staging
    # Equal totals with different rule counts must not qualify.
    for scenario in ('match', 'different_rules', 'missing_project', 'execution_error'):
        monkeypatch.setattr(workflow, 'audit_staging', original_audit)
        case = tmp_path / scenario
        case.mkdir()
        run, invoke = setup(case)
        config_path = case / 'workflow.yaml'
        config = yaml.safe_load(config_path.read_text())
        script = '''import sys, json
from pathlib import Path
output = Path(sys.argv[1]); output.mkdir(parents=True, exist_ok=True)
(output/'drc.lyrdb').write_text('<report-database><items><item><category>spacing</category></item><item><category>width</category></item></items></report-database>')
(output/'drc-status.json').write_text(json.dumps({{'outcome':sys.argv[2]}}))
raise SystemExit(1 if sys.argv[2] == 'violations' else 2)
'''
        config['commands']['top_drc'] = [[sys.executable, '-c', script,
            '{run_root}/top-drc', 'execution_error' if scenario == 'execution_error' else 'violations',
            '--output', '{run_root}/top-drc']]
        config_path.write_text(yaml.safe_dump(config))
        assert invoke('prepare') == 0
        (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
        assert invoke('stage') == 0
        project_report = run / 'project.lyrdb'
        categories = ['spacing', 'width'] if scenario != 'different_rules' else ['spacing', 'spacing']
        project_report.write_text('<report-database><items>' + ''.join(
            f'<item><category>{category}</category></item>' for category in categories) + '</items></report-database>')
        state = json.loads((run / 'state.json').read_text())
        state['project_checks']['A01'].update(drc='fail', drc_outcome='violations',
            artifacts={'drc': {str(project_report): 'recorded hash'}})
        (run / 'state.json').write_text(json.dumps(state))
        if scenario == 'missing_project':
            project_report.unlink()
        monkeypatch.setattr(workflow, 'audit_staging', lambda *args: None)
        assert invoke('build') == 1  # DRC failures remain failures, even when LVS runs.
        assert 'top_lvs' in (case / 'order').read_text().splitlines()
        decision = json.loads((run / 'chips/chip/drc-comparison.json').read_text())
        assert decision['matched'] == (scenario == 'match')
        status = json.loads((run / 'chips/chip/status.json').read_text())
        assert status['drc'] == 'fail'
        assert status['lvs'] == 'pass'


def test_chip_drc_comparison_sums_multiple_project_reports(tmp_path):
    from chipathon2026_integration.workflow import inherited_chip_drc
    (tmp_path / 'chips/chip').mkdir(parents=True)
    output = tmp_path / 'top'
    output.mkdir()
    (output / 'drc-status.json').write_text(json.dumps({'outcome': 'violations'}))
    def report(path, categories):
        path.write_text('<report-database><items>' + ''.join(
            '<item>' + (f'<category>{category}</category>' if category else '') + '</item>'
            for category in categories) + '</items></report-database>')
    report(output / 'drc.lyrdb', ['spacing', 'width', None])
    report(tmp_path / 'A01.lyrdb', ['spacing'])
    report(tmp_path / 'B02.lyrdb', ['width', None])
    chip = {'name': 'chip', 'projects': ['A01', 'B02']}
    config = {'_cwd': str(tmp_path), 'commands': {'top_drc': [['check', '--output', str(output)]]}}
    state = {'steps': {'top_drc-chip--0': {'returncode': 1}}, 'chip_checks': {'chip': {}},
             'project_checks': {team: {'drc_outcome': 'violations',
                'artifacts': {'drc': {str(tmp_path / f'{team}.lyrdb'): 'hash'}}} for team in chip['projects']}}
    assert inherited_chip_drc(chip, config, {}, tmp_path, state)
    decision = state['chip_checks']['chip']['drc_comparison']
    assert decision['chip_counts'] == decision['project_counts'] == {'spacing': 1, 'width': 1, 'Uncategorized': 1}
    report(tmp_path / 'B02.lyrdb', ['width', 'spacing'])
    assert not inherited_chip_drc(chip, config, {}, tmp_path, state)


def test_force_prepare_archives_records_reruns_commands_and_requires_stage(tmp_path):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    previous = (run / 'state.json').read_bytes()
    selection = (run / 'selection.json').read_bytes()
    audit_log = (run / 'audit---0.log').read_bytes()
    staged = (tmp_path / 'integration-data/A01/info.yaml').read_bytes()
    # Force also accepts changed workflow configuration, but preserves backups.
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    config['jobs'] = 2
    config_path.write_text(yaml.safe_dump(config))
    def force():
        return main(['prepare', '--config', str(config_path), '--run', str(run), '--force'])
    assert force() == 0
    archive = run / 'prepare-before-1'
    assert (archive / 'state.json').read_bytes() == previous
    assert (archive / 'selection.json').read_bytes() == selection
    assert (archive / 'audit---0.log').read_bytes() == audit_log
    assert (tmp_path / 'integration-data/A01/info.yaml').read_bytes() == staged
    assert (run / 'staging-before').is_dir()
    state = json.loads((run / 'state.json').read_text())
    assert len(state['stage_attempts']) == 1
    assert 'staged_hashes' not in state
    assert json.loads((run / 'selection.json').read_text()) == {'files': []}
    assert invoke('build') == 1
    assert force() == 0
    assert (run / 'prepare-before-2/state.json').is_file()
    assert (tmp_path / 'order').read_text().splitlines().count('download') == 3
    assert invoke('stage') == 0  # No differences: validate existing staged files.
    assert invoke('build') == 0


def test_prepare_audit_snapshots_survive_another_run(tmp_path):
    run, invoke = setup(tmp_path)
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    config['commands']['audit'] = [[sys.executable, '-c',
        'import sys; from pathlib import Path; Path(sys.argv[1]).write_text(sys.argv[2])',
        '{download_audit_csv}', '{run_root}']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    other = tmp_path / 'other-run'
    assert main(['prepare', '--config', str(config_path), '--run', str(other)]) == 0
    assert (tmp_path / 'data/audit.csv').read_text() == str(other)
    assert (run / 'audit.csv').read_text() == str(run)
    assert (other / 'audit.csv').read_text() == str(other)
    assert main(['build', '--config', str(config_path), '--run', str(other), '--force']) == 1


def test_shared_data_lock_blocks_prepare_and_stage_but_not_other_data(tmp_path, capsys):
    from chipathon2026_integration.workflow import data_root_lock
    run, invoke = setup(tmp_path)
    config = tmp_path / 'workflow.yaml'
    owner = tmp_path / 'owner-run'
    with data_root_lock(tmp_path / 'data', owner, 'prepare'):
        assert invoke('prepare') == 1
        error = capsys.readouterr().err
        assert 'Download data directory is in use' in error and str(owner) in error
        assert not (run / '.lock').exists()
        assert not (run / 'state.json').exists()
        assert not (tmp_path / 'order').exists()
        other_config = yaml.safe_load(config.read_text())
        other_config['data_root'] = 'other-data'
        other_path = tmp_path / 'other-workflow.yaml'
        other_path.write_text(yaml.safe_dump(other_config))
        assert main(['prepare', '--config', str(other_path), '--run', str(tmp_path / 'other-run')]) == 0
    assert invoke('prepare') == 0
    before = (run / 'state.json').read_bytes()
    with data_root_lock(tmp_path / 'data', owner, 'prepare'):
        assert invoke('stage') == 1
        assert main(['prepare', '--config', str(config), '--run', str(run), '--force']) == 1
        assert (run / 'state.json').read_bytes() == before
        assert not (run / 'prepare-before-1').exists()
        assert not (run / '.lock').exists()
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    with data_root_lock(tmp_path / 'data', owner, 'prepare'):
        assert invoke('build') == 0


def test_stage_releases_data_lock_before_validation(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    checked = []
    def validate(*args):
        with workflow.data_root_lock(tmp_path / 'data', tmp_path / 'other-run', 'prepare'):
            checked.append(True)
    monkeypatch.setattr(workflow, 'audit_staging', validate)
    assert invoke('stage') == 0
    assert checked == [True]
    assert (tmp_path / 'integration-data/A01/info.yaml').read_text() == 'new'


def test_data_lock_cross_process_alias_and_crash_release(tmp_path):
    import os
    import subprocess
    from chipathon2026_integration import workflow
    data = tmp_path / 'data'
    data.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(data, target_is_directory=True)
    script = '''import sys
from pathlib import Path
from chipathon2026_integration.workflow import data_root_lock
with data_root_lock(Path(sys.argv[1]), Path(sys.argv[2]), 'prepare'):
    print('ready', flush=True)
    sys.stdin.read()
'''
    process = subprocess.Popen([sys.executable, '-c', script, str(data), str(tmp_path / 'owner')],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, 'PYTHONPATH': str(Path(workflow.__file__).resolve().parents[1])})
    try:
        assert process.stdout.readline().strip() == 'ready'
        import pytest
        with pytest.raises(ValueError, match='Download data directory is in use'):
            with workflow.data_root_lock(alias, tmp_path / 'contender', 'stage'):
                pass
    finally:
        process.kill()
        process.communicate(timeout=5)
    # The persistent file is harmless; the kernel releases the lock on a crash.
    with workflow.data_root_lock(alias, tmp_path / 'contender', 'stage'):
        pass


def test_scoped_guards_allow_unrelated_changes_and_normalize_legacy_state(tmp_path):
    run, invoke = setup(tmp_path)
    staging = tmp_path / 'integration-data'
    (staging / 'B02').mkdir(parents=True)
    (staging / 'B02/info.yaml').write_text('other run before')
    (staging / 'export_control').mkdir()
    (staging / 'export_control/B02_export.pdf').write_text('other export before')
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    config['commands']['integrate'] = [[sys.executable, '-c',
        'from pathlib import Path; '
        'Path("integration-data/B02/info.yaml").write_text("other run during build"); '
        'Path("integration-data/export_control/B02_export.pdf").write_text("other export during build")']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    state = json.loads((run / 'state.json').read_text())
    assert not any(name.startswith('B02/') for name in state['baseline'])
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    state = json.loads((run / 'state.json').read_text())
    # Older run directories contained whole-staging snapshots. Unrelated stale
    # hashes must disappear, rather than requiring prepare/stage to be repeated.
    state['staged_hashes']['B02/info.yaml'] = 'stale unrelated hash'
    state['staged_hashes']['export_control/B02_export.pdf'] = 'stale export hash'
    (run / 'state.json').write_text(json.dumps(state))
    assert invoke('build') == 0
    current = json.loads((run / 'state.json').read_text())
    assert set(current['staged_hashes']) == {'A01/info.yaml'}
    assert (staging / 'B02/info.yaml').read_text() == 'other run during build'


def test_stage_review_guard_ignores_unrelated_project_changes(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    run, invoke = setup(tmp_path)
    staging = tmp_path / 'integration-data'
    (staging / 'B02').mkdir(parents=True)
    unrelated = staging / 'B02/info.yaml'
    unrelated.write_text('before review')
    assert invoke('prepare') == 0
    def show(*args):
        unrelated.write_text('changed by another run during review')
    monkeypatch.setattr(workflow, '_show_file_diff', show)
    answers = iter(['r', 'y'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    assert invoke('stage') == 0
    assert unrelated.read_text() == 'changed by another run during review'
    assert (staging / 'A01/info.yaml').read_text() == 'new'


def test_scoped_guards_still_reject_referenced_exports_changed_by_build(tmp_path):
    run, invoke = setup(tmp_path)
    (tmp_path / 'data/export_control').mkdir()
    (tmp_path / 'data/export_control/A01_export.pdf').write_text('original export')
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    config['commands']['integrate'] = [[sys.executable, '-c',
        'from pathlib import Path; Path("integration-data/export_control/A01_export.pdf").write_text("changed")']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml', 'export_control/A01_export.pdf']}))
    assert invoke('stage') == 0
    assert invoke('build') == 1


def test_scoped_snapshot_does_not_read_unreferenced_trees(tmp_path):
    from chipathon2026_integration.workflow import staging_snapshot
    (tmp_path / 'A01').mkdir()
    (tmp_path / 'A01/info.yaml').write_text('referenced')
    (tmp_path / 'B02').symlink_to(tmp_path / 'missing', target_is_directory=True)
    config = {'chips': [{'projects': ['A01']}]}
    assert set(staging_snapshot(tmp_path, config)) == {'A01/info.yaml'}


def test_stage_diff_finds_changes_after_old_input_limits(tmp_path, capsys):
    from chipathon2026_integration.workflow import _show_file_diff
    data, staging = tmp_path / 'data', tmp_path / 'staging'
    data.mkdir()
    staging.mkdir()
    prefix = ''.join(f'{index}: ' + 'x' * 512 + '\n' for index in range(200))
    (staging / 'file').write_text(prefix + 'old late value\n')
    (data / 'file').write_text(prefix + 'new late value\n')
    _show_file_diff('file', data, staging)
    output = capsys.readouterr().out
    assert '-old late value' in output
    assert '+new late value' in output
    assert 'Diff truncated' not in output


def test_concurrent_check_display_tracks_both_completion_orders(monkeypatch):
    import io
    import threading
    from chipathon2026_integration.staging_checks import Display, concurrent_checks
    for mode in ('plain', 'tty'):
        for slow in ('drc', 'lvs'):
            output = io.StringIO()
            monkeypatch.setattr(sys, 'stdout', output)
            display = Display(['project_or_chip'], mode=mode, jobs=1)
            started = threading.Barrier(2)
            release_slow = threading.Event()
            statuses = []
            def check(name):
                started.wait(timeout=5)  # Proves both checks execute concurrently.
                if name == slow:
                    assert release_slow.wait(5)
                return name
            def update(status):
                statuses.append(status)
                display.update('project_or_chip', status)
                if status == slow + ' checking':
                    release_slow.set()
            results = concurrent_checks({'drc': lambda: check('drc'), 'lvs': lambda: check('lvs')}, update)
            assert results == {'drc': 'drc', 'lvs': 'lvs'}
            assert statuses == ['drc & lvs checking', slow + ' checking']
            assert len(display.workers) == 1
            assert '[drc & lvs checking] elapsed time 00:00' in output.getvalue()
            assert f'[{slow} checking] elapsed time 00:00' in output.getvalue()
            display.update('project_or_chip', 'passed')
            display.finish()


def test_stage_audit_selects_only_configured_def_variants(tmp_path, monkeypatch):
    from chipathon2026_integration import workflow
    from chipathon2026_integration.staging_checks import validate_projects
    staging=tmp_path/'staging'
    (staging/'A09').mkdir(parents=True)
    (staging/'A09/info.yaml').write_text('metadata')
    root=tmp_path/'padframes/A09/project_defs'
    for variant in ('A','STALE'):
        (root/variant).mkdir(parents=True)
        (root/variant/f'A09_{variant}.def').write_text('placeholder')
    report=tmp_path/'staging.report'
    report.write_text(f'Data root: {staging}\nA09: staged\n  GDS saved: core.gds\n')
    seen=[]
    monkeypatch.setattr(workflow,'commands',lambda config,phase,*args: seen.extend(
        config['commands'][phase] if phase == 'staging_audit' else []))
    config={'chips':[{'name':'chip','projects':['A09'],'project_variants':[{'team':'A09','variant':'A'}]}],
            '_jobs':1,'commands':{'staging_audit':[['chipathon-audit','{staging_report}']], 'project_drc':[['drc']]}}
    validate_projects(config,staging,tmp_path,{'steps':{}},{},report)
    assert len(seen) == 1
    assert '--project-def-root' not in seen[0]
    assert seen[0][seen[0].index('--project-def')+1] == str(root/'A/A09_A.def')
    assert not any('STALE' in argument for argument in seen[0])


def test_merge_audit_csvs_preserves_large_diagnostic_fields(tmp_path):
    import csv
    from chipathon2026_integration.staging_checks import merge_audit_csvs
    errors = ('cell="child", local bbox (0, 0)-(10, 10);\n' * 5000)
    first, second = tmp_path / 'first.csv', tmp_path / 'second.csv'
    for path, team, text in [(first, 'A01', errors), (second, 'B02', 'another error')]:
        with path.open('w', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=['project', 'errors'])
            writer.writeheader()
            writer.writerow({'project': team, 'errors': text})
    previous = csv.field_size_limit()
    try:
        csv.field_size_limit(131072)
        destination = tmp_path / 'staging-audit.csv'
        merge_audit_csvs([first, tmp_path / 'missing.csv', second], destination)
        with destination.open(newline='') as handle:
            rows = list(csv.DictReader(handle))
        assert rows == [{'project': 'A01', 'errors': errors},
                        {'project': 'B02', 'errors': 'another error'}]
    finally:
        csv.field_size_limit(previous)


def test_prepare_audit_failures_save_candidates_and_reports(tmp_path, capsys):
    run, invoke = setup(tmp_path)
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    config['commands']['audit'] = [[sys.executable, '-c',
        "from pathlib import Path; Path('data/audit.csv').write_text('Team,errors\\nA01,audit failed\\n'); raise SystemExit(1)"],
        [sys.executable, '-c', "print('second audit ran'); raise SystemExit(2)"]]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    state = json.loads((run / 'state.json').read_text())
    assert 'A01/info.yaml' in state['candidates']
    assert (run / 'selection.json').is_file()
    assert (run / 'audit.csv').read_bytes() == (tmp_path / 'data/audit.csv').read_bytes()
    assert state['steps']['audit---0']['returncode'] == 1
    assert state['steps']['audit---1']['returncode'] == 2
    output = capsys.readouterr().out
    assert 'prepare will continue' in output
    assert 'second audit ran' in output
    assert 'Preparation complete.' in output
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    # Staging reuses the audit commands, but must still reject their failure.
    assert invoke('stage') == 1
    assert (tmp_path / 'integration-data/A01/info.yaml').is_file()
    assert invoke('build') == 1


def test_repeated_prepare_downloads_again_and_refreshes_candidates(tmp_path, monkeypatch):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    previous = (run / 'state.json').read_bytes()
    (tmp_path / 'data/A01/info.yaml').write_text('updated repository contents')
    assert invoke('prepare') == 0
    state = json.loads((run / 'state.json').read_text())
    assert (run / 'prepare-before-1/state.json').read_bytes() == previous
    assert state['changes']['A01/info.yaml']['candidate'] != state['changes']['A01/info.yaml']['staged']
    assert (tmp_path / 'integration-data/A01/info.yaml').read_text() == 'new'
    assert json.loads((run / 'selection.json').read_text()) == {'files': []}
    assert 'staged_hashes' not in state
    assert (tmp_path / 'order').read_text().splitlines().count('download') == 2
    assert state['steps']['audit---0']['returncode'] == 0
    assert invoke('build') == 1
    answers = iter(['r', 'y'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    assert invoke('stage') == 0
    assert (tmp_path / 'integration-data/A01/info.yaml').read_text() == 'updated repository contents'


def test_prepare_audit_progress_is_separate_from_combined_log(tmp_path, capsys):
    run, invoke = setup(tmp_path)
    audit = tmp_path / 'chipathon-audit'
    audit.write_text(f'#!{sys.executable}\n' + '''import argparse, json, os
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument('report')
p.add_argument('-o')
p.add_argument('--jobs', type=int)
p.add_argument('--progress-fd', type=int)
a = p.parse_args()
assert a.jobs == 2
for index, team in enumerate(('A01', 'B02')):
    os.write(a.progress_fd, (json.dumps(dict(team=team, status='auditing', worker=index)) + '\\n').encode())
for index, team in enumerate(('A01', 'B02')):
    os.write(a.progress_fd, (json.dumps(dict(team=team, status='passed', worker=index)) + '\\n').encode())
    print(team + ' audit details')
Path(a.o).write_text('Team,errors\\nA01,\\nB02,\\n')
''')
    audit.chmod(0o755)
    report = tmp_path / 'data/download.report'
    report.write_text(''.join(f'{team}: example/repo\n  TOP_LAYOUT: TOP\n  GDS saved: top.gds\n'
                              for team in ('A01', 'B02')))
    path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(path.read_text())
    config['jobs'] = 2
    config['progress'] = 'plain'
    config['commands']['audit'] = [[str(audit), '{download_audit_report}', '-o', '{download_audit_csv}']]
    path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    assert (run / 'audit---0.log').read_text() == 'A01 audit details\nB02 audit details\n'
    assert (run / 'audit.csv').read_bytes() == (tmp_path / 'data/audit.csv').read_bytes()
    output = capsys.readouterr().out
    assert 'A01 [auditing] elapsed time' in output
    assert 'B02 [auditing] elapsed time' in output
    assert 'A01 audit details' in output


def test_accept_project_removal_without_prepare_or_download(tmp_path):
    run, invoke = setup(tmp_path)
    chip_path = tmp_path / 'chip.yaml'
    chip = yaml.safe_load(chip_path.read_text())
    chip['projects'].append(dict(team='B02', variant='A', quadrant='SE'))
    chip_path.write_text(yaml.safe_dump(chip))
    (tmp_path / 'data/B02').mkdir()
    (tmp_path / 'data/B02/info.yaml').write_text('B02 staged version')
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml', 'B02/info.yaml']}))
    assert invoke('stage') == 0
    previous = (run / 'state.json').read_bytes()
    chip['projects'].pop()
    chip_path.write_text(yaml.safe_dump(chip))
    assert invoke('stage') == 1
    config = tmp_path / 'workflow.yaml'
    assert main(['build', '--config', str(config), '--run', str(run), '--accept-config-change']) == 1
    assert main(['stage', '--config', str(config), '--run', str(run), '--accept-config-change']) == 0
    assert (run / 'config-before-1/state.json').read_bytes() == previous
    state = json.loads((run / 'state.json').read_text())
    assert len(state['config_changes']) == 1
    assert all(not name.startswith('B02/') for name in state['candidates'])
    assert all(not name.startswith('B02/') for name in state['staged_hashes'])
    assert (tmp_path / 'integration-data/B02/info.yaml').read_text() == 'B02 staged version'
    assert (tmp_path / 'order').read_text().splitlines().count('download') == 1
    assert invoke('build') == 0


@pytest.mark.parametrize('remove', ['netlist', 'directory', 'empty'])
def test_project_lvs_cache_checks_netlist_only_in_existing_output_directory(tmp_path, monkeypatch, remove):
    import shutil
    from chipathon2026_integration import workflow
    from chipathon2026_integration.staging_checks import validate_projects
    staging = tmp_path / 'staging'
    report = tmp_path / 'staging.report'
    for team in ('A01', 'B09'):
        (staging / team).mkdir(parents=True)
        (staging / team / 'core.spice').write_text('source')
        modified = tmp_path / 'staged-project-configs' / team / 'lvs_config.json'
        modified.parent.mkdir(parents=True)
        modified.write_text('{"TOP_LAYOUT":"core"}')
    report.write_text(f'Data root: {staging}\n' + ''.join(
        f'{team}: staged\n  GDS saved: core.gds\n' for team in ('A01', 'B09')))
    output = str(tmp_path / 'checks/projects/{team}/lvs')
    config = {'chips': [], '_jobs': 1, 'commands': {'staging_audit': [['audit']],
        'project_drc': [['drc']], 'project_lvs': [['lvs', '--output', output]]}}
    calls = []
    def commands(config, phase, values, run, state):
        calls.append((values['team'], phase))
        if phase == 'project_lvs':
            netlist = Path(output.format_map(values)) / 'work/ext/core.layout.spice'
            netlist.parent.mkdir(parents=True, exist_ok=True)
            netlist.write_text('extracted layout')
    monkeypatch.setattr(workflow, 'commands', commands)
    state = {'steps': {}}
    validate_projects(config, staging, tmp_path, state, {}, report)
    count = len(calls)
    validate_projects(config, staging, tmp_path, state, {}, report)
    assert len(calls) == count
    path = tmp_path / 'checks/projects/B09/lvs/work/ext/core.layout.spice'
    if remove == 'directory':
        shutil.rmtree(path.parents[2])
    elif remove == 'empty':
        path.write_text('')
    else:
        path.unlink()
    validate_projects(config, staging, tmp_path, state, {}, report)
    if remove == 'directory':
        assert calls[count:] == []
        assert not path.exists()
        assert state['project_checks']['B09']['lvs_reused']
        # An absent output directory must not hide an actual input change.
        (staging / 'B09/core.spice').write_text('changed source')
        validate_projects(config, staging, tmp_path, state, {}, report)
        assert [call for call in calls[count:] if call[1] == 'project_lvs'] == [('B09', 'project_lvs')]
    else:
        assert calls[count:] == [('B09', 'project_lvs')]
    assert path.read_text() == 'extracted layout'
    assert not state['project_checks']['B09'].get('lvs_reused')
    assert state['project_checks']['A01']['lvs_reused']


def test_changed_layout_invalidates_project_hierarchy_and_extraction(tmp_path, monkeypatch):
    import hashlib
    from chipathon2026_integration import workflow, staging_checks, lvs
    project = tmp_path / 'staging/B09'
    project.mkdir(parents=True)
    source = project / 'core.spice'
    source.write_text('source')
    gds = project / 'core.gds'
    gds.write_bytes(b'layout one')
    modified = tmp_path / 'staged-project-configs/B09/lvs_config.json'
    modified.parent.mkdir(parents=True)
    modified.write_text(json.dumps({'TOP_LAYOUT': 'core'}))
    monkeypatch.setattr(lvs, 'resolve_project_data', lambda *_: (project / 'info.yaml', modified, gds))
    monkeypatch.setattr(staging_checks, 'layout_sha256', lambda path: hashlib.sha256(path.read_bytes()).hexdigest())
    report = tmp_path / 'staging.report'
    report.write_text(f'Data root: {project.parent}\nB09: staged\n  GDS saved: core.gds\n')
    output = tmp_path / 'checks/projects/B09/lvs'
    netlist = output / 'work/ext/core.layout.spice'
    cells = output / 'work/layout.cells'
    config = {'chips': [], '_jobs': 1, 'commands': {'staging_audit': [['audit']],
        'project_drc': [['drc']], 'project_lvs': [['lvs', '--output', str(output)]]}}
    seen = []
    def commands(config, phase, *args):
        if phase == 'project_lvs':
            seen.append((netlist.exists(), cells.exists()))
            netlist.parent.mkdir(parents=True, exist_ok=True)
            netlist.write_text('fresh extraction')
            cells.write_text('fresh hierarchy')
    monkeypatch.setattr(workflow, 'commands', commands)
    state = {'steps': {}}
    def stage():
        staging_checks.validate_projects(config, project.parent, tmp_path, state, {}, report)
    stage()
    stage()
    assert seen == [(False, False)]
    gds.write_bytes(b'layout two')
    stage()
    assert seen == [(False, False), (False, False)]
    source.write_text('source update only')
    stage()
    assert seen[-1] == (True, True)  # Extraction isn't invalidated for a source-only change.


def test_other_chip_prepare_does_not_invalidate_scoped_stage(tmp_path):
    run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    (run / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert invoke('stage') == 0
    staged_before = (tmp_path / 'integration-data/A01/info.yaml').read_bytes()
    (tmp_path / 'data/B02').mkdir()
    (tmp_path / 'data/B02/info.yaml').write_text('other chip update')
    chip = yaml.safe_load((tmp_path / 'chip.yaml').read_text())
    chip['chip']['name'] = 'chip_b'
    chip['projects'] = [dict(team='B02', variant='A', quadrant='NW')]
    (tmp_path / 'chip_b.yaml').write_text(yaml.safe_dump(chip))
    config = yaml.safe_load((tmp_path / 'workflow.yaml').read_text())
    config['chips'] = [dict(config='chip_b.yaml')]
    other_config = tmp_path / 'workflow_b.yaml'
    other_config.write_text(yaml.safe_dump(config))
    assert main(['prepare', '--config', str(other_config), '--run', str(tmp_path / 'run_b')]) == 0
    # Shared operational files and unrelated trees must never enter A01's scan.
    (tmp_path / 'data/audit.csv').write_text('audit from the other run')
    (tmp_path / 'data/B02/local-link').symlink_to(tmp_path / 'unrelated-target')
    assert invoke('stage') == 0
    assert invoke('build') == 0
    assert (tmp_path / 'integration-data/A01/info.yaml').read_bytes() == staged_before
    state = json.loads((run / 'state.json').read_text())
    assert set(state['candidates']) == {'A01/info.yaml'}
    assert set(state['staged_hashes']) == {'A01/info.yaml'}


def test_final_project_results_show_separate_drc_lvs_source_runs(capsys):
    from chipathon2026_integration.staging_checks import Display, project_result_sources
    from chipathon2026_integration.workflow import print_build_summary
    record = {'status': 'lvs fail', 'drc': 'pass', 'lvs': 'fail',
              'drc_cache': {'source_run': '/home/mitch/2026/runs/20261224-12'},
              'lvs_cache': {'source_run': '/home/mitch/2026/runs/20261220-1'}}
    expected = '  A38 [lvs fail] drc runs/20261224-12, lvs runs/20261220-1'
    chips = [{'name': 'chip', 'projects': ['A38']}]
    display = Display(['A38'], mode='plain', chips=chips)
    display.update('A38', 'lvs fail')
    display.final_details['A38'] = project_result_sources(record)
    display.finish()
    assert expected in capsys.readouterr().out
    print_build_summary({'chips': chips, 'commands': {}},
                        {'steps': {}, 'project_checks': {'A38': record}})
    assert expected in capsys.readouterr().out
    assert project_result_sources({'status': 'not checked'}) == ''
    assert project_result_sources({**record, 'drc_outcome': 'not_run', 'lvs': None}) == ''


def test_shared_prepare_import_initializes_subset_without_download_or_audit(tmp_path):
    source_run, invoke = setup(tmp_path)
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    (tmp_path / 'data/B02').mkdir()
    (tmp_path / 'data/B02/info.yaml').write_text('other project')
    chip_path = tmp_path / 'chip.yaml'
    chip = yaml.safe_load(chip_path.read_text())
    chip['projects'].append(dict(team='B02', variant='A', quadrant='SE'))
    chip_path.write_text(yaml.safe_dump(chip))
    config['commands']['audit'] = [[sys.executable, '-c',
        'from pathlib import Path; Path("data/audit.csv").write_text("Team,errors\\nA01,\\nB02,\\n"); print("global audit")']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    source_state = (source_run / 'state.json').read_bytes()
    source_record = (source_run / 'prepare.json').read_bytes()
    # Subset imports may use a different chip/workflow configuration.
    chip['projects'].pop()
    chip_path = tmp_path / 'subset.yaml'
    chip_path.write_text(yaml.safe_dump(chip))
    config['chips'] = [dict(config='subset.yaml')]
    subset = tmp_path / 'subset-workflow.yaml'
    subset.write_text(yaml.safe_dump(config))
    target = tmp_path / 'run_subset'
    order = (tmp_path / 'order').read_bytes()
    (tmp_path / 'data/B02/info.yaml').write_text('unrelated update after shared prepare')
    args = ['prepare', '--config', str(subset), '--run', str(target), '--import-prepare', str(source_run)]
    assert main(args) == 0
    assert (tmp_path / 'order').read_bytes() == order
    assert (source_run / 'state.json').read_bytes() == source_state
    assert (source_run / 'prepare.json').read_bytes() == source_record
    state = json.loads((target / 'state.json').read_text())
    assert set(state['candidates']) == {'A01/info.yaml'}
    assert state['steps'] == {}
    assert state['imported_prepare']['source_run'] == str(source_run)
    assert (target / 'audit.csv').read_bytes() == (source_run / 'audit.csv').read_bytes()
    assert (target / 'imported-prepare/audit---0.log').read_text() == 'global audit\n'
    assert (target / 'imported-prepare/prepare.json').read_bytes() == source_record
    assert not (tmp_path / 'integration-data').exists()
    (target / 'selection.json').write_text(json.dumps({'files': ['A01/info.yaml']}))
    assert main(['stage', '--config', str(subset), '--run', str(target)]) == 0
    assert (tmp_path / 'order').read_text().splitlines().count('download') == 1
    assert (source_run / 'prepare.json').read_bytes() == source_record
    assert main(args) == 0
    assert (target / 'prepare-before-1/imported-prepare/prepare.json').is_file()
    before_failed_import = (target / 'state.json').read_bytes()
    (tmp_path / 'data/A01/info.yaml').write_text('new relevant download')
    assert main(args) == 1
    assert (target / 'state.json').read_bytes() == before_failed_import
    assert not (target / 'prepare-before-2').exists()


@pytest.mark.parametrize('problem', ['changed', 'missing', 'added', 'wrong_root', 'uncovered', 'incomplete', 'audit_artifact'])
def test_shared_prepare_import_rejects_stale_or_incompatible_snapshot(tmp_path, problem):
    source_run, invoke = setup(tmp_path)
    assert invoke('prepare') == 0
    config = tmp_path / 'workflow.yaml'
    target = tmp_path / 'target'
    if problem == 'changed':
        (tmp_path / 'data/A01/info.yaml').write_text('changed since prepare')
    elif problem == 'missing':
        (tmp_path / 'data/A01/info.yaml').unlink()
    elif problem == 'added':
        (tmp_path / 'data/A01/new.spice').write_text('new source')
    elif problem == 'wrong_root':
        value = yaml.safe_load(config.read_text())
        value['data_root'] = 'different-data'
        config = tmp_path / 'different.yaml'
        config.write_text(yaml.safe_dump(value))
    elif problem == 'uncovered':
        chip_path = tmp_path / 'chip.yaml'
        chip = yaml.safe_load(chip_path.read_text())
        chip['projects'].append(dict(team='B02', variant='A', quadrant='SE'))
        chip_path.write_text(yaml.safe_dump(chip))
    elif problem == 'incomplete':
        state = json.loads((source_run / 'state.json').read_text())
        state.pop('prepare_snapshot_sha256')
        (source_run / 'state.json').write_text(json.dumps(state))
    else:
        (source_run / 'audit---0.log').write_text('changed after snapshot')
    order = (tmp_path / 'order').read_bytes()
    assert main(['prepare', '--config', str(config), '--run', str(target), '--import-prepare', str(source_run)]) == 1
    assert not (target / 'state.json').exists()
    assert not (target / '.lock').exists()
    assert (tmp_path / 'order').read_bytes() == order


def test_shared_prepare_covers_downloads_outside_source_chip_and_retains_audit_failures(tmp_path):
    source_run, invoke = setup(tmp_path)
    (tmp_path / 'data/B02').mkdir()
    (tmp_path / 'data/B02/info.yaml').write_text('downloaded but not in source chip')
    (tmp_path / 'data/download_manifest.json').write_text(json.dumps({
        'projects': [{'team': 'A01'}, {'team': 'B02'}]}))
    config_path = tmp_path / 'workflow.yaml'
    config = yaml.safe_load(config_path.read_text())
    config['commands']['audit'] = [[sys.executable, '-c', 'print("audit failed"); raise SystemExit(1)']]
    config_path.write_text(yaml.safe_dump(config))
    assert invoke('prepare') == 0
    source = json.loads((source_run / 'prepare.json').read_text())
    assert source['projects'] == ['A01', 'B02']
    assert set(json.loads((source_run / 'state.json').read_text())['candidates']) == {'A01/info.yaml'}
    chip = yaml.safe_load((tmp_path / 'chip.yaml').read_text())
    chip['projects'] = [dict(team='B02', variant='A', quadrant='NW')]
    (tmp_path / 'chip_b.yaml').write_text(yaml.safe_dump(chip))
    config['chips'] = [dict(config='chip_b.yaml')]
    config_path = tmp_path / 'workflow_b.yaml'
    config_path.write_text(yaml.safe_dump(config))
    target = tmp_path / 'run_b'
    assert main(['prepare', '--config', str(config_path), '--run', str(target),
                 '--import-prepare', str(source_run)]) == 0
    state = json.loads((target / 'state.json').read_text())
    assert set(state['candidates']) == {'B02/info.yaml'}
    assert state['imported_prepare']['audit_steps']['audit---0']['returncode'] == 1
    assert not (target / 'audit.csv').exists()
    assert 'audit failed' in (target / 'imported-prepare/audit---0.log').read_text()
    assert (tmp_path / 'order').read_text().splitlines().count('download') == 1
