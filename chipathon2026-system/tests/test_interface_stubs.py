import pytest

from chipathon2026_integration.cli import main
from chipathon2026_integration.errors import ConfigError
from chipathon2026_integration.interface_stubs import write_interface_stubs
from chipathon2026_integration.source_port_audit import verilog_ports


def make_def(tmp_path, terminals):
    path = tmp_path / 'project.def'
    path.write_text('VERSION 5.8 ;\nDESIGN core ;\nUNITS DISTANCE MICRONS 1000 ;\n'
                    + f'PINS {len(terminals)} ;\n'
                    + ''.join(f'- {name} + NET {name} + DIRECTION {direction} + USE SIGNAL + LAYER Metal2 ( 0 0 ) ( 1 1 ) + FIXED ( 0 0 ) N ;\n'
                              for name, direction in terminals)
                    + 'END PINS\nEND DESIGN\n')
    return path


def test_stubs_preserve_exact_ports_and_group_buses(tmp_path):
    terminals = [('DATA_oe[2]', 'INPUT'), ('DATA_oe[3]', 'INPUT'),
                 ('rxd', 'OUTPUT'), ('rxd_out', 'OUTPUT'),
                 ('VSS', 'INOUT'), ('flag[5]', 'OUTPUT')]
    path = make_def(tmp_path, terminals)
    assert main(['generate-interface-stubs', str(path)]) == 0
    v = path.with_name('project_stub.v').read_text()
    spice = path.with_name('project_stub.spice').read_text()
    assert 'input [3:2] DATA_oe' in v
    assert 'output [5:5] flag' in v
    assert 'inout VSS' in v
    expected = {name for name, _ in terminals}
    assert set(verilog_ports(v, 'core')) == expected
    assert [line.strip().split()[-1] for line in v.splitlines() if line.strip().startswith(('input ', 'output ', 'inout '))] == ['DATA_oe,', 'VSS,', 'flag,', 'rxd,', 'rxd_out']
    assert [name for line in spice.splitlines() if line.startswith('+ ') for name in line[2:].split()] == [
        'DATA_oe[3]', 'DATA_oe[2]', 'VSS', 'flag[5]', 'rxd', 'rxd_out']


@pytest.mark.parametrize('terminals', [
    [('data[0]', 'INPUT'), ('data[2]', 'INPUT')],
    [('data', 'INPUT'), ('data[0]', 'INPUT')],
    [('data[0]', 'INPUT'), ('data[1]', 'OUTPUT')],
])
def test_invalid_bus_interfaces_fail_without_writing_stubs(tmp_path, terminals):
    with pytest.raises(ConfigError):
        write_interface_stubs(make_def(tmp_path, terminals))
    assert not list(tmp_path.glob('*_stub.*'))


def test_spice_wraps_port_lines_without_changing_order(tmp_path):
    names = [f'signal_{index:02}' for index in range(25)]
    path = make_def(tmp_path, [(name, 'INPUT') for name in reversed(names)])
    _, spice_path = write_interface_stubs(path)
    lines = [line for line in spice_path.read_text().splitlines() if line.startswith('+ ')]
    assert len(lines) > 1
    assert all(len(line.encode('utf-8')) <= 80 for line in lines)
    assert all(len(line.split()) > 2 for line in lines)
    assert [name for line in lines for name in line[2:].split()] == names
