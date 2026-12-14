"""Exercise the bundled fill script against actual hierarchical GDS geometry."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("metal_layer", [34, 36, 42, 46, 81])
def test_metal_fill_respects_its_hierarchical_blocker(tmp_path, metal_layer):
    klayout = shutil.which('klayout')
    if not klayout:
        pytest.skip('KLayout is required for fill verification')
    source, output = tmp_path / 'source.gds', tmp_path / 'filled.gds'
    generator = tmp_path / 'generate.py'
    generator.write_text(f'''
import pya
layout = pya.Layout()
layout.dbu = 0.001
public = layout.create_cell('chip')
lvs = layout.create_cell('chip_lvs')
public.insert(pya.CellInstArray(lvs.cell_index(), pya.Trans()))
lvs.shapes(layout.layer(0,0)).insert(pya.Box(0,0,80000,80000))
logo = layout.create_cell('logo')
logo.shapes(layout.layer({metal_layer},5)).insert(pya.Box(0,0,40000,40000))
lvs.insert(pya.CellInstArray(logo.cell_index(), pya.Trans(20000,20000)))
layout.write({str(source)!r})
''')
    subprocess.run([klayout, '-b', '-r', str(generator)], check=True, capture_output=True, text=True, timeout=60)
    fill_script = Path(__file__).parents[1] / 'scripts/gf180_fill/fill_all.rb'
    completed = subprocess.run([klayout, '-b', '-zz', '-r', str(fill_script),
        '-rd', f'input={source}', '-rd', f'output={output}',
        '-rd', 'threads=1', '-rd', 'no_scribe_line=true'], capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    checker = tmp_path / 'check.py'
    checker.write_text(f'''
import pya
layout=pya.Layout()
layout.read({str(output)!r})
top=layout.cell('chip')
blocked=pya.Region(top.begin_shapes_rec(layout.layer({metal_layer},5)))
fill=pya.Region(top.begin_shapes_rec(layout.layer({metal_layer},4)))
assert not blocked.is_empty()
assert not fill.is_empty(), 'test must generate fill outside the blocker'
assert (blocked & fill).is_empty(), 'metal fill intersects its hierarchical datatype-5 blocker'
for other_layer in (34,36,42,46,81):
    if other_layer != {metal_layer}:
        other=pya.Region(top.begin_shapes_rec(layout.layer(other_layer,4)))
        assert not (blocked & other).is_empty(), 'blocker must not suppress another metal level'
assert pya.Region(layout.cell('chip_lvs').begin_shapes_rec(layout.layer({metal_layer},4))).is_empty()
''')
    checked = subprocess.run([klayout, '-b', '-r', str(checker)], capture_output=True, text=True, timeout=60)
    assert checked.returncode == 0, checked.stdout + checked.stderr
