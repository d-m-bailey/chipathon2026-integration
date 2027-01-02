import json
import os
from pathlib import Path

import pytest

from chipathon2026_integration.errors import ConfigError
from chipathon2026_integration.fullchip_lvs import (
    RepositoryFileNotFound,
    RepositoryRevision,
    _normalize_legacy_lvs_devices,
    _repair_extracted_top_netlist,
    _recreate_data_root,
    _spice_ports,
    _top_merge_short_groups,
    _write_wrapper,
    download_projects,
    generate_lvs_configs,
    load_repo_list,
    relative_includes,
    resolve_default_branch,
    resolve_repo_revision,
    run_lvs,
    source_quality_flags,
)
from chipathon2026_integration.fullchip_lvs_cli import (
    _format_elapsed,
    _print_download_summary,
)
from chipathon2026_integration.virtual_def import BLOCK_VARIANTS


def test_spice_top_match_does_not_accept_prefixed_macro_names():
    text = (
        ".subckt E03_macro A B\n"
        ".ends E03_macro\n"
        ".subckt E03 VSS VDD\n"
        ".ends E03\n"
    )

    assert _spice_ports(text, "E03") == ["VSS", "VDD"]


def test_renamed_verilog_wrapper_preserves_ansi_port_interfaces(tmp_path: Path):
    source = tmp_path / "source.v"
    source.write_text(
        "module core(input signed [7:0] data, input enable, "
        "output [3:0] result, inout VSS); endmodule\n",
        encoding="utf-8",
    )

    wrapper = Path(_write_wrapper(tmp_path / "A01_core", "A01_core", "core", [source]))
    text = wrapper.read_text(encoding="utf-8")

    assert "input signed [7:0] data;" in text
    assert "input enable;" in text
    assert "output [3:0] result;" in text
    assert "inout VSS;" in text
    assert ".data(data)" in text
    assert "module A01_core (\n  data,\n  enable,\n  result,\n  VSS\n);" in text
    assert "wrapped_project (\n    .data(data),\n    .enable(enable),\n    .result(result),\n    .VSS(VSS)\n  );" in text
    assert "inout data" not in text


def test_renamed_verilog_wrapper_preserves_nonansi_port_interfaces(tmp_path: Path):
    source = tmp_path / "source.v"
    source.write_text(
        "module core(data, result, VDD);\n"
        "  input [15:0] data;\n"
        "  output signed [1:0] result;\n"
        "  inout VDD;\n"
        "endmodule\n",
        encoding="utf-8",
    )

    wrapper = Path(_write_wrapper(tmp_path / "A01_core", "A01_core", "core", [source]))
    text = wrapper.read_text(encoding="utf-8")

    assert "input [15:0] data;" in text
    assert "output signed [1:0] result;" in text
    assert "inout VDD;" in text


def test_repairs_missing_extracted_top_ports_reentrantly(tmp_path: Path):
    top = "SSCS_2026_01_lvs"
    ext = tmp_path / "ext"
    ext.mkdir()
    extraction = ext / f"{top}.ext"
    netlist = ext / f"{top}.layout.spice"
    extraction.write_text("port records\n", encoding="utf-8")
    netlist.write_text(
        f".subckt {top} A40_VSS B18_VSS\n"
        "R0 A40_VSS B18_VSS 0.000000\n"
        f".ends {top}\n",
        encoding="utf-8",
    )
    extraction_time = extraction.stat().st_mtime_ns
    os.utime(netlist, ns=(extraction_time + 1_000_000, extraction_time + 1_000_000))
    output = (
        "Merge shorts: shorts between ports that do not appear in the extraction report.\n"
        f"{top}\n"
        ' "A09_VSS" "A40_VSS" "A09_VSS" "A40_VSS" '
        '"A30_VSS" "B18_VSS" "A30_VSS" "B18_VSS"\n\n'
    )
    groups = _top_merge_short_groups(output, top)
    assert groups == [["A09_VSS", "A40_VSS", "A30_VSS", "B18_VSS"]]

    first = _repair_extracted_top_netlist(ext, top, groups)
    first_text = netlist.read_text(encoding="utf-8")
    assert first["backup_action"] == "backed_up"
    assert "+ A09_VSS A30_VSS" in first_text
    assert "R1 A09_VSS A40_VSS 0.000000" in first_text
    assert "R2 A30_VSS A40_VSS 0.000000" in first_text
    assert first_text.index("R2 A30_VSS") < first_text.index(f".ends {top}")

    second = _repair_extracted_top_netlist(ext, top, groups)
    assert second["backup_action"] == "restored"
    assert netlist.read_text(encoding="utf-8") == first_text

    # A genuinely new extraction is newer than the pristine backup and must
    # replace it before the repair is applied again.
    pristine_new = (
        f".subckt {top} A40_VSS B18_VSS NEW_PORT\n"
        "R0 A40_VSS B18_VSS 0.000000\n"
        f".ends {top}\n"
    )
    netlist.write_text(pristine_new, encoding="utf-8")
    future = (ext / f"{top}.org.layout.spice").stat().st_mtime_ns + 1_000_000
    os.utime(extraction, ns=(future, future))
    third = _repair_extracted_top_netlist(ext, top, groups)
    assert third["backup_action"] == "backed_up"
    assert "NEW_PORT" in (ext / f"{top}.org.layout.spice").read_text(encoding="utf-8")


def test_run_lvs_extracts_repairs_then_compares_without_extraction(tmp_path: Path, monkeypatch):
    top = "demo_lvs"
    layout = tmp_path / "demo.gds"
    layout.write_bytes(b"gds")
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"TOP_LAYOUT": top, "LAYOUT_FILE": str(layout)}), encoding="utf-8"
    )
    lvs_root = tmp_path / "extra_be_checks"
    work = tmp_path / "work"
    work.mkdir()
    (work / "layout.cells").write_text("stale_cell\n", encoding="utf-8")
    calls = []

    class Result:
        def __init__(self, returncode=0, stdout="", stderr=""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def fake_run(command, **kwargs):
        calls.append((command, kwargs.get("env", {})))
        executable = Path(command[0]).name
        if executable == "run_extract":
            ext = work / "ext"
            ext.mkdir(parents=True)
            extraction = ext / f"{top}.ext"
            netlist = ext / f"{top}.layout.spice"
            extraction.write_text("ports\n", encoding="utf-8")
            netlist.write_text(
                f".subckt {top} KEEP\n.ends {top}\n", encoding="utf-8"
            )
            stamp = extraction.stat().st_mtime_ns
            os.utime(netlist, ns=(stamp + 1_000_000, stamp + 1_000_000))
        if executable == "check_extraction":
            return Result(stdout=f'{top}\n "MISSING" "KEEP"\n\n')
        return Result()

    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.subprocess.run", fake_run)
    status = run_lvs(
        config, lvs_root, work, tmp_path / "logs", tmp_path / "signoff",
        tmp_path / "pdks", "gf180mcuD",
    )

    assert status == 0
    assert not (work / "layout.cells").exists()
    commands = [command for command, _env in calls]
    assert [Path(command[0]).name for command in commands] == [
        "set_lvs_env.py", "run_extract", "check_extraction", "run_full_lvs",
    ]
    assert commands[-1][1:] == ["--noextract", str(config.resolve())]
    extract_env = calls[1][1]
    assert extract_env["EXT_DIR"] == str((work / "ext").resolve())
    assert extract_env["CIFIN_STYLE"] == ""
    assert extract_env["EXTRACT_STYLE"] == ""
    repaired = (work / "ext" / f"{top}.layout.spice").read_text(encoding="utf-8")
    assert "+ MISSING" in repaired
    assert "R0 MISSING KEEP 0.000000" in repaired


def test_run_lvs_reuses_complete_extraction_newer_than_layout(tmp_path: Path, monkeypatch):
    top = "demo_lvs"
    layout = tmp_path / "demo.gds"
    layout.write_bytes(b"gds")
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"TOP_LAYOUT": top, "LAYOUT_FILE": str(layout)}), encoding="utf-8"
    )
    lvs_root = tmp_path / "extra_be_checks"
    work = tmp_path / "work"
    ext = work / "ext"
    ext.mkdir(parents=True)
    (ext / f"{top}.ext").write_text("ports\n", encoding="utf-8")
    netlist = ext / f"{top}.layout.spice"
    netlist.write_text(f".subckt {top} KEEP\n.ends {top}\n", encoding="utf-8")
    fresh = layout.stat().st_mtime_ns + 1_000_000
    os.utime(netlist, ns=(fresh, fresh))
    commands = []

    class Result:
        returncode = 0
        stderr = ""
        def __init__(self, stdout=""):
            self.stdout = stdout

    def fake_run(command, **_kwargs):
        commands.append(command)
        return Result()

    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.subprocess.run", fake_run)
    status = run_lvs(
        config, lvs_root, work, tmp_path / "logs", tmp_path / "signoff",
        tmp_path / "pdks", "gf180mcuD",
    )

    assert status == 0
    assert [Path(command[0]).name for command in commands] == [
        "set_lvs_env.py", "check_extraction", "run_full_lvs",
    ]


def _write_inputs(tmp_path: Path, *, conflict: bool = False):
    base = tmp_path / "base.yaml"
    variants = "".join(
        f"  {code}:\n    origin_um: [{variant.origin[0]}, {variant.origin[1]}]\n"
        f"    size_um: [{variant.width}, {variant.height}]\n"
        for code, variant in BLOCK_VARIANTS.items()
    )
    base.write_text(
        "schema_version: 1\nchip:\n  name: base\n  diearea_um: [0, 0, 2935, 2935]\n"
        "io_cells:\n  input_cmos: in\n  input_schmitt: ins\n  bidirectional: bi\n"
        "  bidirectional_24ma: bi24\n  analog: ana\n  power: vdd\n  ground: vss\n"
        "block_variants:\n" + variants,
        encoding="utf-8",
    )
    integration = tmp_path / "integration.yaml"
    integration.write_text(
        "schema_version: 2\nbase_chip: base.yaml\nchip:\n  name: demo\n"
        "  minimum_project_gap_um: 10\nprojects:\n"
        "  - team: A01\n    variant: A\n    quadrant: NW\n"
        "  - team: B02\n    variant: A\n    quadrant: SE\n",
        encoding="utf-8",
    )
    data, integrated, output = tmp_path / "data", tmp_path / "integrated", tmp_path / "lvs"
    integrated.mkdir()
    projects = []
    for team, source_top in (("A01", "core"), ("B02", "B02_core")):
        source = data / team / "verilog" / "top.v"
        source.parent.mkdir(parents=True)
        extra = "module shared(input a); endmodule\n" if conflict else ""
        source.write_text(f"module {source_top}(input a); endmodule\n{extra}", encoding="utf-8")
        project_gds = data / team / "gds" / f"{source_top}.gds"
        project_gds.parent.mkdir()
        project_gds.write_bytes(b"project-gds")
        if team == "B02":
            relative_gds = (
                data / team / "designs/libs/core_analog" / source_top
                / f"{source_top}.gds"
            )
            relative_gds.parent.mkdir(parents=True)
            relative_gds.write_bytes(b"project-gds")
        (data / team / "info.yaml").write_text(
            "project:\n  lvs_config: remote/config/lvs_config.json\n", encoding="utf-8"
        )
        config = data / team / "remote/config/lvs_config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({
            "STD_CELL_LIBRARY": "gf180mcu_fd_sc_mcu7t5v0",
            "TOP_SOURCE": source_top,
            "TOP_LAYOUT": source_top,
            "LAYOUT_FILE": (
                f"./gds/{source_top}.gds" if team == "A01"
                else f"designs/libs/core_analog/{source_top}/{source_top}.gds"
            ),
            "LVS_VERILOG_FILES": ["$UPRJ_ROOT/verilog/top.v"],
            "LVS_SPICE_FILES": [""],
            "LVS_NOFLATTEN": ["gf180mcu_fd_ip_sram__sram256x8m8wm1"],
            "EXTRACT_FLATGLOB": ["macro*", "*global_macro*", f"{team}__ready*"],
            "EXTRACT_CREATE_SUBCUT": ["created", "*global_created*"],
            "EXTRACT_ABSTRACT": ["abstract", "*global_abstract*"],
            "LVS_FLATTEN": ["flattened", "*global_flattened*"],
            "NETGEN_SETUP": "$UPRJ_ROOT/lvs/setup.tcl",
            "CUSTOM_BOOLEAN": False,
            "EMPTY_SETTING": "",
        }), encoding="utf-8")
        projects.append({"team": team, "source_top": source_top,
                         "integrated_top": source_top if source_top.startswith(team) else f"{team}_{source_top}"})
    (integrated / "demo_placement_manifest.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")
    (integrated / "demo.gds").write_bytes(b"gds")
    (integrated / "demo.v").write_text("module demo; endmodule\n", encoding="utf-8")
    (integrated / "demo_padring.v").write_text("module demo_padring; endmodule\n", encoding="utf-8")
    lvs_root = tmp_path / "extra_be_checks"
    io = lvs_root / "tech/gf180mcuD/lvs_config.chipathon_io.json"
    io.parent.mkdir(parents=True)
    io.write_text("{}\n", encoding="utf-8")
    return integration, data, integrated, output, lvs_root


def test_repo_list_is_case_insensitive_and_rejects_duplicates(tmp_path: Path):
    path = tmp_path / "repo.list"
    path.write_text("A01 owner/one\na01 owner/two\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="duplicate team"):
        load_repo_list(path)


def test_relative_netlist_includes_are_rejected():
    assert relative_includes(b'.include "models/local.spice"\n`include "rtl/defs.vh"\n') == [
        "models/local.spice", "rtl/defs.vh"
    ]
    assert relative_includes(b'.include "$PDK_ROOT/models.spice"\n`include "/abs/defs.vh"\n') == []


def test_source_quality_flags_extracted_spice_from_first_line_only():
    flags = source_quality_flags(
        b"* NGSPICE file created from layout/top.ext - technology: gf180mcuD\n"
        b".subckt top a b\n.ends top\n",
        spice=True,
    )
    assert [flag["code"] for flag in flags] == ["layout_extracted_spice"]
    assert source_quality_flags(
        b"* ordinary source netlist\n* created from stale.ext\n", spice=True
    ) == []


def test_source_quality_flags_behavioral_verilog_but_allows_net_aliases():
    structural = (
        b"module top(input a, output y);\n"
        b"assign y = a;\nassign bus[0] = other[2];\n"
        b"// always @(a) should not count\nendmodule\n"
    )
    assert source_quality_flags(structural, spice=False) == []

    behavioral = (
        b"module top(input a, b, output y);\n"
        b"assign y = a & b;\nalways @(*) q = a;\nendmodule\n"
    )
    assert {flag["code"] for flag in source_quality_flags(behavioral, spice=False)} == {
        "verilog_always", "verilog_nontrivial_assign",
    }


def test_source_quality_flags_unpowered_standard_cells():
    source = (
        b"module top(input A, output Y, inout VDD, VSS);\n"
        b"gf180mcu_fd_sc_mcu7t5v0__inv_1 powered "
        b"(.I(A), .ZN(Y), .VDD(VDD), .VSS(VSS));\n"
        b"gf180mcu_fd_sc_mcu7t5v0__buf_1 missing_vss "
        b"(.I(A), .Z(Y), .VDD(VDD));\n"
        b"gf180mcu_fd_sc_mcu7t5v0__and2_1 positional "
        b"(A, A, Y, VDD, VSS);\n"
        b"unrelated__cell ignored (.A(A));\n"
        b"endmodule\n"
    )

    flags = source_quality_flags(
        source, spice=False,
        standard_cell_library="gf180mcu_fd_sc_mcu7t5v0",
    )

    assert [flag["code"] for flag in flags] == [
        "verilog_unpowered_standard_cell",
        "verilog_unpowered_standard_cell",
    ]
    assert "missing_vss" in flags[0]["message"]
    assert "no explicit VSS port connection" in flags[0]["message"]
    assert "positional" in flags[1]["message"]
    assert "VDD and VSS" in flags[1]["message"]


def test_normalizes_legacy_ppolyf_u_resistors_in_every_subcircuit():
    source = (
        ".subckt secondary_esd VDD to_gate ASIG5V VSS\n"
        "R1 to_gate ASIG5V VSS ppolyf_u W=40e-6 L=10e-6 m=1\n"
        "R2 a b BULK ppolyf_u w=2u l=3u\n"
        ".ends secondary_esd\n"
        ".subckt unrelated a b VSS\n"
        "R1 a b VSS ppolyf_u W=1u L=2u\n"
        "R3 a b BULK ppolyf_u m=4\n"
        ".ends unrelated\n"
    )

    normalized, updates = _normalize_legacy_lvs_devices(source)

    assert updates["ppolyf_u"] == {
        "instances_changed": 4,
        "subcircuits_updated": ["secondary_esd", "unrelated"],
    }
    assert "XR1 to_gate ASIG5V VSS ppolyf_u r_width=40e-6 r_length=10e-6 m=1" in normalized
    assert "XR2 a b BULK ppolyf_u r_width=2u r_length=3u" in normalized
    assert "XR1 a b VSS ppolyf_u r_width=1u r_length=2u" in normalized
    assert "XR3 a b BULK ppolyf_u m=4" in normalized


def test_normalizes_legacy_cap_nmos_in_every_subcircuit():
    source = (
        ".subckt first VDD VSS\n"
        "C1 VDD VSS cap_nmos_03v3_b W=19.15094e-6 L=20e-6 m=53\n"
        ".ends first\n"
        ".subckt second a b\n"
        "C9 a b cap_nmos_03v3_b l=3u w=4u nf=2\n"
        ".ends second\n"
        ".subckt untouched a b\n"
        "C2 a b another_model W=1u L=2u\n"
        ".ends untouched\n"
    )

    normalized, updates = _normalize_legacy_lvs_devices(source)

    assert updates["cap_nmos_03v3_b"] == {
        "instances_changed": 2,
        "subcircuits_updated": ["first", "second"],
    }
    assert "XC1 VDD VSS cap_nmos_03v3_b c_width=19.15094e-6 c_length=20e-6 m=53" in normalized
    assert "XC9 a b cap_nmos_03v3_b c_length=3u c_width=4u nf=2" in normalized
    assert "C2 a b another_model W=1u L=2u" in normalized


def test_normalizes_legacy_mim_capacitors_and_m_prefixed_instances():
    source = (
        ".subckt analog VDD VSS in out\n"
        "C322 VSS VSS cap_mim_2f0fF W=5e-6 L=5e-6 M=1\n"
        "M1 out in VSS VSS nfet_03v3 W=1u L=0.28u\n"
        "  m_lower out in VSS VSS nfet_03v3 w=2u l=0.28u\n"
        ".model MTEST NMOS\n"
        "* M2 is a comment, not an instance\n"
        ".ends analog\n"
    )

    normalized, updates = _normalize_legacy_lvs_devices(source)

    assert updates["cap_mim_2f0fF"] == {
        "instances_changed": 1,
        "subcircuits_updated": ["analog"],
    }
    assert updates["mosfet_instances"] == {
        "instances_changed": 2,
        "subcircuits_updated": ["analog"],
    }
    assert (
        "XC322 VSS VSS cap_mim_2f0fF c_width=5e-6 c_length=5e-6 M=1"
        in normalized
    )
    assert "XM1 out in VSS VSS nfet_03v3 W=1u L=0.28u" in normalized
    assert "  Xm_lower out in VSS VSS nfet_03v3 w=2u l=0.28u" in normalized
    assert ".model MTEST NMOS" in normalized
    assert "* M2 is a comment, not an instance" in normalized


def test_lvs_config_uses_generated_normalized_secondary_io_source(
    tmp_path: Path, capsys,
):
    integration, data, integrated, output, lvs_root = _write_inputs(tmp_path)
    source = data / "A01/spice/io.spice"
    source.parent.mkdir()
    source.write_text(
        ".subckt secondary_esd VDD to_gate ASIG5V VSS\n"
        "R1 to_gate ASIG5V VSS ppolyf_u W=40e-6 L=10e-6 m=1\n"
        ".ends secondary_esd\n"
        ".subckt decap VDD VSS\n"
        "C1 VDD VSS cap_nmos_03v3_b W=19u L=20u m=53\n"
        ".ends decap\n",
        encoding="utf-8",
    )
    config_path = data / "A01/remote/config/lvs_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["LVS_SPICE_FILES"] = ["$UPRJ_ROOT/spice/io.spice"]
    config_path.write_text(json.dumps(config), encoding="utf-8")

    manifest = generate_lvs_configs(
        integration, data, integrated, output, lvs_root, tmp_path / "pdks", "gf180mcuD"
    )

    fragment = json.loads((output / "configs/A01_lvs_config.json").read_text())
    assert fragment["LVS_SPICE_FILES"] == [
        "$LVS_BUILD_ROOT/sources/A01/spice/io.spice"
    ]
    generated = output / "sources/A01/spice/io.spice"
    assert "XR1 to_gate ASIG5V VSS ppolyf_u r_width=40e-6 r_length=10e-6 m=1" in generated.read_text()
    assert manifest["source_transformations"][0]["instances_changed"] == 2
    assert manifest["source_transformations"][0]["updates"]["ppolyf_u"] == {
        "instances_changed": 1,
        "subcircuits_updated": ["secondary_esd"],
    }
    assert str(source.resolve()) in manifest["hashes"]
    assert str(generated.resolve()) in manifest["hashes"]
    output_text = capsys.readouterr().out
    assert f"updated ppolyf_u instances in subcircuit secondary_esd in {source}" in output_text
    assert f"-> {generated}" in output_text
    assert "updated cap_nmos_03v3_b instances in subcircuit decap" in output_text


def test_default_branch_uses_git_symbolic_head(monkeypatch):
    class Result:
        stdout = "ref: refs/heads/trunk\tHEAD\nabc123\tHEAD\n"
    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.subprocess.run",
        lambda *args, **kwargs: Result(),
    )
    assert resolve_default_branch("owner/repo") == "trunk"


def test_repo_revision_uses_git_metadata_without_hosting_api(monkeypatch):
    revision = "a" * 40

    class Result:
        def __init__(self, stdout=""):
            self.stdout = stdout

    def fake_run(command, **_kwargs):
        if "rev-parse" in command:
            return Result(revision + "\n")
        if "show" in command:
            return Result("2026-12-03T14:15:16-05:00\n")
        return Result()

    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.subprocess.run", fake_run
    )
    resolved = resolve_repo_revision("owner/repo", "main")

    assert resolved == revision
    assert resolved.commit_date == "2026-12-03T14:15:16-05:00"


def test_download_summary_lists_failures_and_elapsed_time(capsys, tmp_path: Path):
    manifest = {
        "projects": [{"team": "A01"}],
        "failures": [{"team": "A49", "error": "unsupported relative include"}],
    }
    _print_download_summary(manifest, tmp_path / "data", 3661.234)
    output = capsys.readouterr()
    assert "Downloaded 1 projects" in output.out
    assert "Total download wall-clock time: 01:01:01.234" in output.out
    assert "A49: unsupported relative include" in output.err
    assert _format_elapsed(-1) == "00:00:00.000"


def test_generates_hierarchical_configs_and_renamed_top_wrapper(tmp_path: Path):
    integration, data, integrated, output, lvs_root = _write_inputs(tmp_path)
    included = lvs_root / "tech/gf180mcuD/lvs_config.sram.json"
    included.write_text(json.dumps({
        "EXTRACT_FLATGLOB": ["$SRAM_MACRO", "fixed_macro*", "*global_from_include*"],
        "INCLUDE_CONFIGS": ["nested.json"],
        "EXTRACT_ABSTRACT": ["included_abstract"],
        "LVS_IGNORE": ["included_ignore"],
        "INCLUDED_SCALAR": "included_value",
    }), encoding="utf-8")
    (included.parent / "nested.json").write_text(json.dumps({
        "EXTRACT_FLATGLOB": ["$NESTED_MACRO", "*nested_global*"],
        "LVS_FLATTEN": ["nested_flatten"],
    }), encoding="utf-8")
    a01_config_path = data / "A01/remote/config/lvs_config.json"
    a01_config = json.loads(a01_config_path.read_text(encoding="utf-8"))
    a01_config.update({
        "SRAM_MACRO": "sram256*",
        "NESTED_MACRO": "nested_macro*",
        "INCLUDE_CONFIGS": ["$LVS_ROOT/tech/$PDK/lvs_config.sram.json"],
    })
    a01_config_path.write_text(json.dumps(a01_config), encoding="utf-8")
    manifest = generate_lvs_configs(
        integration, data, integrated, output, lvs_root, tmp_path / "pdks", "gf180mcuD"
    )
    chip_top_config = output / "demo_lvs_config.json"
    top = json.loads(chip_top_config.read_text(encoding="utf-8"))
    assert manifest["top_config"] == str(chip_top_config)
    assert not (integrated / "lvs_config.json").exists()
    assert top["INCLUDE_CONFIGS"][0] == "$LVS_ROOT/tech/$PDK/lvs_config.chipathon_io.json"
    assert top["INCLUDE_CONFIGS"][1:] == [
        "$LVS_BUILD_ROOT/configs/A01_lvs_config.json",
        "$LVS_BUILD_ROOT/configs/B02_lvs_config.json",
    ]
    top_keys = list(top)
    assert top_keys.index("INCLUDE_CONFIGS") < top_keys.index("TOP_SOURCE")
    assert top_keys.index("INCLUDE_CONFIGS") < top_keys.index("TOP_LAYOUT")
    assert top_keys.index("INCLUDE_CONFIGS") < top_keys.index("LAYOUT_FILE")
    assert top["TOP_SOURCE"] == "demo"
    assert top["TOP_LAYOUT"] == "demo_lvs"
    assert top["LVS_NOFLATTEN"] == ["A01_core", "B02_core"]
    assert top["LAYOUT_FILE"] == f"{integrated.resolve()}/$TOP_SOURCE.gds"
    assert "A01_ROOT" not in top
    assert "B02_ROOT" not in top
    assert top["LVS_VERILOG_FILES"][-2:] == [
        str((integrated / "demo_padring.v").resolve()),
        f"{integrated.resolve()}/$TOP_SOURCE.v",
    ]
    fragment = json.loads((output / "configs/A01_lvs_config.json").read_text(encoding="utf-8"))
    assert next(iter(fragment)) == "A01_ROOT"
    assert fragment["A01_ROOT"] == str((data / "A01").resolve())
    assert fragment["LVS_VERILOG_FILES"] == ["$A01_ROOT/verilog/top.v"]
    assert fragment["LVS_NOFLATTEN"] == [
        "gf180mcu_fd_ip_sram__sram256x8m8wm1",
        "A01__gf180mcu_fd_ip_sram__sram256x8m8wm1",
    ]
    assert fragment["EXTRACT_FLATGLOB"] == [
        "macro*", "A01__macro*", "*global_macro*",
        "A01__ready*", "A01__A01__ready*",
        "sram256*", "A01__sram256*",
        "fixed_macro*", "A01__fixed_macro*",
        "*global_from_include*",
        "nested_macro*", "A01__nested_macro*",
        "*nested_global*",
    ]
    assert fragment["EXTRACT_CREATE_SUBCUT"] == [
        "created", "A01__created", "*global_created*",
    ]
    assert fragment["EXTRACT_ABSTRACT"] == [
        "abstract", "A01__abstract", "*global_abstract*",
        "included_abstract", "A01__included_abstract",
    ]
    assert fragment["LVS_FLATTEN"] == [
        "flattened", "A01__flattened", "*global_flattened*",
        "nested_flatten", "A01__nested_flatten",
    ]
    assert fragment["LVS_IGNORE"][-1] == "included_ignore"
    assert fragment["INCLUDED_SCALAR"] == "included_value"
    assert "INCLUDE_CONFIGS" not in fragment
    assert top["EXTRACT_FLATGLOB"] == [""]
    assert fragment["STD_CELL_LIBRARY"] == "gf180mcu_fd_sc_mcu7t5v0"
    assert fragment["NETGEN_SETUP"] == "$A01_ROOT/lvs/setup.tcl"
    assert fragment["CUSTOM_BOOLEAN"] is False
    assert "EMPTY_SETTING" not in fragment
    assert fragment["TOP_SOURCE"] == "core"
    assert fragment["TOP_LAYOUT"] == "core"
    assert fragment["LAYOUT_FILE"] == "$A01_ROOT/gds/core.gds"
    b02_fragment = json.loads(
        (output / "configs/B02_lvs_config.json").read_text(encoding="utf-8")
    )
    assert b02_fragment["LAYOUT_FILE"] == (
        "$B02_ROOT/designs/libs/core_analog/B02_core/B02_core.gds"
    )
    wrapper = output / "wrappers/A01.v"
    assert "module A01_core (\n  a\n);" in wrapper.read_text(encoding="utf-8")
    assert len(manifest["wrappers"]) == 1
    environment = manifest["environment"]
    assert "A01_ROOT" not in environment
    assert environment["INTEGRATION_ROOT"] == str(integrated.resolve())
    env_text = (output / "demo_lvs.env").read_text(encoding="utf-8")
    assert "export A01_ROOT=" not in env_text
    assert 'export WORK_ROOT="$HOME/work/demo"' in env_text
    assert 'export LOG_ROOT="$HOME/logs/demo"' in env_text
    assert 'export SIGNOFF_ROOT="$HOME/signoff/demo"' in env_text


def test_renamed_top_wrapper_error_identifies_project(tmp_path: Path):
    integration, data, integrated, output, lvs_root = _write_inputs(tmp_path)
    (data / "A01/verilog/top.v").write_text(
        "module core(a, VDD);\n  input a;\nendmodule\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ConfigError,
        match=r"A01: core: cannot determine Verilog declaration for port\(s\): VDD",
    ):
        generate_lvs_configs(
            integration, data, integrated, output, lvs_root,
            tmp_path / "pdks", "gf180mcuD",
        )


def test_cross_project_nonstandard_definition_conflict_is_fatal(tmp_path: Path):
    integration, data, integrated, output, lvs_root = _write_inputs(tmp_path, conflict=True)
    with pytest.raises(ConfigError, match="shared: A01, B02"):
        generate_lvs_configs(
            integration, data, integrated, output, lvs_root, tmp_path / "pdks", "gf180mcuD"
        )


def test_standard_cell_definition_conflict_is_silent(tmp_path: Path):
    integration, data, integrated, output, lvs_root = _write_inputs(tmp_path)
    for source in data.glob("*/verilog/top.v"):
        source.write_text(source.read_text(encoding="utf-8") +
                          "module gf180mcu_fd_sc_mcu7t5v0__inv_1(input A); endmodule\n",
                          encoding="utf-8")
    generate_lvs_configs(
        integration, data, integrated, output, lvs_root, tmp_path / "pdks", "gf180mcuD"
    )


def test_lvs_generation_rejects_nonempty_spice_files_to_fix(tmp_path: Path):
    integration, data, integrated, output, lvs_root = _write_inputs(tmp_path)
    config_path = data / "A01/remote/config/lvs_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["LVS_SPICE_FILES_TO_FIX"] = ["$UPRJ_ROOT/cdl/fix.spice"]
    config_path.write_text(json.dumps(config), encoding="utf-8")

    with pytest.raises(
        ConfigError, match="LVS_SPICE_FILES_TO_FIX is deprecated and must be empty"
    ):
        generate_lvs_configs(
            integration, data, integrated, output, lvs_root,
            tmp_path / "pdks", "gf180mcuD",
        )


@pytest.mark.parametrize("prefix", ["$UPRJ_ROOT/", "${UPRJ_ROOT}/", "./", ""])
def test_unified_download_preserves_repository_paths_and_replaces_team_trees(tmp_path: Path, monkeypatch, prefix):
    integration, data, _integrated, _output, _lvs_root = _write_inputs(tmp_path)
    (data / "A01/obsolete.txt").write_text("old", encoding="utf-8")
    repo_list = tmp_path / "repo.list"
    repo_list.write_text("A01 owner/a01\nB02 owner/b02\n", encoding="utf-8")
    configs = {
        "owner/a01": {"TOP_LAYOUT": "core", "LAYOUT_FILE": "$UPRJ_ROOT/layout/core.gds",
                      "LVS_VERILOG_FILES": ["$UPRJ_ROOT/netlist/core.v"]},
        "owner/b02": {"TOP_LAYOUT": "B02_core", "LAYOUT_FILE": f"{prefix}layout/B02_core.gds",
                      "LVS_SPICE_FILES": f"{prefix}netlist/B02_core.spice"},
    }

    def fake_get(_session, repo, _ref, path):
        if path == "info.yaml":
            if repo == "owner/a01":
                return (
                    b"project:\n"
                    b"  lvs_config: $UPRJ_ROOT/checks/lvs_config.json\n"
                    b"  export_control: ${UPRJ_ROOT}/docs/export.pdf\n"
                )
            return b"project:\n  lvs_config: ${UPRJ_ROOT}/checks/lvs_config.json\n"
        if path == "checks/lvs_config.json":
            return json.dumps(configs[repo]).encode()
        if path == "netlist/core.v":
            return b"module core(input a, b, output y); assign y = a & b; endmodule\n"
        if path == "netlist/B02_core.spice":
            return b"* SPICE file created from B02_core.ext - technology gf180\n.subckt B02_core a b\n.ends\n"
        return f"downloaded:{repo}:{path}\n".encode()

    class Response:
        def raise_for_status(self):
            return None
        def json(self):
            return {"sha": "a" * 40}

    class Session:
        def __init__(self):
            self.headers = {}
        def get(self, _url, timeout=60):
            return Response()

    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.get_repo_file", fake_get)
    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.resolve_repo_revision",
        lambda _repo, _ref: "a" * 40,
    )
    manifest = download_projects(
        repo_list, data, assume_yes=True, session=Session()
    )
    assert not (data / "A01/obsolete.txt").exists()
    assert (data / "A01/layout/core.gds").is_file()
    assert (data / "A01/netlist/core.v").is_file()
    assert (data / "A01/checks/lvs_config.json").is_file()
    downloaded_config = json.loads((data / "A01/checks/lvs_config.json").read_text())
    assert downloaded_config["LAYOUT_FILE"] == "$UPRJ_ROOT/layout/core.gds"
    assert (data / "A01/checks/lvs_config.json").read_bytes() == json.dumps(
        configs["owner/a01"]
    ).encode()
    assert (data / "export_control/A01_export.pdf").read_bytes() == (
        b"downloaded:owner/a01:docs/export.pdf\n"
    )
    assert (data / "B02/netlist/B02_core.spice").is_file()
    assert (data / "B02/layout/B02_core.gds").is_file()
    assert all(item["revision"] == "a" * 40 for item in manifest["projects"])
    a01 = next(item for item in manifest["projects"] if item["team"] == "A01")
    assert a01["top_layout"] == "core"
    assert a01["export_control"]["repository_path"] == "docs/export.pdf"
    b02 = next(item for item in manifest["projects"] if item["team"] == "B02")
    assert b02["export_control"] is None
    assert [warning["code"] for warning in a01["source_warnings"]] == [
        "verilog_nontrivial_assign"
    ]
    assert [warning["code"] for warning in b02["source_warnings"]] == [
        "layout_extracted_spice"
    ]
    from chipathon2026_integration.fullchip_lvs_cli import write_download_report
    report = tmp_path / "download.report"
    write_download_report(report, manifest)
    report_text = report.read_text(encoding="utf-8")
    assert "WARNING: netlist/core.v: Verilog contains a non-trivial" in report_text
    assert "WARNING: netlist/B02_core.spice: SPICE first line" in report_text


@pytest.mark.parametrize("missing_export", [False, True])
def test_failed_project_preserves_partial_tree_and_export_document(
    tmp_path: Path, monkeypatch, missing_export,
):
    data = tmp_path / "data"
    repo_list = tmp_path / "repo.list"
    repo_list.write_text("A01 owner/a01\n", encoding="utf-8")

    def fake_get(_session, _repo, _ref, path):
        if path == "info.yaml":
            return (
                b"project:\n"
                b"  export_control: docs/export.pdf\n"
                b"  lvs_config: missing.json\n"
            )
        if path == "docs/export.pdf":
            if missing_export:
                raise RepositoryFileNotFound("docs/export.pdf is missing")
            return b"controlled document"
        raise ConfigError(f"{path} is missing")

    class Session:
        def __init__(self):
            self.headers = {}

    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.get_repo_file", fake_get
    )
    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.resolve_repo_revision",
        lambda _repo, _ref: RepositoryRevision(
            "d" * 40, "2026-12-03T14:15:16-05:00"
        ),
    )

    manifest = download_projects(
        repo_list, data, assume_yes=True, session=Session()
    )

    assert manifest["status"] == "partial"
    assert not (data / "A01").exists()
    assert (data / "A01_failed/info.yaml").is_file()
    from chipathon2026_integration.fullchip_lvs_cli import write_download_report
    report = tmp_path / "download.report"
    write_download_report(report, manifest)
    text = report.read_text()
    assert "A01: owner/a01; main commit: 2026-12-03T14:15:16-05:00" in text
    assert "  info.yaml: info.yaml: " in text
    assert "  lvs_config: NOT FOUND: missing.json" in text
    if missing_export:
        assert "  export_control: NOT FOUND: docs/export.pdf" in text
        assert not manifest["failures"][0]["retained_export_control"]
        return
    assert "  export_control: ../export_control/A01_export.pdf: " in text
    assert (data / "export_control/A01_export.pdf").read_bytes() == (
        b"controlled document"
    )
    assert manifest["failures"][0]["failed_path"] == str(data / "A01_failed")
    assert manifest["failures"][0]["retained_export_control"] == [
        str(data / "export_control/A01_export.pdf")
    ]


def test_download_declines_removal_of_existing_data_root(tmp_path: Path):
    data = tmp_path / "data"
    data.mkdir()
    marker = data / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    repo_list = tmp_path / "repo.list"
    repo_list.write_text("A01 owner/a01\n", encoding="utf-8")

    started = []
    with pytest.raises(ConfigError, match="removal declined"):
        download_projects(
            repo_list, data, input_fn=lambda _prompt: "no",
            start_callback=lambda: started.append(True),
        )

    assert marker.read_text(encoding="utf-8") == "keep"
    assert started == []


def test_recreate_data_root_removes_macos_metadata(tmp_path: Path):
    data = tmp_path / "data"
    data.mkdir()
    (data / ".DS_Store").write_bytes(b"finder metadata")
    (data / "A01").mkdir()
    (data / "A01/partial.gds").write_bytes(b"partial")

    _recreate_data_root(data)

    assert data.is_dir()
    assert list(data.iterdir()) == []
    assert list(tmp_path.glob(".data.chipathon-remove-*")) == []


def test_malformed_info_is_reported_purged_and_other_projects_continue(tmp_path: Path, monkeypatch, capsys):
    data = tmp_path / "data"
    (data / "A01").mkdir(parents=True)
    (data / "A01/old.gds").write_bytes(b"stale")
    repo_list = tmp_path / "repo.list"
    repo_list.write_text("A01 owner/bad\nB02 owner/good\n", encoding="utf-8")

    def fake_get(_session, repo, _ref, path):
        if path == "info.yaml":
            return b"project:\n  lvs_config: good.json\n  io_type : analog\n" if repo == "owner/good" else b"project:\n bad: value\n  broken: yaml\n"
        if path == "good.json":
            return json.dumps({
                "TOP_LAYOUT": "good", "LAYOUT_FILE": "$UPRJ_ROOT/gds/good.gds",
                "LVS_VERILOG_FILES": ["$UPRJ_ROOT/netlist/good.v"],
            }).encode()
        return b"downloaded"

    class Session:
        def __init__(self):
            self.headers = {}
        def get(self, _url, timeout=60):
            raise AssertionError("API fallback was not expected")

    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.get_repo_file", fake_get)
    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.resolve_repo_revision",
        lambda _repo, _ref: "b" * 40,
    )
    manifest = download_projects(repo_list, data, assume_yes=True, session=Session())
    output = capsys.readouterr()
    assert "[A01] ERROR: malformed info.yaml" in output.err
    assert "netlist/good.v ->" in output.out
    assert not (data / "A01").exists()
    assert (data / "A01_failed/info.yaml").is_file()
    assert (data / "B02/gds/good.gds").is_file()
    assert manifest["status"] == "partial"
    assert manifest["failures"][0]["team"] == "A01"
    assert manifest["repository_order"] == ["A01", "B02"]


@pytest.mark.parametrize("unsafe", [False, True])
def test_spice_includes_are_downloaded_and_unsafe_paths_fail(
    tmp_path: Path, monkeypatch, capsys, unsafe,
):
    data = tmp_path / "data"
    repo_list = tmp_path / "repo.list"
    repo_list.write_text("A49 owner/bad\nB02 owner/good\n", encoding="utf-8")

    transfers = []

    def fake_get(_session, repo, _ref, path):
        transfers.append((repo, _ref, path))
        if path == "info.yaml":
            return b"project:\n  lvs_config: lvs_config.json\n"
        if path == "lvs_config.json":
            return json.dumps({
                "LAYOUT_FILE": "$UPRJ_ROOT/gds/top.gds",
                "LVS_SPICE_FILES": ["$UPRJ_ROOT/cdl/top.spice"],
            }).encode()
        if path == "cdl/top.spice" and repo == "owner/bad":
            if unsafe:
                return b'.include "../../outside.spice"\n'
            return b'.INCLUDE "child.spice"\n.inc \'../models/device model.spice\'\n'
        if path == "cdl/child.spice":
            return b'.include "top.spice"\n.include "$UPRJ_ROOT/models/shared.spice"\n'
        if path == "models/device model.spice":
            return b'.include "shared.spice"\n'
        return b"downloaded"

    class Session:
        def __init__(self):
            self.headers = {}

    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.get_repo_file", fake_get)
    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.resolve_repo_revision",
        lambda _repo, _ref: "c" * 40,
    )
    manifest = download_projects(repo_list, data, assume_yes=True, session=Session())

    output = capsys.readouterr()
    assert (data / "B02/gds/top.gds").is_file()
    if unsafe:
        assert "unsafe repository-relative include in cdl/top.spice" in output.err
        assert not (data / "A49").exists()
        assert (data / "A49_failed/cdl/top.spice").is_file()
        assert [project["team"] for project in manifest["projects"]] == ["B02"]
        assert manifest["failures"][0]["team"] == "A49"
    else:
        assert not manifest["failures"]
        expected = {"cdl/top.spice", "cdl/child.spice", "models/device model.spice", "models/shared.spice"}
        sources = manifest["projects"][0]["source_files"]
        assert {source["repository_path"] for source in sources} == expected
        for path in expected:
            assert (data / "A49" / path).is_file()
            assert transfers.count(("owner/bad", "c" * 40, path)) == 1


def test_download_rejects_nonempty_spice_files_to_fix(
    tmp_path: Path, monkeypatch,
):
    data = tmp_path / "data"
    repo_list = tmp_path / "repo.list"
    repo_list.write_text("A01 owner/a01\n", encoding="utf-8")

    def fake_get(_session, _repo, _ref, path):
        if path == "info.yaml":
            return b"project:\n  lvs_config: lvs_config.json\n"
        if path == "lvs_config.json":
            return json.dumps({
                "LAYOUT_FILE": "$UPRJ_ROOT/gds/top.gds",
                "LVS_SPICE_FILES_TO_FIX": "$UPRJ_ROOT/cdl/fix.spice",
            }).encode()
        raise AssertionError(f"unexpected download: {path}")

    class Session:
        def __init__(self):
            self.headers = {}

    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.get_repo_file", fake_get
    )
    monkeypatch.setattr(
        "chipathon2026_integration.fullchip_lvs.resolve_repo_revision",
        lambda _repo, _ref: "e" * 40,
    )

    manifest = download_projects(
        repo_list, data, assume_yes=True, session=Session()
    )

    assert manifest["status"] == "partial"
    assert "LVS_SPICE_FILES_TO_FIX is deprecated" in manifest["failures"][0]["error"]
    assert (data / "A01_failed/lvs_config.json").is_file()
    assert not (data / "A01_failed/cdl/fix.spice").exists()


@pytest.mark.parametrize("missing", ["netlist/top.v", "cdl/child.spice", "gds/top.gds"])
def test_download_only_missing_layout_is_fatal(tmp_path, monkeypatch, missing):
    from chipathon2026_integration.fullchip_lvs import Repository, RepositoryFileNotFound, _download_project

    config = {
        "LAYOUT_FILE": "gds/top.gds",
        "LVS_VERILOG_FILES": ["netlist/top.v"],
        "LVS_SPICE_FILES": ["cdl/top.spice"],
    }

    def get_file(_session, _repo, _ref, path):
        if path == missing:
            raise RepositoryFileNotFound(f"{path} not found")
        if path == "info.yaml":
            return b"project:\n  lvs_config: lvs_config.json\n"
        if path == "lvs_config.json":
            return json.dumps(config).encode()
        if path == "cdl/top.spice":
            return b'.include "child.spice"\n'
        return b"data"

    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.get_repo_file", get_file)
    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.resolve_repo_revision", lambda *_: "a" * 40)
    if missing == "gds/top.gds":
        with pytest.raises(RepositoryFileNotFound):
            _download_project(None, Repository("A01", "owner/repo"), tmp_path)
    else:
        result = _download_project(None, Repository("A01", "owner/repo"), tmp_path)
        assert Path(result["layout_file"]["local_path"]).is_file()
        assert missing not in {item["repository_path"] for item in result["source_files"]}


def test_missing_export_document_keeps_successful_project(tmp_path, monkeypatch, capsys):
    from chipathon2026_integration.fullchip_lvs import Repository, _download_project
    from chipathon2026_integration.fullchip_lvs_cli import write_download_report

    def get_file(_session, _repo, _ref, path):
        if path == "info.yaml":
            return b"project:\n  lvs_config: lvs_config.json\n  export_control: docs/export.pdf\n"
        if path == "docs/export.pdf":
            raise RepositoryFileNotFound("document missing")
        if path == "lvs_config.json":
            return b'{"LAYOUT_FILE": "top.gds", "TOP_LAYOUT": "top"}'
        return b"gds"

    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.get_repo_file", get_file)
    monkeypatch.setattr("chipathon2026_integration.fullchip_lvs.resolve_repo_revision", lambda *_: "a" * 40)
    project = _download_project(None, Repository("A01", "owner/repo"), tmp_path)
    assert Path(project["layout_file"]["local_path"]).is_file()
    assert project["export_control"] is None
    assert "WARNING: export_control document not found" in capsys.readouterr().err
    report = tmp_path / "download.report"
    write_download_report(report, {"data_root": str(tmp_path), "projects": [project], "failures": []})
    assert "export_control: NOT FOUND: docs/export.pdf" in report.read_text()
    assert "Successful: 1" in report.read_text()


def test_lvs_setup_always_pulls_before_recording_revision(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chipathon2026_integration import fullchip_lvs as module
    root = tmp_path / 'extra_be_checks'
    (root / '.git').mkdir(parents=True)
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if 'remote.origin.url' in argv:
            value = module.LVS_REPOSITORY
        elif '--show-current' in argv:
            value = module.LVS_BRANCH
        else:
            value = 'updated-sha'
        return SimpleNamespace(stdout=value + '\n')
    monkeypatch.setattr(module.subprocess, 'run', run)
    assert module.ensure_lvs_root(root) == 'updated-sha'
    assert calls[-2] == ['git', '-C', str(root), 'pull', '--ff-only', 'origin', module.LVS_BRANCH]
    assert calls[-1][-2:] == ['rev-parse', 'HEAD']
    module.ensure_lvs_root(root)
    assert sum('pull' in command for command in calls) == 2


@pytest.mark.parametrize('lvs_status,check_status,expected', [(0, 0, 0), (1, 0, 1), (0, 3, 3), (2, 3, 2)])
def test_project_lvs_native_order_without_netlist_repair(tmp_path, monkeypatch, lvs_status, check_status, expected):
    from types import SimpleNamespace
    from chipathon2026_integration import fullchip_lvs as module
    root = tmp_path / 'tools'
    config = tmp_path / 'project.json'
    config.write_text('{"TOP_LAYOUT":"project"}')
    work = tmp_path / 'work'
    (work / 'ext').mkdir(parents=True)
    netlist = work / 'ext/project.layout.spice'
    netlist.write_text('original extraction')
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        code = lvs_status if Path(argv[0]).name == 'run_full_lvs' else check_status if Path(argv[0]).name == 'check_extraction' else 0
        return SimpleNamespace(returncode=code, stdout='', stderr='')
    monkeypatch.setattr(module.subprocess, 'run', run)
    monkeypatch.setattr(module, '_repair_extracted_top_netlist', lambda *args: pytest.fail('project netlist must not be repaired'))
    assert module.run_project_lvs(config, root, work, tmp_path / 'logs', tmp_path / 'signoff', tmp_path / 'pdks', 'gf180mcuD') == expected
    assert calls == [[str(root / 'set_lvs_env.py'), '-c', str(config)],
                     [str(root / 'run_full_lvs'), str(config)],
                     [str(root / 'check_extraction'), str(work / 'ext')]]
    assert netlist.read_text() == 'original extraction'


@pytest.mark.parametrize('model', ['cap_nmos_03v3_b', 'cap_mim_2f0fF'])
@pytest.mark.parametrize('parameters,expected', [
    ('c_width=2u c_length=3u m=4', 'c_width=2u c_length=3u m=4'),
    ('W=2u c_length=3u', 'c_width=2u c_length=3u'),
    ('c_width=2u L=3u', 'c_width=2u c_length=3u'),
    ('m=2', 'm=2'), ('', ''),
])
def test_capacitor_prefix_conversion_does_not_require_legacy_dimensions(model, parameters, expected):
    source = f'C1 a b {model}' + (f' {parameters}' if parameters else '') + '\n'
    normalized, updates = _normalize_legacy_lvs_devices(source)
    assert normalized == f'XC1 a b {model}' + (f' {expected}' if expected else '') + '\n'
    assert updates[model]['instances_changed'] == 1
    again, updates = _normalize_legacy_lvs_devices(normalized)
    assert again == normalized
    assert updates[model]['instances_changed'] == 0


def test_resistor_with_correct_parameters_gets_x_prefix_and_retains_parameters():
    source = 'R1 a b BULK ppolyf_u r_width=2u r_length=3u m=4\n'
    normalized, updates = _normalize_legacy_lvs_devices(source)
    assert normalized == 'X' + source
    assert updates['ppolyf_u']['instances_changed'] == 1
    assert _normalize_legacy_lvs_devices(normalized)[0] == normalized


def test_resistor_conversion_preserves_third_terminal_spelling():
    for terminal in ('VSS', 'vss', 'VDD', 'BULK', 'substrate[0]'):
        source = f'R1 a b {terminal} ppolyf_u W=2u L=3u\n'
        normalized, _ = _normalize_legacy_lvs_devices(source)
        assert normalized == f'XR1 a b {terminal} ppolyf_u r_width=2u r_length=3u\n'
        assert _normalize_legacy_lvs_devices(normalized)[0] == normalized


@pytest.mark.parametrize('suffix', ['', '`'])
@pytest.mark.parametrize('model', ['mim_1p0fF', 'mim_2p0fF'])
def test_legacy_mim_model_tag_conversion(suffix, model):
    source = f'CSTO01 VSS VOUT $[{model}] l=26.73u w=26.73u{suffix}\n'
    expected = 'XCSTO01 VSS VOUT cap_mim_2f0_m4m5_noshield c_width=26.73u c_length=26.73u\n'
    normalized, updates = _normalize_legacy_lvs_devices(source)
    assert normalized == expected
    assert updates[model] == {'instances_changed': 1, 'subcircuits_updated': ['<top-level>']}
    assert _normalize_legacy_lvs_devices(normalized)[0] == expected


@pytest.mark.parametrize('model', ['mim_1p0fF', 'mim_2p0fF'])
def test_legacy_mim_conversion_preserves_nodes_other_parameters_and_original(tmp_path, capsys, model):
    from chipathon2026_integration.fullchip_lvs import _prepare_lvs_source
    source = tmp_path / 'original.spice'
    original = ('.subckt cap VSS out\n'
                f'c1 vss out $[{model.upper()}] L={{length * 2}} W=3u m=4\n'
                '* C2 a b $[mim_1p0fF] l=1u w=2u\n'
                'C3 a b $[other_model] l=1u w=2u\n.ends cap\n')
    source.write_text(original)
    generated = tmp_path / 'generated.spice'
    path, changes = _prepare_lvs_source(source, generated)
    assert path == generated
    assert source.read_text() == original
    text = generated.read_text()
    assert 'Xc1 vss out cap_mim_2f0_m4m5_noshield c_width=3u c_length={length * 2} m=4' in text
    assert '* C2 a b $[mim_1p0fF] l=1u w=2u' in text
    assert 'C3 a b $[other_model] l=1u w=2u' in text
    assert changes['updates'][model]['subcircuits_updated'] == ['cap']
    assert f'updated {model} instances' in capsys.readouterr().out


@pytest.mark.parametrize('external', [False, True])
def test_sram_sources_are_converted_and_configs_reference_copies(tmp_path, external):
    integration, data, integrated, output, lvs_root = _write_inputs(tmp_path)
    pdk_root = tmp_path / 'pdks'
    relative = Path('gf180mcu_fd_ip_sram/spice/sram.spice')
    source = (pdk_root / 'gf180mcuD/libs.ref' / relative if external else data / 'A01' / relative)
    source.parent.mkdir(parents=True)
    text = ('.subckt gf180mcu_fd_ip_sram__test d g s b\n'
            'XM1 d g s b nfet_06v0 w=1u l=0.6u\n'
            'XM2 d g s b pfet_06v0 w=2u l=0.6u\n'
            '* nfet_06v0 pfet_06v0 must remain in comments\n'
            '.ends\n')
    source.write_text(text)
    config_path = data / 'A01/remote/config/lvs_config.json'
    config = json.loads(config_path.read_text())
    config['LVS_SPICE_FILES'] = [
        '$PDK_ROOT/$PDK/libs.ref/gf180mcu_fd_ip_sram/spice/*.spice'
        if external else '$UPRJ_ROOT/' + relative.as_posix()]
    config_path.write_text(json.dumps(config))
    if external:
        other_path = data / 'B02/remote/config/lvs_config.json'
        other = json.loads(other_path.read_text())
        other['LVS_SPICE_FILES'] = config['LVS_SPICE_FILES']
        other_path.write_text(json.dumps(other))
        second = source.with_name('second.spice')
        second.write_text('.subckt gf180mcu_fd_ip_sram__other d g s b\n'
                          'X1 d g s b gf180mcu_fd_pr__pfet_06v0\n.ends\n')
    manifest = generate_lvs_configs(integration, data, integrated, output, lvs_root, pdk_root, 'gf180mcuD')
    fragment = json.loads((output / 'configs/A01_lvs_config.json').read_text())
    path = next(value for value in fragment['LVS_SPICE_FILES'] if value.endswith('/sram.spice'))
    if external:
        assert len(fragment['LVS_SPICE_FILES']) == 2
        other_fragment = json.loads((output / 'configs/B02_lvs_config.json').read_text())
        assert other_fragment['LVS_SPICE_FILES'] == fragment['LVS_SPICE_FILES']
    assert path.startswith('$LVS_BUILD_ROOT/sources/')
    generated = output / path.removeprefix('$LVS_BUILD_ROOT/')
    normalized = generated.read_text()
    assert 'XM1 d g s b nfet_05v0' in normalized
    assert 'XM2 d g s b pfet_05v0' in normalized
    assert '* nfet_06v0 pfet_06v0 must remain in comments' in normalized
    assert source.read_text() == text
    assert str(source.resolve()) in manifest['hashes']
    assert str(generated.resolve()) in manifest['hashes']
    transformation = next(item for item in manifest['source_transformations'] if item['source'] == str(source.resolve()))
    assert transformation['updates']['sram_06v0_to_05v0']['instances_changed'] == 2


@pytest.mark.parametrize('pattern', [False, True])
def test_standalone_converts_external_sram_reference(tmp_path, monkeypatch, pattern):
    from chipathon2026_integration import standalone_lvs
    integration, data, integrated, output, lvs_root = _write_inputs(tmp_path)
    monkeypatch.setattr(standalone_lvs, 'ensure_lvs_root', lambda _: None)
    pdk_root = tmp_path / 'pdks'
    source = pdk_root / 'gf180mcuD/libs.ref/gf180mcu_fd_ip_sram/spice/gf180mcu_fd_ip_sram__sram256x8m8wm1.spice'
    source.parent.mkdir(parents=True)
    text = '.subckt gf180mcu_fd_ip_sram__sram256x8m8wm1 d g s b\nX1 d g s b nfet_06v0\nX2 d g s b pfet_06v0\n.ends\n'
    source.write_text(text)
    reference = '$PDK_ROOT/$PDK/libs.ref/gf180mcu_fd_ip_sram/spice/' + ('*.spice' if pattern else source.name)
    other_references = ['$LVS_ROOT/spice/gf180mcu_dummy.spice',
                        '$PDK_ROOT/$PDK/libs.ref/gf180mcu_fd_sc_mcu9t5v0/spice/*.spice']
    config_path = data / 'A01/remote/config/lvs_config.json'
    original = json.loads(config_path.read_text())
    original['LVS_SPICE_FILES'] = [reference, *other_references]
    config_path.write_text(json.dumps(original))
    manifest = standalone_lvs.generate_standalone_configs(data, ['A01'], output,
        lvs_root=lvs_root, pdk_root=pdk_root, pdk='gf180mcuD')
    result = manifest['projects']['A01']
    assert result['status'] == 'ready', result
    config = json.loads(Path(result['config']).read_text())
    copied = Path(config['LVS_SPICE_FILES'][0])
    assert copied.is_relative_to(output / 'A01/sources/libraries')
    assert 'nfet_05v0' in copied.read_text() and 'pfet_05v0' in copied.read_text()
    assert config['LVS_SPICE_FILES'][1:] == other_references
    assert source.read_text() == text
    assert json.loads(config_path.read_text()) == original
    assert str(source) in result['hashes'] and str(copied) in result['hashes']


@pytest.mark.parametrize('failure', ['transient_then_success', 'transient_exhausted', 'permanent'])
def test_revision_fetch_retries_transport_errors_and_preserves_stderr(monkeypatch, failure):
    import subprocess
    from types import SimpleNamespace
    from chipathon2026_integration import fullchip_lvs as lvs
    calls, sleeps = [], []
    detail = "fatal: couldn't find remote ref refs/heads/main" if failure == 'permanent' else 'error: RPC failed; curl 92 HTTP/2 stream was not closed cleanly'
    def git(argv, **kwargs):
        if 'fetch' in argv:
            calls.append(argv)
            if failure != 'transient_then_success' or len(calls) == 1:
                raise subprocess.CalledProcessError(128, argv, stderr=detail)
        if 'rev-parse' in argv:
            return SimpleNamespace(stdout='a' * 40)
        return SimpleNamespace(stdout='2026-12-19T00:00:00+00:00')
    monkeypatch.setattr(lvs.subprocess, 'run', git)
    monkeypatch.setattr(lvs.time, 'sleep', sleeps.append)
    if failure == 'transient_then_success':
        assert lvs.resolve_repo_revision('owner/repo', 'main') == 'a' * 40
        assert len(calls) == 2 and sleeps == [1]
    else:
        with pytest.raises(ConfigError) as error:
            lvs.resolve_repo_revision('owner/repo', 'main')
        assert detail in str(error.value)
        assert 'owner/repo@main' in str(error.value)
        assert len(calls) == (1 if failure == 'permanent' else 3)
        assert sleeps == ([] if failure == 'permanent' else [1, 2])


@pytest.mark.parametrize('parameters', ['r_width=2e-6 r_length=29.2e-6', 'W=2e-6 L=29.2e-6'])
def test_ppolyf_u_1k_resistors_use_subcircuit_prefix_and_keep_bulk(tmp_path, parameters):
    from chipathon2026_integration.fullchip_lvs import _prepare_lvs_source
    source = tmp_path / 'source.spice'
    destination = tmp_path / 'sources/source.spice'
    original = f'.subckt core net8 Gbias_20u_p GND\nR6 net8 Gbias_20u_p GND ppolyf_u_1k {parameters}\n.ends core\n'
    source.write_text(original)
    prepared, transformation = _prepare_lvs_source(source, destination)
    expected = '.subckt core net8 Gbias_20u_p GND\nXR6 net8 Gbias_20u_p GND ppolyf_u_1k r_width=2e-6 r_length=29.2e-6\n.ends core\n'
    assert prepared == destination and prepared.read_text() == expected
    assert source.read_text() == original
    assert transformation['updates']['ppolyf_u']['instances_changed'] == 1
    assert _normalize_legacy_lvs_devices(expected)[0] == expected
    assert _normalize_legacy_lvs_devices('R1 a b GND ppolyf_u_1k_other W=2u L=3u\n')[0] == 'R1 a b GND ppolyf_u_1k_other W=2u L=3u\n'


@pytest.mark.parametrize('extraction_status', [0, 7])
@pytest.mark.parametrize('stale_netlist', [False, True])
def test_missing_project_netlist_forces_extraction_before_lvs(tmp_path, monkeypatch, extraction_status, stale_netlist):
    from types import SimpleNamespace
    from chipathon2026_integration import fullchip_lvs as module
    config = tmp_path / 'project.json'
    config.write_text('{"TOP_LAYOUT":"project"}')
    work = tmp_path / 'work'
    work.mkdir()
    (work / 'layout.cells').write_text('stale hierarchy')
    if stale_netlist:
        layout = tmp_path / 'project.gds'
        layout.write_bytes(b'new layout')
        config.write_text(json.dumps({'TOP_LAYOUT': 'project', 'LAYOUT_FILE': str(layout)}))
        netlist = work / 'ext/project.layout.spice'
        netlist.parent.mkdir()
        netlist.write_text('old extraction')
        os.utime(netlist, ns=(1, 1))
    calls = []
    def run(argv, **kwargs):
        name = Path(argv[0]).name
        calls.append((name, argv[1:]))
        if name == 'run_extract' and not extraction_status:
            assert not (work / 'layout.cells').exists()
            netlist = work / 'ext/project.layout.spice'
            netlist.parent.mkdir(exist_ok=True)
            netlist.write_text('.subckt project a b\n.ends\n')
        return SimpleNamespace(returncode=extraction_status if name == 'run_extract' else 0, stdout='', stderr='')
    monkeypatch.setattr(module.subprocess, 'run', run)
    assert module.run_project_lvs(config, tmp_path / 'tools', work, tmp_path / 'logs',
        tmp_path / 'signoff', tmp_path / 'pdks', 'gf180mcuD') == extraction_status
    assert [name for name, _ in calls] == (['set_lvs_env.py', 'run_extract'] if extraction_status else
        ['set_lvs_env.py', 'run_extract', 'run_full_lvs', 'check_extraction'])
    if not extraction_status:
        assert calls[2][1] == ['--noextract', str(config)]


@pytest.mark.parametrize('model', ['rm1', 'rm2', 'rm3', 'rm4', 'RM2'])
@pytest.mark.parametrize('third', ['', ' VSS', ' VDD'])
def test_rm_resistors_convert_to_x_with_original_nodes_and_model(model, third):
    text = f'.subckt core a b VSS VDD\nR6 a b{third} {model} W=2u L=10u m=3\n.ends\n'
    expected = f'.subckt core a b VSS VDD\nXR6 a b{third} {model} r_width=2u r_length=10u m=3\n.ends\n'
    result, updates = _normalize_legacy_lvs_devices(text)
    assert result == expected
    assert updates['rm_devices'] == {'instances_changed': 1, 'subcircuits_updated': ['core']}
    assert _normalize_legacy_lvs_devices(result)[0] == result


@pytest.mark.parametrize('model', ['rm0', 'rm5', 'rm20', 'rm2_other', 'ppolyf_u'])
def test_rm_conversion_does_not_match_other_models_or_two_terminal_poly(model):
    text = f'R6 a b {model} r_width=2u r_length=10u\n'
    assert _normalize_legacy_lvs_devices(text)[0] == text
