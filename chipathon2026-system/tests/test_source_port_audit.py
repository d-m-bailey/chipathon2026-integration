import json
from pathlib import Path

import pytest

from chipathon2026_integration.gds_project_audit import Pin, ReportRecord
from chipathon2026_integration.source_port_audit import expected_ports, source_port_errors


def setup(tmp_path, text, language='spice'):
    source = tmp_path / ('top.v' if language == 'verilog' else 'top.spice')
    source.write_text(text)
    key = 'LVS_VERILOG_FILES' if language == 'verilog' else 'LVS_SPICE_FILES'
    (tmp_path / 'lvs.json').write_text(json.dumps({'TOP_SOURCE':'core', key:[f'$UPRJ_ROOT/{source.name}']}))
    record = ReportRecord('A01', fields={'project_root':str(tmp_path), 'lvs_config':'lvs.json'})
    return record, source


def errors(tmp_path, pins, **kwargs):
    return source_port_errors(ReportRecord('A01', fields={'project_root':str(tmp_path),'lvs_config':'lvs.json'}),
        {}, tmp_path/'info.yaml', pins, kwargs.pop('texts', []), **kwargs)


def test_spice_exact_ports_and_continuations(tmp_path):
    pins = [Pin('VDD','power'),Pin('VSS','ground'),Pin('data[0]','input_cmos')]
    expected = expected_ports(pins, [])
    setup(tmp_path, '.subckt core VDD VSS\n+ data[0] data_PU[0] data_PD[0] params: m=1\n.ends core\n')
    assert errors(tmp_path, pins) == []
    (tmp_path/'top.spice').write_text('.subckt core VDD vss data[0] data_PU[0] EXTRA\n.ends core\n')
    found = errors(tmp_path, pins)
    assert any('missing DEF nets: VSS, data_PD[0]' in value for value in found)
    assert any('extra ports: EXTRA, vss' in value for value in found)
    assert expected == {'VDD','VSS','data[0]','data_PU[0]','data_PD[0]'}


@pytest.mark.parametrize('parameterized', [False,True])
def test_verilog_bus_bits_are_compared_to_def_names(tmp_path, parameterized):
    width = 'WIDTH-1' if parameterized else '1'
    parameters = '#(parameter WIDTH=2)' if parameterized else ''
    setup(tmp_path, f'module core {parameters} (input [{width}:0] data, data_PU, data_PD, inout VDD, VSS);\nendmodule\n', 'verilog')
    pins = [Pin('VDD','power'),Pin('VSS','ground'),*[Pin(f'data[{i}]','input_cmos') for i in range(2)]]
    assert errors(tmp_path, pins) == []
    pins.append(Pin('analog','analog'))
    assert any('missing DEF nets: analog' in error for error in errors(tmp_path, pins))


def test_nonansi_verilog_and_top_source_in_recursive_includes(tmp_path):
    setup(tmp_path, '`include "nested.vh"\n', 'verilog')
    (tmp_path/'nested.vh').write_text('module core (VSS, data);\ninout VSS;\ninput [1:0] data;\nendmodule\n')
    assert errors(tmp_path, [Pin('VSS','ground'), Pin('data[0]','analog'), Pin('data[1]','analog')]) == []


def test_bidirectional_controls_are_required(tmp_path):
    pins = [Pin('gpio','bidirectional')]
    expected = expected_ports(pins, [])
    assert {'gpio_IN','gpio_OUT','gpio_OE','gpio_PU','gpio_PD'} <= expected
    setup(tmp_path, '.subckt core ' + ' '.join(sorted(expected)) + '\n.ends\n')
    assert errors(tmp_path,pins) == []
    (tmp_path/'top.spice').write_text('.subckt core gpio_IN gpio_OUT\n.ends\n')
    assert any('missing DEF nets' in value for value in errors(tmp_path,pins))


def test_actual_def_net_names_are_authoritative(tmp_path):
    pins = [Pin('signal','analog')]
    setup(tmp_path,'.subckt core exact_net\n.ends\n')
    root = tmp_path/'defs/A01/project_defs/A'
    root.mkdir(parents=True)
    (root/'A01_A.def').write_text('''VERSION 5.8 ;
DESIGN core ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 1000 1000 ) ;
PINS 1 ;
- port + NET exact_net + DIRECTION INOUT + USE SIGNAL
  + LAYER Metal2 ( 0 0 ) ( 10 10 ) + FIXED ( 0 0 ) N ;
END PINS
END DESIGN
''')
    assert errors(tmp_path,pins,project_def_root=tmp_path/'defs') == []
    stale = root.parent / 'STALE' / 'A01_STALE.def'
    stale.parent.mkdir()
    stale.write_text((root/'A01_A.def').read_text().replace('exact_net', 'old_net'))
    assert errors(tmp_path,pins,project_defs=[root/'A01_A.def']) == []
    assert any('missing' in message and 'old_net' in message for message in
               errors(tmp_path,pins,project_def_root=tmp_path/'defs'))
    assert any('missing DEF nets: signal' in value for value in errors(tmp_path,pins))


def test_case_resolution_and_missing_top_failures(tmp_path):
    setup(tmp_path,'.subckt core reset reset_pu reset_pd\n.ends\n')
    pins = [Pin('reset','input_cmos')]
    assert errors(tmp_path,pins,texts=['reset','reset_pu','reset_pd']) == []
    assert errors(tmp_path,pins)
    (tmp_path/'top.spice').write_text('.subckt different reset reset_pu reset_pd\n.ends\n')
    assert 'TOP_SOURCE' in errors(tmp_path,pins)[0]


def test_duplicate_source_ports_are_errors(tmp_path):
    setup(tmp_path,'.subckt core VSS VSS\n.ends\n')
    assert any('duplicate ports: VSS' in value for value in errors(tmp_path,[Pin('VSS','ground')]))


@pytest.mark.parametrize("failure", ["source", "geometry", "text", "zero_area"])
def test_audit_interface_or_containment_failure_is_fatal_without_strict(tmp_path, monkeypatch, failure, capsys):
    from collections import OrderedDict
    from chipathon2026_integration import gds_project_audit as audit
    record, _ = setup(tmp_path,'.subckt core VDD signal VSS' + (' EXTRA' if failure == 'source' else '') + '\n.ends\n')
    config_path=tmp_path/'lvs.json'
    data=json.loads(config_path.read_text())
    data['LAYOUT_FILE']='top.gds'
    config_path.write_text(json.dumps(data))
    (tmp_path/'top.gds').write_bytes(b'layout placeholder')
    (tmp_path/'info.yaml').write_text('''project:
  lvs_config: lvs.json
pins:
  - {name: VDD, io_type: power}
  - {name: signal, io_type: analog}
  - {name: VSS, io_type: ground}
''')
    record.fields.update({'info.yaml':str(tmp_path/'info.yaml'),
        'GDS saved':str(tmp_path/'top.gds'),'TOP_LAYOUT':'core'})
    monkeypatch.setattr(audit,'parse_download_report',lambda _: [record])
    monkeypatch.setattr(audit,'inspect_gds',lambda **kwargs: audit.GdsInspection(
        10,10,OrderedDict((name,1) for name in ('VDD','wrong_signal' if failure == 'text' else 'signal','VSS')),
        computed_width_um=10,computed_height_um=10,block_type='analog',
        containment_errors=[f'geometry outside PR_bndry on layer 81/0: cell=child_{i} shape=box local bbox (0,0)-(10,10)' for i in range(3)] if failure == 'geometry' else [],
        zero_area_errors=[f'zero-area geometry: Cell: degenerate_{i} | Type: PATH' for i in range(2)] if failure == 'zero_area' else []))
    report=tmp_path/'download.report'
    report.write_text('placeholder')
    output=tmp_path/'audit.csv'
    args = [str(report), '-o', str(output)] + (['--strict'] if failure == 'text' else [])
    assert audit.main(args) == 1
    message = {'source': 'extra ports: EXTRA', 'geometry': 'geometry outside PR_bndry',
               'text': "unmatched layout text: 'wrong_signal'", 'zero_area': 'zero-area geometry'}[failure]
    assert message in output.read_text()
    displayed = capsys.readouterr().out
    assert message in displayed
    if failure == 'zero_area':
        import csv
        with output.open(newline='') as handle:
            csv_errors = next(csv.DictReader(handle))['errors']
        assert csv_errors.count('zero-area geometry') == 1
        assert 'degenerate_' not in csv_errors
        assert 'degenerate_0' in displayed and 'degenerate_1' in displayed
    if failure == 'geometry':
        import csv
        with output.open(newline='') as handle:
            csv_errors = next(csv.DictReader(handle))['errors']
        assert csv_errors.count('geometry outside PR_bndry') == 1
        assert 'cell=child_' not in csv_errors
        assert 'see audit log' in csv_errors
        for i in range(3):
            assert f'cell=child_{i}' in displayed


def test_missing_sources_globs_and_includes_are_silently_skipped(tmp_path, capsys):
    setup(tmp_path,'.include "missing_include.spice"\n.subckt core VSS\n.ends core\n')
    path=tmp_path/'lvs.json'
    data=json.loads(path.read_text())
    data['LVS_SPICE_FILES'] += ['missing.spice', '$PDK_ROOT/$PDK/libs.ref/missing/spice/*.spice']
    data['LVS_VERILOG_FILES'] = ['missing.v']
    path.write_text(json.dumps(data))
    assert errors(tmp_path,[Pin('VSS','ground')]) == []
    captured=capsys.readouterr()
    assert captured.out == captured.err == ''
    (tmp_path/'top.spice').unlink()
    messages=errors(tmp_path,[Pin('VSS','ground')])
    assert len(messages) == 1
    assert "TOP_SOURCE 'core' not found" in messages[0]


def test_source_ports_follow_bare_bidir_layout_alias(tmp_path):
    pins = [Pin('DATA[0]', 'bidirectional')]
    texts = ['DATA[0]', 'DATA_in[0]', 'DATA_oe[0]']
    names = expected_ports(pins, texts)
    assert 'DATA[0]' in names and 'DATA_OUT[0]' not in names
    assert 'DATA_in[0]' in names and 'DATA_oe[0]' in names
    setup(tmp_path, '.subckt core ' + ' '.join(sorted(names)) + '\n.ends core\n')
    assert errors(tmp_path, pins, texts=texts) == []


def test_source_ports_for_overlapping_output_bases(tmp_path):
    pins = [Pin(name, 'bidirectional') for name in ('rxd', 'rxd_out')]
    names = expected_ports(pins, ['rxd', 'rxd_out'])
    assert {'rxd', 'rxd_out'} <= names
    assert 'rxd_OUT' not in names and 'rxd_out_OUT' not in names
    setup(tmp_path, '.subckt core ' + ' '.join(sorted(names)) + '\n.ends core\n')
    assert errors(tmp_path, pins, texts=['rxd', 'rxd_out']) == []
