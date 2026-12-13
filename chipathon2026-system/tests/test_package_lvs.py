import json
from pathlib import Path
import subprocess
import tarfile

from chipathon2026_integration.package_lvs import main, archive_path


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def config(path, **values):
    return write(path, json.dumps(values))


def test_archive_nested_configs_sources_globs_and_relocation(tmp_path):
    home = tmp_path / 'old home'
    def arc(path):
        return archive_path(path, home)
    tools = tmp_path / 'tools'
    build = home / 'integrated/lvs'
    pdk = tmp_path / 'pdk'
    library = write(pdk / 'process/models/base.spice', '.subckt model A B\n.ends\n')
    tech = config(tools / 'tech/process/base.json',
                  LVS_SPICE_FILES=['$PDK_ROOT/$PDK/models/*.spice'])
    spice_child = write(home / 'project/models/child.spice', '.lib tt\n.subckt c A B\n.ends\n.endl tt\n')
    spice = write(home / 'project/core.spice', f'.include "{spice_child}"\n.lib "models/child.spice" tt\n')
    header = write(home / 'project/include/core.vh', '`define VALUE 1\n')
    memory = write(home / 'project/data.hex', '0001\n')
    verilog = write(home / 'project/core.v', '`include "include/core.vh"\nmodule core; initial $readmemh("data.hex", data); endmodule\n')
    child_config = config(build / 'configs/A01.json', A01_ROOT='$HOME/project',
                          LVS_SPICE_FILES=['$A01_ROOT/core.spice'], LVS_VERILOG_FILES=['$A01_ROOT/core.v'])
    layout = home / 'integrated/chip.gds'
    layout.parent.mkdir(parents=True, exist_ok=True)
    layout.write_bytes(b'binary\x00GDS')
    top = config(build / 'chip_lvs_config.json', INCLUDE_CONFIGS=[
        '$LVS_ROOT/tech/$PDK/base.json', '${LVS_BUILD_ROOT}/configs/A01.json'],
        TOP_SOURCE='chip', TOP_LAYOUT='$TOP_SOURCE', LAYOUT_FILE='$HOME/integrated/$TOP_SOURCE.gds',
        LVS_SPICE_FILES=[], LVS_VERILOG_FILES=[])
    originals = {path: path.read_bytes() for path in (top, child_config, spice, verilog, layout)}
    archive = tmp_path / 'bundle.tar.gz'
    env = {'HOME': str(home), 'LVS_ROOT': str(tools), 'LVS_BUILD_ROOT': str(build),
           'PDK_ROOT': str(pdk), 'PDK': '$PROCESS', 'PROCESS': 'process'}
    argv = [str(top), '-o', str(archive)]
    for key, value in env.items():
        argv.extend(['--env', f'{key}={value}'])
    assert main(argv) == 0
    extracted = tmp_path / 'moved archive'
    with tarfile.open(archive) as stream:
        assert all(not name.startswith('/') and '..' not in Path(name).parts for name in stream.getnames())
        for member in stream.getmembers():
            assert str(home) not in member.name
            if member.isfile():
                assert str(home).encode() not in stream.extractfile(member).read()
        stream.extractall(extracted, filter='data')
    manifest = json.loads((extracted / 'manifest.json').read_text())
    assert {arc(path) for path in (top, child_config, tech, spice, spice_child, verilog, header, memory, library, layout)} <= {
        item['source'] for item in manifest['files']}
    assert (extracted / arc(layout)).read_bytes() == b'binary\x00GDS'
    assert (extracted / 'originals' / arc(spice)).read_bytes() == originals[spice].replace(str(home).encode(), b'$HOME')
    relocated_spice = (extracted / arc(spice)).read_text()
    assert '.include "models/child.spice"' in relocated_spice
    assert all(path.read_bytes() == content for path, content in originals.items())
    result = subprocess.run(['bash', '-c',
        'source "$1/setup_env.sh"; printf "%s\\n" "$HOME" "$LVS_BUILD_ROOT" "$PDK" "$LVS_ARCHIVE_CONFIG"',
        'bash', str(extracted)], check=True, text=True, capture_output=True)
    lines = result.stdout.splitlines()
    assert lines == [str(extracted / arc(home)), str(extracted / arc(build)),
                     'process', str(extracted / 'lvs_config.json')]
    # All normalized configuration paths expand into the relocated tree.
    root = str(extracted)
    def walk(path):
        data = json.loads(path.read_text())
        for key, value in data.items():
            if key in ('INCLUDE_CONFIGS', 'LAYOUT_FILE', 'LVS_SPICE_FILES', 'LVS_VERILOG_FILES'):
                for reference in value if isinstance(value, list) else [value]:
                    target = Path(reference.replace('$LVS_ARCHIVE_ROOT', root))
                    assert target.is_file()
                    if key == 'INCLUDE_CONFIGS':
                        walk(target)
    walk(extracted / 'lvs_config.json')


def test_missing_variables_files_and_cycles_preserve_output(tmp_path, capsys):
    top = config(tmp_path / 'lvs.json', LAYOUT_FILE='$NOT_SET/top.gds')
    output = tmp_path / 'existing.tar'
    output.write_bytes(b'keep')
    assert main([str(top), '-o', str(output)]) == 1
    assert 'Unresolved variable' in capsys.readouterr().err
    assert output.read_bytes() == b'keep'
    config(top, INCLUDE_CONFIGS=['lvs.json'])
    assert main([str(top), '-o', str(output)]) == 1
    assert 'Cyclic INCLUDE_CONFIGS' in capsys.readouterr().err
    config(top, LAYOUT_FILE='missing.gds')
    assert main([str(top), '-o', str(output)]) == 1
    assert 'Referenced file not found' in capsys.readouterr().err
    assert output.read_bytes() == b'keep'


def test_manifest_environment_symlinks_and_source_cycles(tmp_path):
    real = write(tmp_path / 'real.gds', 'layout')
    link = tmp_path / 'link.gds'
    link.symlink_to(real)
    top = config(tmp_path / 'lvs.json', LAYOUT_FILE='$DATA_ROOT/link.gds')
    manifest = config(tmp_path / 'manifest.json', environment={'DATA_ROOT': str(tmp_path)})
    output = tmp_path / 'bundle.tar'
    assert main([str(top), '-o', str(output), '--manifest', str(manifest)]) == 0
    with tarfile.open(output) as stream:
        member = stream.getmember(archive_path(link))
        assert member.isfile() and not member.issym()
        assert stream.extractfile(member).read() == b'layout'
    write(tmp_path / 'a.spice', '.include "b.spice"\n')
    write(tmp_path / 'b.spice', '.include "a.spice"\n')
    config(top, LVS_SPICE_FILES=['a.spice'])
    assert main([str(top), '-o', str(output)]) == 1


def test_nested_nonstandard_extensions_and_commented_verilog_includes(tmp_path):
    write(tmp_path / 'netlists/core.v', '/*\n`include "missing.vh"\n*/\n`include "../include/header.def"\n')
    write(tmp_path / 'include/header.def', '`include "nested.data"\n')
    leaf = write(tmp_path / 'include/nested.data', '`define VALUE 4\n')
    write(tmp_path / 'models/core.spice', '.lib tt $ local section\n.include "nested.model"\n.endl tt\n')
    write(tmp_path / 'models/nested.model', '.inc "leaf.data"\n')
    spice_leaf = write(tmp_path / 'models/leaf.data', '.model example nmos\n')
    top = config(tmp_path / 'top.json', LVS_VERILOG_FILES=['netlists/core.v'], LVS_SPICE_FILES=['models/core.spice'])
    output = tmp_path / 'archive.tgz'
    assert main([str(top), '-o', str(output)]) == 0
    with tarfile.open(output) as stream:
        assert archive_path(leaf) in stream.getnames()
        assert archive_path(spice_leaf) in stream.getnames()


def test_no_glob_matches_and_variable_cycles_fail_explicitly(tmp_path, capsys):
    top = config(tmp_path / 'top.json', LVS_SPICE_FILES=['missing/*.spice'])
    assert main([str(top), '-o', str(tmp_path / 'archive.tar')]) == 1
    assert 'No files match' in capsys.readouterr().err
    config(top, LAYOUT_FILE='$A/file.gds')
    assert main([str(top), '-o', str(tmp_path / 'archive.tar'), '--env', 'A=$B', '--env', 'B=$A']) == 1
    assert 'Cyclic variable reference' in capsys.readouterr().err


def test_static_tcl_env_dependencies_and_dynamic_verilog_rejection(tmp_path, capsys):
    child = write(tmp_path / 'pdk/leaf.tcl', 'set example 1\n')
    setup = write(tmp_path / 'setup.tcl', 'source "$::env(PDK_ROOT)/leaf.tcl"\n')
    top = config(tmp_path / 'top.json', NETGEN_SETUP='setup.tcl')
    archive = tmp_path / 'bundle.tar'
    assert main([str(top), '-o', str(archive), '--env', f'PDK_ROOT={child.parent}']) == 0
    with tarfile.open(archive) as stream:
        assert archive_path(child) in stream.getnames()
        assert b'[file dirname [info script]]' in stream.extractfile(archive_path(setup)).read()
    write(tmp_path / 'top.v', '`include `DYNAMIC_FILENAME\n')
    config(top, LVS_VERILOG_FILES=['top.v'])
    assert main([str(top), '-o', str(archive)]) == 1
    assert 'dynamic Verilog include' in capsys.readouterr().err


def test_home_relative_layout_and_external_name_collisions(tmp_path):
    home = tmp_path / 'home/person'
    home_file = write(home / 'project/data.gds', 'home layout')
    external_file = write(tmp_path / 'project/data.gds', 'external layout')
    top = config(home / 'project/config.json', LAYOUT_FILE=str(home_file),
                 EXTRA_FILES=[str(external_file)])
    output = tmp_path / 'bundle.tar'
    assert main([str(top), '-o', str(output), '--env', f'HOME={home}']) == 0
    with tarfile.open(output) as stream:
        assert stream.extractfile('files/project/data.gds').read() == b'home layout'
        assert stream.extractfile(archive_path(external_file, home)).read() == b'external layout'
        for member in stream.getmembers():
            assert '..' not in Path(member.name).parts
            assert str(home) not in member.name
            if member.isfile():
                assert str(home).encode() not in stream.extractfile(member).read()
