from pathlib import Path
from types import SimpleNamespace

import pytest

from chipathon2026_integration.errors import ConfigError
from chipathon2026_integration.fullchip import (
    BLOCKAGE_RE,
    _def_transform,
    BaseChipDefinition,
    BaseVariantGeometry,
    ChipRequest,
    Placement,
    ProjectRequest,
    generate_chip_padring,
    load_chip_request,
    prefix_name,
    transform_box,
    transform_slot,
    validate_padring_cell_orientations,
    write_integrated_component_lef,
    write_top_verilog,
)
from chipathon2026_integration.constants import IO_CELLS
from chipathon2026_integration.fullchip_cli import (
    _fill_command,
    _gds_lef_paths,
    main as fullchip_main,
)
from chipathon2026_integration.fullchip_lvs_cli import parser as lvs_parser
from chipathon2026_integration.project_defs_cli import build_command, parser as project_defs_parser
from chipathon2026_integration.virtual_def import BLOCK_VARIANTS


def _base_chip(tmp_path: Path) -> BaseChipDefinition:
    return BaseChipDefinition(
        tmp_path / "base_chip.yaml", "chipathon2026_2935_v1",
        (0, 0, 2935, 2935), dict(IO_CELLS),
        {
            code: BaseVariantGeometry(variant.origin, variant.width, variant.height)
            for code, variant in BLOCK_VARIANTS.items()
        },
    )


def _write_base_chip(path: Path) -> None:
    variants = "\n".join(
        f"  {code}:\n    origin_um: [{variant.origin[0]}, {variant.origin[1]}]\n"
        f"    size_um: [{variant.width}, {variant.height}]"
        for code, variant in BLOCK_VARIANTS.items()
    )
    cells = "\n".join(f"  {key}: {value}" for key, value in IO_CELLS.items())
    path.write_text(
        "schema_version: 1\nchip:\n  name: chipathon2026_2935_v1\n"
        "  diearea_um: [0, 0, 2935, 2935]\nio_cells:\n"
        + cells + "\nblock_variants:\n" + variants + "\n",
        encoding="utf-8",
    )


def test_load_chip_request_strict_schema(tmp_path: Path):
    _write_base_chip(tmp_path / "base.yaml")
    path = tmp_path / "chip.yaml"
    path.write_text(
        """schema_version: 2
base_chip: base.yaml
chip:
  name: demo_chip
  minimum_project_gap_um: 10
projects:
  - team: A01
    variant: A
    quadrant: NE
""",
        encoding="utf-8",
    )
    request = load_chip_request(path)
    assert request.name == "demo_chip"
    assert request.base_chip.path == (tmp_path / "base.yaml").resolve()
    assert request.projects == (ProjectRequest("A01", "A", "NE"),)


def test_fullchip_rejects_noncanonical_destination_dbu(tmp_path: Path):
    assert fullchip_main([
        str(tmp_path / "integration.yaml"),
        "--padring", str(tmp_path / "padring"),
        "--tech-pdk", str(tmp_path / "pdk"),
        "--output-root", str(tmp_path / "output"),
        "--def-dbu", "0.001",
    ]) == 1
    report = (tmp_path / "output/integration_validation.json").read_text(encoding="utf-8")
    assert "requires --def-dbu 0.005" in report


def test_gds_manifest_uses_component_lef_basename_and_absolute_process_lefs(
    tmp_path: Path, monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    paths = _gds_lef_paths(
        Path("build/integrated/demo_components.lef"),
        Path("build/integrated/demo.def"),
        [Path("pdk/io.lef")],
    )
    assert paths == [
        "demo_components.lef",
        str(tmp_path / "pdk/io.lef"),
    ]


def test_component_lef_must_share_integrated_def_directory(tmp_path: Path):
    with pytest.raises(ConfigError, match="must be in the integrated DEF directory"):
        _gds_lef_paths(
            tmp_path / "other/demo_components.lef",
            tmp_path / "integrated/demo.def",
            [],
        )


def test_fill_is_a_post_integration_stage(tmp_path: Path):
    command = _fill_command(
        Path("klayout"), Path("fill_all.rb"),
        tmp_path / "demo_unfilled.gds", tmp_path / "demo.gds",
    )
    assert command == [
        "klayout", "-b", "-zz", "-r", "fill_all.rb",
        "-rd", f"input={tmp_path / 'demo_unfilled.gds'}",
        "-rd", f"output={tmp_path / 'demo.gds'}",
        "-rd", "no_scribe_line=true",
    ]


@pytest.mark.parametrize(
    ("quadrant", "expected"),
    [
        ("NW", (70000, 295000, "N")),
        ("NE", (295000, 295000, "FN")),
        ("SE", (295000, 70000, "S")),
        ("SW", (70000, 70000, "FS")),
    ],
)
def test_integrated_def_transform_uses_transformed_bbox_lower_left(
    tmp_path: Path, quadrant: str, expected: tuple[int, int, str],
):
    request = ProjectRequest("A01", "A", quadrant)
    placement = SimpleNamespace(
        artifacts=SimpleNamespace(request=request),
    )
    chip = ChipRequest("demo", _base_chip(tmp_path), 10, (request,))
    assert _def_transform(chip, placement, 200) == expected


def test_lvs_cli_has_no_separate_configuration_generation_action():
    with pytest.raises(SystemExit):
        lvs_parser().parse_args(["generate", "integration.yaml"])
    with pytest.raises(SystemExit):
        lvs_parser().parse_args(["download"])
    assert lvs_parser().parse_args(["run", "integration.yaml"]).action == "run"


def test_batch_project_defs_builds_all_team_targets(tmp_path: Path):
    args = project_defs_parser().parse_args([
        str(tmp_path / "integration.yaml"),
        "--data-root", str(tmp_path / "data"),
        "--output-dir", str(tmp_path / "padframes"),
        "--pdk-root", str(tmp_path / "pdks"),
    ])
    command = build_command(args, ["A01", "B02"])
    assert "project-def-A01" in command
    assert "project-def-B02" in command
    assert f"DATA_ROOT={tmp_path / 'data'}" in command
    assert f"OUTPUT_DIR={tmp_path / 'padframes'}" in command
    assert f"TECH_PDK={tmp_path / 'pdks/gf180mcuD'}" in command


def test_base_chip_rejects_duplicate_io_type(tmp_path: Path):
    base = tmp_path / "base.yaml"
    _write_base_chip(base)
    text = base.read_text(encoding="utf-8")
    base.write_text(
        text.replace(
            "  input_cmos: gf180mcu_fd_io__in_c\n",
            "  input_cmos: gf180mcu_fd_io__in_c\n  input_cmos: duplicate_cell\n",
        ),
        encoding="utf-8",
    )
    integration = tmp_path / "integration.yaml"
    integration.write_text(
        "schema_version: 2\nbase_chip: base.yaml\nchip:\n  name: demo\n"
        "  minimum_project_gap_um: 10\nprojects:\n"
        "  - team: A01\n    variant: A\n    quadrant: NW\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="duplicate key"):
        load_chip_request(integration)


def test_quadrant_slot_derivation_matches_a_examples():
    canonical = [f"W{i:02d}" for i in range(12, 23)] + [f"N{i:02d}" for i in range(1, 12)]
    assert [transform_slot(slot, "NE") for slot in canonical] == (
        [f"E{i:02d}" for i in range(12, 23)] + [f"N{i:02d}" for i in range(22, 11, -1)]
    )
    assert [transform_slot(slot, "SE") for slot in canonical] == (
        [f"E{i:02d}" for i in range(11, 0, -1)] + [f"S{i:02d}" for i in range(22, 11, -1)]
    )
    assert [transform_slot(slot, "SW") for slot in canonical] == (
        [f"W{i:02d}" for i in range(11, 0, -1)] + [f"S{i:02d}" for i in range(1, 12)]
    )


def test_transform_box_normalizes_reflections():
    diearea = (0, 0, 2935, 2935)
    assert transform_box((350, 1475, 1460, 2585), "NE", diearea) == (1475, 1475, 2585, 2585)
    assert transform_box((350, 1475, 1460, 2585), "SE", diearea) == (1475, 350, 2585, 1460)


def test_prefix_is_case_insensitive():
    assert prefix_name("A01", "DATA") == "A01_DATA"
    assert prefix_name("A01", "a01_DATA") == "a01_DATA"


def test_fullchip_blockage_parser_accepts_def_rect_syntax_without_plus():
    placement = BLOCKAGE_RE.fullmatch("- PLACEMENT RECT ( 0 0 ) ( 20 30 ) ;")
    routing = BLOCKAGE_RE.fullmatch("- LAYER Metal2 RECT ( 1 2 ) ( 21 32 ) ;")
    assert placement is not None and placement.group("placement") == "PLACEMENT"
    assert routing is not None and routing.group("layer") == "Metal2"
    assert BLOCKAGE_RE.fullmatch("- LAYER Metal2 + RECT ( 1 2 ) ( 21 32 ) ;") is None


def test_chip_padring_merges_project_and_keeps_boundaries(tmp_path: Path):
    template = Path(__file__).parents[1] / "padring_template.cfg"
    request = ProjectRequest("A01", "D", "SE")
    pins = (
        {"name": "vss", "io_type": "ground"},
        {"name": "sig", "io_type": "input_cmos"},
        {"name": "vdd", "io_type": "power"},
    )
    artifacts = SimpleNamespace(request=request, pins=pins)
    placement = SimpleNamespace(
        artifacts=artifacts,
        transformed_slots=("E06", "E05", "E04"),
    )
    chip = ChipRequest("demo", _base_chip(tmp_path), 10, (request,))
    cfg, mapping = generate_chip_padring(chip, [placement], template)
    assert "PAD E04 E gf180mcu_fd_io__dvdd ;" in cfg
    assert "PAD E05 E gf180mcu_fd_io__in_c ;" in cfg
    assert "PAD E06 E gf180mcu_fd_io__dvss ;" in cfg
    assert cfg.count("BREAK ;") == 2
    assert [pad["slot"] for pad in mapping["pads"] if not pad.get("generated")] == ["E04", "E05", "E06"]


def test_chip_padring_uses_base_chip_io_cell_mapping(tmp_path: Path):
    template = Path(__file__).parents[1] / "padring_template.cfg"
    request = ProjectRequest("A01", "D", "NW")
    pins = (
        {"name": "vss", "io_type": "ground"},
        {"name": "sig", "io_type": "input_cmos"},
        {"name": "vdd", "io_type": "power"},
    )
    placement = SimpleNamespace(
        artifacts=SimpleNamespace(request=request, pins=pins),
        transformed_slots=("W17", "W18", "W19"),
    )
    base = _base_chip(tmp_path)
    base.io_cells["input_cmos"] = "custom_input_cell"
    chip = ChipRequest("demo", base, 10, (request,))
    cfg, _ = generate_chip_padring(chip, [placement], template)
    assert "PAD W18 W custom_input_cell ;" in cfg


@pytest.mark.parametrize(
    ("quadrant", "slots", "flipped_slots", "normal_slots"),
    [
        (
            "NE", tuple([f"E{i:02d}" for i in range(12, 23)] + ["N22"]),
            ("E12", "N22"), (),
        ),
        (
            "SE", tuple([f"E{i:02d}" for i in range(11, 0, -1)] + ["S22"]),
            (), ("E11", "S22"),
        ),
        (
            "SW", tuple([f"W{i:02d}" for i in range(11, 0, -1)] + ["S01"]),
            ("W11", "S01"), (),
        ),
    ],
)
def test_chip_padring_applies_quadrant_side_flips(
    tmp_path: Path, quadrant: str, slots: tuple[str, ...],
    flipped_slots: tuple[str, ...], normal_slots: tuple[str, ...],
):
    template = Path(__file__).parents[1] / "padring_template.cfg"
    request = ProjectRequest("A01", "A", quadrant)
    pins = (
        {"name": "vss", "io_type": "ground"},
        {"name": "vdd", "io_type": "power"},
        *(
            {"name": f"sig{i}", "io_type": "input_cmos"}
            for i in range(10)
        ),
    )
    placement = SimpleNamespace(
        artifacts=SimpleNamespace(request=request, pins=pins),
        transformed_slots=slots,
    )
    chip = ChipRequest("demo", _base_chip(tmp_path), 10, (request,))
    cfg, mapping = generate_chip_padring(chip, [placement], template)
    for flipped_slot in flipped_slots:
        flipped = next(pad for pad in mapping["pads"] if pad["slot"] == flipped_slot)
        assert flipped["requested_flip"] is True
        assert flipped["effective_flip"] is True
        assert f"PAD {flipped_slot} {flipped_slot[0]} FLIP {flipped['cell']} ;" in cfg
    for normal_slot in normal_slots:
        normal = next(pad for pad in mapping["pads"] if pad["slot"] == normal_slot)
        assert normal["requested_flip"] is False
        assert normal["effective_flip"] is False
        assert f"PAD {normal_slot} {normal_slot[0]} {normal['cell']} ;" in cfg


def test_padring_flip_validation_records_invariant_bbox(tmp_path: Path):
    lef = tmp_path / "io.lef"
    lef.write_text(
        "MACRO IO\n  ORIGIN 0 0 ;\n  SIZE 84 BY 150 ;\nEND IO\n",
        encoding="utf-8",
    )
    output_def = tmp_path / "ring.def"
    output_def.write_text(
        "VERSION 5.8 ;\nDESIGN ring ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 1200000 1200000 ) ;\nCOMPONENTS 1 ;\n"
        "- N22 IO + PLACED ( 528000 1050000 ) FS ;\n"
        "END COMPONENTS\nEND DESIGN\n",
        encoding="utf-8",
    )
    mapping = {
        "pads": [{
            "slot": "N22", "cell": "IO", "team_code": "A01", "quadrant": "NE",
            "template_flip": False, "requested_flip": True, "effective_flip": True,
        }]
    }
    records = validate_padring_cell_orientations(output_def, mapping, [lef])
    assert records[0]["def_orientation"] == "FS"
    assert records[0]["placement_shift_dbu"] == [0, 0]
    assert records[0]["pre_flip_bbox_dbu"] == records[0]["post_flip_bbox_dbu"]

    output_def.write_text(
        output_def.read_text(encoding="utf-8").replace(" FS ;", " S ;"), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="does not match expected FS"):
        validate_padring_cell_orientations(output_def, mapping, [lef])


def test_top_verilog_separates_input_pad_and_core_net(tmp_path: Path):
    request = ProjectRequest("A01", "A", "NW")
    artifacts = SimpleNamespace(
        request=request,
        pins=(
            {"name": "RST", "io_type": "input_cmos"},
            {"name": "VDD", "io_type": "power"},
        ),
        interface={
            "pins": [
                {"physical_pad_slot": "W12", "project_pin": "RST", "cell_terminal": "Y"},
                {"physical_pad_slot": "W13", "project_pin": "VDD", "cell_terminal": "DVDD"},
            ]
        },
        interface_path=tmp_path / "interface.yaml",
    )
    placement = SimpleNamespace(
        artifacts=artifacts, integrated_top="A01_user_top",
        transformed_slots=("W12", "W13"),
    )
    chip = ChipRequest("demo", _base_chip(tmp_path), 10, (request,))
    output = tmp_path / "demo.v"
    ring_verilog = tmp_path / "demo_padring.v"
    ring_verilog.write_text(
        "module demo_padring;\n  inout FLOAT_DVSS_1;\n  inout FLOAT_DVSS_2;\nendmodule\n",
        encoding="utf-8",
    )
    write_top_verilog(output, chip, [placement], ring_verilog)
    text = output.read_text(encoding="utf-8")
    assert ".W12(A01_RST)" in text
    assert ".W12_Y(A01_RST__CORE)" in text
    assert ".RST(A01_RST__CORE)" in text
    assert ".W13(A01_VDD)" in text
    assert "W13_DVDD" not in text
    assert "wire FLOAT_DVSS_1;" in text
    assert "wire FLOAT_DVSS_2;" in text
    assert ".FLOAT_DVSS_1(FLOAT_DVSS_1)" in text
    assert ".FLOAT_DVSS_2(FLOAT_DVSS_2)" in text


def test_top_verilog_groups_indexed_pad_names_as_buses(tmp_path: Path):
    request = ProjectRequest("A09", "A", "NW")
    pins = tuple(
        {"name": name, "io_type": "bidirectional"}
        for name in (
            "qspi_csn[0]", "qspi_csn[1]",
            "qspi_io[0]", "qspi_io[1]", "qspi_io[2]", "qspi_io[3]",
        )
    )
    artifacts = SimpleNamespace(
        request=request,
        pins=pins,
        interface={"pins": []},
        interface_path=tmp_path / "interface.yaml",
    )
    placement = SimpleNamespace(
        artifacts=artifacts,
        integrated_top="A09_user_top",
        transformed_slots=("W12", "W13", "W14", "W15", "W16", "W17"),
    )
    chip = ChipRequest("demo", _base_chip(tmp_path), 10, (request,))
    output = tmp_path / "demo.v"

    write_top_verilog(output, chip, [placement])

    text = output.read_text(encoding="utf-8")
    assert "    A09_qspi_csn," in text
    assert "    A09_qspi_io\n" in text
    assert "inout [1:0] A09_qspi_csn;" in text
    assert "inout [3:0] A09_qspi_io;" in text
    assert "inout A09_qspi_csn[0];" not in text
    assert ".W12(A09_qspi_csn[0])" in text
    assert ".W17(A09_qspi_io[3])" in text


def test_integrated_component_lef_defines_padring_and_project_macros(tmp_path: Path):
    request = ProjectRequest("A01", "A", "NW")
    placement = SimpleNamespace(
        artifacts=SimpleNamespace(request=request),
        integrated_top="A01_user_top",
    )
    chip = ChipRequest("demo", _base_chip(tmp_path), 10, (request,))
    output = tmp_path / "demo_components.lef"

    write_integrated_component_lef(output, chip, [placement])

    text = output.read_text(encoding="utf-8")
    assert "MACRO demo_padring" in text
    assert "SIZE 2935 BY 2935 ;" in text
    assert "MACRO A01_user_top" in text
    assert "SIZE 1110 BY 1110 ;" in text
    assert text.endswith("END LIBRARY\n")


def test_logo_manifest_uses_yaml_suffix(tmp_path):
    from chipathon2026_integration.fullchip_cli import _logo_manifest
    library = tmp_path / 'logos.gds'
    library.write_bytes(b'placeholder')
    data = _logo_manifest(Path('SSCS_2026_13.yaml'), library)
    assert data['placements'] == [
        {'cell': 'IEEE_LOGO', 'x_um': 25, 'y_um': 25},
        {'cell': 'ORI_LOGO', 'x_um': 25, 'y_um': 2810},
        {'cell': 'SSCS_LOGO', 'x_um': 2810, 'y_um': 25},
        {'cell': 'ID_2613', 'x_um': 2810, 'y_um': 2810},
        {'cell': 'CHIPATHON_EXTRA', 'x_um': 30, 'y_um': 250}]
    with pytest.raises(ConfigError, match='filename must end in two digits'):
        _logo_manifest(Path('chip.yaml'), library)


def test_logo_hierarchy_and_positions_with_klayout(tmp_path):
    import json
    import shutil
    import subprocess
    from chipathon2026_integration.fullchip_cli import _logo_manifest
    from chipathon2026_integration.paths import SYSTEM_ROOT, REPOSITORY_ROOT
    klayout = shutil.which('klayout')
    if not klayout:
        pytest.skip('KLayout is required for real GDS hierarchy verification')
    library = REPOSITORY_ROOT / 'art/CHIPATHON_2026_LOGOS.gds'
    specification = _logo_manifest(Path('SSCS_2026_01.yaml'), library)
    helper = SYSTEM_ROOT / 'scripts/fullchip_gds.py'
    result = tmp_path / 'logos.gds'
    script = tmp_path / 'verify.py'
    script.write_text(f'''
import pya, json
from pathlib import Path
exec(compile(Path({str(helper)!r}).read_text().split("\\nmode_value =")[0], {str(helper)!r}, 'exec'))
layout = pya.Layout()
layout.dbu = 0.001
public = layout.create_cell('SSCS_2026_01')
lvs = layout.create_cell('SSCS_2026_01_lvs')
lvs.shapes(layout.layer(1, 0)).insert(pya.Box(0, 0, 1000, 1000))
public.insert(pya.CellInstArray(lvs.cell_index(), pya.Trans()))
spec = json.loads({json.dumps(specification)!r})
add_logos(layout, lvs, spec)
layout.write({str(result)!r})
check = pya.Layout()
check.read({str(result)!r})
assert [cell.name for cell in check.top_cells()] == ['SSCS_2026_01']
public = check.cell('SSCS_2026_01')
assert [check.cell(item.cell_index).name for item in public.each_inst()] == ['SSCS_2026_01_lvs']
children = {{check.cell(item.cell_index).name: item for item in check.cell('SSCS_2026_01_lvs').each_inst()}}
assert set(children) == {{'IEEE_LOGO', 'ORI_LOGO', 'SSCS_LOGO', 'ID_2601', 'CHIPATHON_EXTRA'}}
for placement in spec['placements']:
    item = children[placement['cell']]
    assert item.trans.disp.x == placement['x_um'] * 1000
    assert item.trans.disp.y == placement['y_um'] * 1000
    assert not check.cell(placement['cell']).is_empty()
assert check.cell('SSCS_2026_01_lvs').bbox().right > 2810000
assert check.cell('SSCS_2026_01_lvs').bbox().top > 2810000
assert len(list(check.each_cell())) == len({{cell.name for cell in check.each_cell()}})
validate_final_gds({str(result)!r}, 'SSCS_2026_01')
try:
    bad = dict(spec)
    bad['placements'] = [{{'cell':'ID_2612','x_um':2810,'y_um':2810}}]
    add_logos(check, check.cell('SSCS_2026_01_lvs'), bad)
except RuntimeError as error:
    assert 'missing required cell ID_2612' in str(error)
else:
    raise AssertionError('missing ID logo was silently accepted')
''')
    completed = subprocess.run([klayout, '-b', '-r', str(script)], capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_fullchip_dummy_nmos_uses_existing_primary_ground(tmp_path, monkeypatch):
    from chipathon2026_integration import padring_outputs as outputs
    from chipathon2026_integration.constants import ALL_PHYSICAL_SLOTS, GROUND_CELL
    from types import SimpleNamespace
    groups = [{'W01'}, set(ALL_PHYSICAL_SLOTS) - {'W01'}]
    graph = {slot: group - {slot} for group in groups for slot in group}
    design = SimpleNamespace(name='chip_padring', components={
        slot: SimpleNamespace(macro=GROUND_CELL) for slot in ('W01', 'N01')})
    monkeypatch.setattr(outputs, 'load_mapping', lambda _: {'pads': [
        {'slot': 'W01', 'cell': GROUND_CELL}, {'slot': 'N01', 'cell': GROUND_CELL}]})
    monkeypatch.setattr(outputs, '_canonical_pins', lambda *args: (design, []))
    monkeypatch.setattr(outputs, '_supply_topology', lambda _: (graph, groups))
    monkeypatch.setattr(outputs, 'parse_lef_files', lambda _: {})
    path = tmp_path / 'padring.v'
    outputs.write_canonical_verilog(path, tmp_path / 'ring.def', tmp_path / 'map.yaml',
                                    tmp_path / 'ring.cfg', [], add_dummy_nmos=True)
    text = path.read_text()
    assert text.count('wire VSS;') == 1
    assert text.count('assign VSS = W01;') == 1
    assert 'assign N01 = W01;' in text
    assert text.count('CHIPATHON_EXTRA dummy_1 (.VSS(VSS));') == 1
    outputs.write_canonical_verilog(path, tmp_path / 'ring.def', tmp_path / 'map.yaml',
                                    tmp_path / 'ring.cfg', [])
    assert 'CHIPATHON_EXTRA' not in path.read_text()
    assert 'wire VSS;' not in path.read_text()


@pytest.mark.parametrize('io_type', ['input_cmos', 'input_schmitt', 'bidirectional'])
def test_top_verilog_places_core_qualifier_before_bus_indices(tmp_path, io_type):
    from chipathon2026_integration.virtual_def import BLOCK_VARIANTS
    request = ProjectRequest('A54', 'A', 'NW')
    slots = BLOCK_VARIANTS['A'].slots[:8]
    artifacts = SimpleNamespace(
        request=request,
        pins=tuple({'name': f'cmd_data[{index}]', 'io_type': io_type} for index in range(8)),
        interface={'pins': [{'physical_pad_slot': slot, 'project_pin': f'cmd_data[{index}]',
                             'cell_terminal': 'A' if io_type == 'bidirectional' else 'Y'} for index, slot in enumerate(slots)]},
        interface_path=tmp_path / 'interface.yaml')
    placement = SimpleNamespace(artifacts=artifacts, integrated_top='A54_user_top', transformed_slots=slots)
    chip = ChipRequest('demo', _base_chip(tmp_path), 10, (request,))
    output = tmp_path / 'demo.v'
    write_top_verilog(output, chip, [placement])
    text = output.read_text()
    assert 'wire [7:0] A54_cmd_data__CORE;' in text
    assert 'inout [7:0] A54_cmd_data;' in text
    assert '.cmd_data(A54_cmd_data__CORE)' in text
    for index, slot in enumerate(slots):
        assert f'.{slot}(A54_cmd_data[{index}])' in text
        terminal = 'A' if io_type == 'bidirectional' else 'Y'
        assert f'.{slot}_{terminal}(A54_cmd_data__CORE[{index}])' in text
        assert f'A54_cmd_data[{index}]__CORE' not in text


def test_gds_cell_name_sanitization_preserves_hierarchy_and_allowed_symbols(tmp_path):
    import shutil
    import subprocess
    from chipathon2026_integration.paths import SYSTEM_ROOT
    klayout = shutil.which('klayout')
    if not klayout:
        pytest.skip('KLayout is required for GDS name verification')
    helper = SYSTEM_ROOT / 'scripts/fullchip_gds.py'
    script = tmp_path / 'names.py'
    output = tmp_path / 'safe.gds'
    script.write_text(f'''
import pya
from pathlib import Path
exec(compile(Path({str(helper)!r}).read_text().split("\\nmode_value =")[0], {str(helper)!r}, 'exec'))
def build(reverse=False):
    layout=pya.Layout()
    top=layout.create_cell('A49_top')
    names=['gf180mcu.cap_mim(L=10.000,W=15.000)', 'bad name', 'bad-name',
           'A49__bad_name', 'TEXT$12', 'width=10', '123leaf']
    for name in reversed(names) if reverse else names:
        cell=layout.create_cell(name)
        cell.shapes(layout.layer(81,0)).insert(pya.Box(0,0,10,10))
        top.insert(pya.CellInstArray(cell.cell_index(),pya.Trans(100,200)))
    before=pya.Region(top.begin_shapes_rec(layout.layer(81,0)))
    mapping=namespace_source_cells(layout,top,'A49')
    after=pya.Region(top.begin_shapes_rec(layout.layer(81,0)))
    assert (before ^ after).is_empty()
    assert len(list(top.each_inst())) == len(names)
    require_safe_cell_names(layout)
    require_unique_cell_names(layout,'sanitization')
    return layout, {{entry['source_name']:entry['destination_name'] for entry in mapping}}
layout,mapping=build()
assert mapping['gf180mcu.cap_mim(L=10.000,W=15.000)'] == 'A49__gf180mcu_cap_mim_L=10_000_W=15_000_'
assert mapping['TEXT$12'] == 'A49__TEXT$12'
assert mapping['width=10'] == 'A49__width=10'
assert mapping['A49__bad_name'] == 'A49__bad_name'
assert len(set(mapping.values())) == len(mapping)
assert mapping == build(True)[1], 'collision handling must not depend on source cell order'
assert sanitize_cell_names(layout) == [], 'sanitization must be idempotent'
layout.write({str(output)!r})
check=pya.Layout()
check.read({str(output)!r})
require_safe_cell_names(check)
assert [cell.name for cell in check.top_cells()] == ['A49_top']
assert len(list(check.cell('A49_top').each_inst())) == 7
''')
    result = subprocess.run([klayout, '-b', '-r', str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
