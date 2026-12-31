# Chipathon 2026 Integration System

The sole normative requirements are defined by the repository-level
[`integration_spec.md`](../integration_spec.md). This README is operational
documentation only.

The full-chip subsystem combines
canonical project DEF/GDS artifacts and one newly generated chip-wide padring.
Its entry point is `chipathon-fullchip`, with a Makefile wrapper:

Start from `examples/integration.yaml` and `examples/base_chip.yaml`. Relative
`base_chip` paths are resolved from the integration YAML's directory.

```bash
make -f chipathon2026-system/Makefile.fullchip \
  CHIP_CONFIG=integration.yaml \
  BLOCK_DATA=/path/to/blocks.data \
  TECH_PDK=/path/to/gf180mcuD \
  PADRING=/path/to/padring
```

`BLOCK_DATA` selects the block-variant TSV used for integration. It defaults
to the repository-root `blocks.data` and is the sole public Make interface for
selecting the table. The Makefiles pass it to Python through an internal
`CHIPATHON_BLOCK_DATA` environment variable; do not set that variable in Make
invocations.
The same override is accepted by `Makefile.padframe`, including its
variant-qualified `project-def-<TEAM>/<VARIANT>` targets:

```bash
make -f chipathon2026-system/Makefile.padframe project-def-A68/BVE \
  BLOCK_DATA=/path/to/blocks.data
```

Use the `validate` target to inspect project GDS PR boundaries, variant
eligibility, transformed placement, spacing, and pad-slot ownership without
running padring or producing the integrated GDS. The PR boundary is used for
placement validation; project-DEF sizing uses the physical-content bounding
box described in the specification.

Full-chip GDS assembly uses the integrated DEF as the placement authority and
requires `UNITS DISTANCE MICRONS 200`. Assembly uses a 0.005-micron DBU and the
final layout uses a 0.001-micron DBU.
Each padring/project GDS is read into a separate KLayout database and copied
into its DEF-created destination cell so KLayout converts differing source
DBUs without flattening the hierarchy.

After assembly, the bundled GF180 scripts under `scripts/gf180_fill` generate
dummy COMP, Poly2, and Metal1-Metal5 fill. The unfilled layout is retained as
`<chip>_unfilled.gds`; `<chip>.gds` is the validated filled layout consumed by
top-level LVS. Override the pinned script with `FILL_SCRIPT=...` when needed.
Within the final GDS, padring-owned text is removed and the padring instance is
flattened one level into `<chip>_lvs`, retaining the I/O-cell hierarchy.
The orphaned `<chip>_padring` cell definition is deleted before export, so it
cannot appear as an additional GDS top cell. `<chip>_lvs` also contains the
projects. The
public `<chip>` top wraps that cell and the fill hierarchy. LVS selects the
fill-free `<chip>_lvs` cell so Magic does not process dummy fill.

## What is implemented

- Parse and validate participant `info.yaml`.
- Require `project.lvs_config` and read the existing cf-precheck JSON format.
- Resolve `$KEY`, `${KEY}`, and `$UPRJ_ROOT` references in `LAYOUT_FILE`.
- Map the documented `io_type` values to GF180MCU I/O cells.
- Use the definitive block-variant slot orders. The A participant sequence is
  `W12..W22, N01..N11`; every listed slot is participant-configurable.
- Parse a YosysHQ padring `.cfg` as the sole physical-geometry source.
- Require immutable physical slot instance names `N01..N22`, `E01..E22`,
  `S01..S22`, `W01..W22` for production generation.
- Preserve unrelated PAD entries, comments, side, `FLIP`, AREA/GRID/CORNER/
  FILLER/LOC/SPACE directives.
- Replace only selected block-variant user slots and make unused selected slots
  `gf180mcu_fd_io__asig_5p0` placeholders.
- Detect malformed YAML, unsupported types, duplicate user pins, malformed or
  misplaced optional `secondary_esd`, too many pins, sanitization collisions,
  missing slots, fixed-instance collisions, and missing cell mappings.
- Generate machine-readable pin-to-slot metadata.
- Build/run YosysHQ padring with every LEF required by the current cell map.
- Parse GF180 LEF pin geometry and validate the project-facing terminal set.
- Generate an operator-gated virtual-interface DEF from a padring-generated DEF
  plus LEF geometry; because the canonical project DIEAREA is not finalized,
  `--diearea` is mandatory.
- Download `info.yaml`, an optional `project.export_control` document,
  `project.lvs_config`, `LAYOUT_FILE`, and LVS source files from GitHub,
  fetching fresh metadata even when local copies already exist.
- Audit a GDS download report for PR-boundary and computed physical-content
  dimensions, configured pad interfaces, and top-level text:

  ```bash
  python3 chipathon2026-system/scripts/gds_project_audit.py download.report \
    --tech-pdk "$TECH_PDK" -o build/gds_project_audit.csv
  ```
  The audit implementation and KLayout helper are in
  `chipathon2026-system/scripts/`; the authoritative requirements are in
  Part III section 32 of the repository-level `integration_spec.md`.

## Important strictness

The current repository's `Workshop_CASS/padring/workshop_padring.cfg` is a legacy
physical template. It uses `ana*`/`config*` instance names rather than immutable
`N01/E01/S01/W01` slot names. The production converter rejects it instead of
silently assigning physical slot identities that the specification says must be
explicit.

Run:

```bash
chipathon-integrate audit-template Workshop_CASS/padring/workshop_padring.cfg
```

Once the production template itself uses immutable slot names, the A-block flow
is:

```bash
chipathon-integrate generate-padring \
  info.yaml physical_88pad.cfg \
  --block A \
  --team-code A01 \
  -o build/project_padring.cfg \
  --map-out build/project_pad_map.yaml \
  --map-json-out build/project_pad_map.json
```

Then invoke padring:

```bash
chipathon-integrate run-padring \
  --padring /path/to/padring \
  --tech-pdk "$TECH_PDK" \
  --cfg build/project_padring.cfg \
  --def-out build/project_padring.def \
  --svg-out build/project_padring.svg \
  --mapping build/project_pad_map.yaml \
  --verilog-out build/project_padring.v
```

Padring components retain canonical slot names such as `W01`. The generated
DEF and Verilog expose user-area terminals such as `W01_A`; project virtual
DEF terminals use the participant name instead, such as `RST_A`.
The layout top cell and Verilog module are named `<team-code>_padring`, such as
`A01_padring`.

The Verilog physical-pad ports use bare canonical names such as `W01`. E11,
E12, W11, and W12 are ordinary participant-configurable positions rather than
fixed ground pads. The common ground net is named from an actual participant
DVSS pad. Each DVDD pad
inherently breaks the `VDD`/`DVDD` rails and names its resulting power segment
with its canonical pad name. `BREAK ;` controls the additional physical
`brk5` isolation rather than creating the DVDD-pad electrical discontinuity.
Unpowered regions use separate explicit rail nets such as `FLOAT_VDD_1` and
`FLOAT_DVDD_1`; they are not shorted unless their break-delimited group has a
DVDD pad. Regions without a DVSS pad similarly use separate `FLOAT_VSS_1` and
`FLOAT_DVSS_1` names. Since layout shorts all I/O-cell VSS terminals, Verilog
aliases every canonical and floating VSS island to the first mapped DVSS pad;
DVSS pad labels remain separate in DEF/GDS and floating DVSS nets are not
included in those VSS aliases. Every
break-delimited project group contains exactly one participant power pad and
one participant ground pad. Generation adds a break before the first project
I/O and after the last. A second power or second ground causes a break before
that pad and resets both group counters. The physical template contains no
fixed breaks.

The generated padring DEF has an `INOUT` Metal5 pin at the physical pad
location for every canonical slot. DVDD and DVSS canonical pins also contain
their transformed user-area-facing Metal2 LEF geometry and are marked `USE
POWER` or `USE GROUND`.

Each `FLOAT_DVSS_<n>` is exposed as an `inout` padring port and a DEF pin with
matching layout text. Its geometry uses Metal2 when the representative I/O
cell provides it, otherwise one Metal5 DVSS rectangle. The integrated
top-level Verilog connects that
port to its own otherwise-unconnected floating wire. Text-purpose layout
layers contain labels only; terminal rectangles stay on their metal layers.

The integrated top-level Verilog emits contiguous indexed pad names as buses.
For example, `A09_qspi_io[0]` through `A09_qspi_io[3]` become
`inout [3:0] A09_qspi_io;`, while each padring connection continues to use its
individual vector bit. Scalar ports and signal types are unchanged.

The structural Verilog includes every DEF component for LVS, including
device-containing `fill5`, `brk5`, and corner cells. Their available supply
ports connect to the common ground and neighboring canonical DVDD segment;
`brk5` connects only its available VSS port and does not bridge DVDD.
Filler instances use location-based names such as `FILL_E00_1` and
`BRK_E10_1` in both DEF and Verilog.

The template selects `fill5` with `FILLER`, selects `brk5` with `BREAKFILLER`,
and uses a parameterless `BREAK ;` between selected I/O cells. The normal gap
width is preserved, but every filler cell in that gap is `brk5` rather than
`fill5`.

The `Makefile.padframe` GDS stage also writes a
`canonical_pin_name,project_pin_name,type,x,y` CSV. Project pin names are
prefixed by the team code, for example `A01_RST`. Its
coordinates are the transformed center of the single square on GDS layer
`37/0` in each I/O macro, in microns; they are not inferred from the LEF macro
bounding box.

To generate canonical project DEFs, provide the implemented project dimensions
in microns. The command selects every minimum-area fitting configuration and
writes one DEF and one interface-mapping YAML per selected variant:

```bash
chipathon-integrate generate-project-def \
  --mapping build/project_pad_map.yaml \
  --padring-def build/project_padring.def \
  --lef "$TECH_PDK"/libs.ref/gf180mcu_fd_io/lef/gf180mcu_fd_io__in_c.lef \
        "$TECH_PDK"/libs.ref/gf180mcu_fd_io/lef/gf180mcu_fd_io__in_s.lef \
        "$TECH_PDK"/libs.ref/gf180mcu_fd_io/lef/gf180mcu_fd_io__bi_t.lef \
        "$TECH_PDK"/libs.ref/gf180mcu_fd_io/lef/gf180mcu_fd_io__bi_24t.lef \
        "$TECH_PDK"/libs.ref/gf180mcu_fd_io/lef/gf180mcu_fd_io__asig_5p0.lef \
        "$TECH_PDK"/libs.ref/gf180mcu_fd_io/lef/gf180mcu_fd_io__dvdd.lef \
        "$TECH_PDK"/libs.ref/gf180mcu_fd_io/lef/gf180mcu_fd_io__dvss.lef \
  --project-width 500 \
  --project-height 500 \
  --output-dir build/project_defs
```

## Integrated device-level LVS

Full-chip integration automatically generates the hierarchical LVS
configurations, wrappers, manifest, and sourceable environment below
`$(OUTPUT_ROOT)/lvs`. No separate LVS-environment generation target is needed.
The authoritative top-level configuration is
`$(OUTPUT_ROOT)/lvs/<chip_name>_lvs_config.json`; the integration manifest and
LVS runner use that chip-specific path. No shared
`$(OUTPUT_ROOT)/lvs_config.json` is generated.
Its `LVS_NOFLATTEN` list contains every project's final integrated top-cell
name, including generated team-prefixed wrapper tops.
Derived per-project configurations preserve all nonempty project settings,
including unknown extension settings and standalone `TOP_SOURCE`, `TOP_LAYOUT`,
and `LAYOUT_FILE` selectors. Each file begins with its own `<TEAM>_ROOT`
definition. Repository-relative layout values such as `./TopFinal.gds` are
made explicit as `$<TEAM>_ROOT/TopFinal.gds` in the derived file. Bare relative
paths such as `designs/libs/core/c4_all.gds` are handled the same way. Project-root variables are not duplicated in the chip-level
configuration or generated LVS environment; the chip's later scalar selectors
remain authoritative after processing project includes.
After downloading participant data and building the integrated chip, run
device-level LVS with:

```bash
make -f chipathon2026-system/Makefile.lvs lvs \
  CHIP_CONFIG=integration.yaml \
  PDK_ROOT=/path/to/pdks \
  PDK=gf180mcuD
```

Project data must be downloaded before integration with the separate acquisition
command. The LVS Makefile never downloads or replaces project inputs:

```bash
chipathon-download-data repo.list --data-root data
chipathon-build-project-defs integration.yaml --data-root data
make -f chipathon2026-system/Makefile.fullchip CHIP_CONFIG=integration.yaml
make -f chipathon2026-system/Makefile.lvs run-lvs CHIP_CONFIG=integration.yaml
```

Each project heading in `download.report` records the date of the downloaded
branch-tip commit. The downloader obtains this timestamp with a metadata-only
shallow Git fetch, without using the GitHub REST or GraphQL API.

The downloader also warns about SPICE sources whose first line says they were
created from a Magic `.ext` file, and Verilog sources containing `always*`
blocks or non-trivial continuous assignments. Simple net-alias `assign`
statements are accepted as structural. Using the project's `STD_CELL_LIBRARY`,
it also warns for every standard-cell instance without explicit named `VDD`
and `VSS` connections; positional standard-cell instances are unverifiable and
are warned as well. Findings are retained in the JSON
download manifest and `download.report`; they do not fail the project.

The LVS runner calls `run_extract` first, checks merge shorts with
`check_extraction`, and repairs any top-level ports Magic dropped from
`<TOP_LAYOUT>.layout.spice`. The original extracted netlist is maintained as
`<TOP_LAYOUT>.org.layout.spice`; missing ports are added to the top `.subckt`
and connected within their reported short group using zero-ohm resistors.
Repeated repair restores that pristine backup. A newer `<TOP_LAYOUT>.ext`
indicates a new extraction and causes the backup to be replaced first.
Netgen is then run through `run_full_lvs --noextract`, preventing a second
extraction from replacing the repaired netlist.

Extraction is selected automatically by freshness. Missing or incomplete
artifacts are always regenerated. A complete extracted netlist older than the
integrated layout is regenerated by default; use `SKIP_EXTRACTION=1` to reuse
it with a warning. A complete netlist newer than or the same age as the layout
is reused by default; use `FORCE_EXTRACTION=1` to regenerate it with a warning:

```bash
make -f chipathon2026-system/Makefile.lvs run-lvs \
  CHIP_CONFIG=integration.yaml SKIP_EXTRACTION=1

make -f chipathon2026-system/Makefile.lvs run-lvs \
  CHIP_CONFIG=integration.yaml FORCE_EXTRACTION=1
```

Every LVS run removes `$WORK_ROOT/layout.cells` before extraction selection,
forcing the hierarchy list to be regenerated from the current layout.

During LVS environment generation, every legacy `ppolyf_u` resistor instance
is normalized in generated source copies irrespective of its subcircuit: the
`R` instance name receives an `X` prefix, `W`/`L` become
`r_width`/`r_length` when present. All terminals, including the third terminal,
retain their original names and case.
Downloaded sources remain unchanged, and the
LVS manifest records each generated copy and its hashes.
The integration output identifies every updated secondary-ESD subcircuit and
shows its original and generated file paths.
Old-format `cap_nmos_03v3_b` instances are normalized in all subcircuits in the
same generated copies: a `C` instance receives an `X` prefix and `W`/`L` become
`c_width`/`c_length`, with terminals and other parameters preserved.
Old-format `cap_mim_2f0fF` instances receive the same conversion. Every SPICE
device-instance line beginning with `M` also receives an `X` prefix; comments,
directives, and the remainder of each instance line are preserved.

Full-chip GDS assembly recursively resolves cell-instance arrays within each
isolated project hierarchy into individual instances before import. Complex
transforms and instance properties are preserved and the project bounding box
is checked. Padring, chip-level, fill, and shape repetitions are not processed.

Generated `configs/<TEAM>_lvs_config.json` files retain the project's nonempty
scalar settings, including `TOP_SOURCE`, `TOP_LAYOUT`, and `LAYOUT_FILE`, so
they can be used for separate project extraction checks. Team-root references
are rewritten locally. When these files are included by the chip configuration,
the chip's later top-level scalar declarations remain authoritative.
For `EXTRACT_FLATGLOB`, `EXTRACT_CREATE_SUBCUT`, `EXTRACT_ABSTRACT`,
`LVS_FLATTEN`, and `LVS_NOFLATTEN`, each non-global project cell pattern is
emitted both unchanged for standalone testing and with the integrated project
namespace. For example, `macro*` emits `macro*` and `<TEAM>__macro*`. An
already prefixed pattern receives the prefix again for its integrated form.
Only patterns beginning with `*` remain single and unchanged.
Project `INCLUDE_CONFIGS` are recursively flattened into the derived project
configuration: lists are concatenated in include order, later scalars replace
earlier scalars, and active scalar substitutions in lists are preserved. The
derived file omits `INCLUDE_CONFIGS` because it is self-contained. No flattened
project settings are copied directly to the chip-level configuration.
Generated Verilog wrappers for renamed project top cells preserve source port
directions, signedness, and packed bus ranges instead of converting every port
to a scalar `inout`.

`chipathon-build-project-defs` reads the integration YAML and generates the
canonical project DEFs for every listed team. It uses each downloaded project's
configured GDS, measures its physical-content bounding box (non-tap/non-fill
standard cells for digital layouts, or poly/diffusion/MIM-cap geometry for
analog layouts), and runs the existing minimum-variant selection and
project-DEF flow. Analog measurement excludes cells whose names contain
`secondary_esd`, case-insensitively. The PR boundary remains for placement
validation and does not determine the selected variant. Common paths and tools
can be overridden
with `--output-dir`, `--base-chip`, `--template`, `--padring`, `--pdk-root`,
`--pdk`, `--tech-pdk`, and `--klayout`.

For a single project, a variant-qualified Make target generates only that
variant while leaving the unqualified automatic-selection target unchanged.
Forced selection ignores the measured project size but still rejects a variant
with insufficient participant pin sites:

```bash
make -f chipathon2026-system/Makefile.padframe project-def-A68/A
```

The equivalent variable override is `project-def-A68 VARIANT=A`.
Slash-qualified targets support every block variant defined by the system.

`DATA_ROOT`, `INTEGRATED_ROOT`, `LVS_OUTPUT_ROOT`, and `LVS_ROOT`
are overrideable. `DATA_ROOT` defaults to `data`; each participant's info,
original LVS configuration, GDS, and netlists retain their repository-relative
paths below `data/<TEAM>`. If `LVS_ROOT` is absent,
the tool clones `d-m-bailey/extra_be_checks` from the `wafer.space-run1`
branch. Integration writes generated configuration, wrappers, manifests, and
the environment below `LVS_OUTPUT_ROOT`; the LVS runner consumes those existing
artifacts and writes logs and reports there.

Use `--variant CODE` to request one particular fitting variant. By default,
GF180 Metal1 through Metal5 are blocked wherever a variant defines a blockage;
repeat `--routing-layer` to override that layer list. Coordinates are accepted
in microns and must be exactly representable in the padring DEF database grid.
Pin geometry is read from named padring DEF pins. Each project pin starts at
the I/O terminal's innermost block boundary, extends 1 micron into the block,
and is translated to a local DIEAREA beginning at `(0,0)`. Rectangle portions
outside that DIEAREA are clipped; wholly outside rectangles are omitted as long
as another positive-area rectangle remains for the terminal.
EV/CV require the first participant I/O to be power or ground, while EH/CH
require the last participant I/O to be power or ground. Incompatible variants
are excluded from automatic selection and rejected when explicitly requested.
BV, BH, D, ACV, ACH, and ACE also emit their specified Metal2-only corner
routing blockages; D and ACE have both lower-left and upper-right blockages.
Input-pad `Y` terminals use the bare user pad name. Bidirectional `Y` and `A`
terminals use `<pad>_IN` and `<pad>_OUT`, respectively; other terminal names
retain their cell-terminal suffix.
Control-terminal names default to the I/O-cell terminal case, such as
`DATA_OE`. If direct text in the selected project GDS top cell matches the
base name exactly (including case) and the terminal suffix without regard to case, the project DEF uses that exact text
spelling instead (for example, `DATA_oe`). Conflicting spellings such as both
`DATA_OE` and `DATA_oe` are rejected. Interface metadata records both names. For bidirectional pads, bare `DATA`
also matches `DATA_OUT`; DEF and Verilog then use `DATA`. It does not alias
`DATA_IN`. Distinct matching aliases are rejected.
For bus pins, the qualifier is inserted before the unchanged bracket suffix:
`DATA[0]` produces `DATA_PU[0]`, `DATA_PD[0]`, `DATA_IN[0]`, and
`DATA_OUT[0]` as applicable. Malformed bracket syntax is rejected.

The Makefile derives those dimensions automatically from the configured
physical-content layers and standard-cell LEFs and combines them with the
info.yaml pin count:

```bash
make -f chipathon2026-system/Makefile.padframe project-def-A01
```

By default it reads `data/A01/info.yaml`, opens its repository-relative
`project.lvs_config`, expands `LAYOUT_FILE`, and uses that exact path below
`data/A01`; directory ordering and legacy GDS directories are never used. The
PR-boundary layer remains overrideable with `PROJECT_OUTLINE_LAYER` and
`PROJECT_OUTLINE_DATATYPE`; the standard-cell LEFs and KLayout layer properties
can be overridden with `STANDARD_CELL_LEFS` and `LAYER_PROPERTIES`. One variant-specific
padring and project DEF are written for every minimum-area fitting block type.

## Download flow

```bash
chipathon-download-data repo.list --data-root data
```

This also writes `data/download_manifest.json` and a legacy-compatible
`data/download.report` for existing GDS audit scripts. To keep the report at
the old location, use:

```bash
chipathon-download-data repo.list --data-root data --report download.report
python3 scripts/gds_project_audit.py download.report -o gds_project_audit.csv
```

The report uses project-relative artifact paths and includes successful and failed
projects. Failed projects have no `GDS saved` entry and are skipped by the
audit. Progress logs remain on the console; `tee` is no longer needed to
create the report. Reports are written after project processing completes,
including runs with individual project failures.
Records follow `repo.list` order, including failed designs. Every record has
an `info.yaml` line with the project-relative saved path, including retained files in
`<TEAM>_failed` after a later error, or `none` if no file was saved.
Saved file fields (`info.yaml`, `lvs_config`, `export_control`, and `GDS saved`)
use `project-relative-path: sha256`, with the 64-digit hexadecimal SHA-256 of the saved
file. Status values such as `none` and `NOT FOUND: filename` have no checksum.
The audit parser accepts both checksummed and older plain-path reports.
File paths are relative to `data_root/TEAM` (`TEAM_failed` for failed designs).
Shared export documents use `../export_control/filename`. The `Data root`
header locates the data root relative to the report directory for auditing.
Each record includes `lvs_config` and `export_control` lines. Downloaded files
use project-relative paths. Export control is `none` when absent from `info.yaml`, or
`NOT FOUND: filename` when declared but unavailable (a warning; the project continues).
Failed records preserve these details and point to retained files where available.
`unknown` means the project failed before its metadata could be read; invalid
export-control entries are marked `invalid: value`.

When `project.export_control` is present in a project's `info.yaml`, its
repository-relative document is saved as
`data/export_control/<TEAM>_<original-filename>`.
Both `project.export_control` and `project.lvs_config` may start with
`$UPRJ_ROOT/`; the downloader treats that prefix as the project repository root.
Within `lvs_config.json`, bare relative paths and a leading `./` on
`LAYOUT_FILE` or a participant LVS source path are treated as relative to
`$UPRJ_ROOT/`.
SPICE `.include` and `.inc` files are downloaded recursively from the same
revision, relative to the containing file (or `$UPRJ_ROOT/` when specified).
Paths may use `..` within the repository; paths escaping it are rejected.
Repeated includes and cycles are downloaded once. Absolute and external
variable-based include paths are left for the LVS environment to supply.
Missing participant netlists or SPICE includes produce download warnings;
only a missing `LAYOUT_FILE` target fails the project for files referenced by
`lvs_config.json`. The GDS audit reports missing configured participant files
and recursive SPICE includes in its errors column and console diagnostics,
while continuing GDS inspection.
The audit also flags configured pin names requiring Verilog backslash escaping
(such as `Vin+`, `Vin-`, or reserved keywords) in console diagnostics and the CSV
errors column. Numeric bus selects such as `data[0]` remain accepted.
`LVS_SPICE_FILES_TO_FIX` is deprecated; a nonempty value is a project error.

This command recreates `data` and downloads every project in `repo.list`: its
info, original LVS configuration, GDS, and listed netlists from one immutable
repository revision. Files are written to their final repository-relative paths
as they arrive, so progress is visible on disk and an interrupted run may leave
a partial directory that must be replaced on the next run.

If an individual project download fails after its directory has been created,
the partial directory is retained as `data/<TEAM>_failed` for debugging. Other
projects continue downloading, and integration ignores the suffixed directory.
Any export-control document downloaded before the failure is also retained in
`data/export_control`.

## Install and test

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
pytest
```

See Part III section 30 of `integration_spec.md` for the requirements that
remain intentionally unresolved.

## Block geometry

GDS audits report missing PR_bndry as a console error and leave PR-boundary
dimensions blank, while still measuring physical content and auditing pins.
This diagnostic alone does not fail the audit, including `--strict`.
`measure_project_gds.py` also treats PR_bndry as optional metadata. Missing or
malformed boundaries print a diagnostic and produce null `prboundary_dbu` and
`prboundary_microns`; physical-content dimensions are still calculated normally.
When a valid PR boundary exactly matches the width and height of exactly one
block variant, project-DEF generation selects that variant directly instead of
using estimated minimum-area selection. Pin-count and endpoint constraints
remain mandatory. Without a unique exact match, normal physical-content sizing
and digital-area fallback apply.

When minimum-area selection includes corner block D or a B-family block, the
build also emits the next larger fitting non-corner alternatives: E-family
blocks for D and C-family blocks for B. The next size is determined by usable
`Area`; all tied orientations are included. Alternatives must satisfy the same
size, pin-capacity, and endpoint checks. If none fit, only the corner is emitted.
When BVE or BHE is selected, also emit A if it meets the same fit and pin
requirements. This is additional to the C-family alternatives.

Digital project selection first checks width and height. When either dimension
does not fit, the candidate can still qualify if measured bounding-box area
(`width_microns * height_microns`) is strictly below 90% of its usable `Area`.
Pin capacity and endpoint requirements always apply. Other block types retain
dimension checks only. The measurement JSON's `block_type` determines the policy;
absent classification retains dimension checks.

Project DEF generation and variant selection load the repository-root
`blocks.data` through the shared `block_data.py` loader. Padframe configuration
uses the same validated slot allocations, including all 12 slots of block D.
The TSV is accessed through the packaged `blocks.data` link. Edit this table to
change sizes, origins, pin ranges, usable areas, or blockage rectangles; restart
commands after changes. Installed packages include the table as package data.
`Pin order` defines slots (inclusive ranges); the loader requires `Pin count`
to match the number of expanded slots and rejects duplicate slots. Dimensions and
placement are in microns. The `block` column uses `x1,y1-x2,y2 & ...` and creates
placement and routing blockages on every routing layer. Blank means none.
The example base-chip YAML mirrors this table for full-chip placement.

### Reviewed update automation

Install the package to expose `chipathon-workflow`. Copy and adapt
[`examples/workflow.yaml`](examples/workflow.yaml) in your working directory.
Paths resolve relative to that configuration. List chip YAML paths under `chips` as `- config: chip1.yaml`; chip names and
project membership are read from those files. Set the check commands to match
your environment. Commands are argv arrays; use a
wrapper for shell pipelines. DRC wrappers must inspect the report and return
nonzero for violations, since KLayout itself can exit successfully after
finding violations. The included `chipathon-workflow-check` consumes the standalone configs and
environment generated by integration. It checks integration input hashes,
isolates extraction directories, uses the native project LVS sequence, and returns
nonzero when the DRC report contains violations. Top-level DRC checks the
public filled chip; top-level LVS uses the generated LVS layout selection.
The example puts integrated artifacts inside the run directory to retain prior
versions.

```sh
chipathon-workflow prepare --config workflow.yaml --run runs/20261209-1
# Inspect audit.csv and command logs; stage prompts for project decisions.
chipathon-workflow stage --config workflow.yaml --run runs/20261209-1
chipathon-workflow build --config workflow.yaml --run runs/20261209-1
```

Staging records exact approved relative file paths, including approved
removals, in `selection.json`. A nonempty manually prepared selection remains
supported for the first attempt with unchanged reviewed inputs. Subsequent
attempts always prompt again. Override `data_root` and `staging_root` in the workflow YAML to
choose download and staging directories; their defaults are `data` and
`integration-data`. Both accept absolute paths or paths relative to that YAML.
Run records must be outside both configured roots. Staging
backs up its previous tree under the run directory. Build integrates affected
chips, checks updated individual projects, then checks top levels. Failure
stops the run; rerun `build` to resume successful steps with unchanged inputs.
`state.json` retains commands, logs, return codes, selections, and hashes.
Use a new run directory for a new download/review cycle. Do not run concurrent
workflows against the same data/staging trees. After a process is killed,
confirm it has stopped before removing a leftover run `.lock` file.

`chipathon-download-data --incremental` checks repository commits first and
reuses hash-verified unchanged downloads. Prior refreshed project directories
are retained in `<data_root>/.history`; ordinary downloads retain their existing
complete-refresh behavior.
Incremental downloads also regenerate the complete owner-facing
`download.report`, including reused projects and current failures in repo-list
order, with the same field order, checksums, warnings, and overall totals.
`--report` selects an alternate report destination.

The installed `chipathon-audit` command runs the project audit from any working
directory, with its KLayout inspection helper included in the package:

```sh
chipathon-audit /path/to/download.report --tech-pdk /path/to/pdks/gf180mcuD -o audit.csv
```

The original `scripts/gds_project_audit.py` entry point remains supported.

The workflow integration step uses the installed `chipathon-fullchip` command,
without a checkout-relative Makefile path. Set its PDK paths in the workflow YAML; repository build-tool paths are
derived automatically. Use an editable install
(`python3 -m pip install -e /absolute/path/to/chipathon2026-system`) so the
command can locate its template, KLayout scripts, and vendored fill resources
in the source tree regardless of the invoking working directory.

With an editable install, `chipathon-fullchip` defaults to `<repo>/build/padring`
and `<repo>/build/tools/extra_be_checks`, derived from its installed package
source rather than the current directory. Missing LVS tools are acquired by
the existing integration setup. Override with `--padring` or `--lvs-root` when
needed. Workflow command templates also accept `{repo_root}`.

The workflow example uses `$PDK_ROOT` and `$PDK` from your environment instead
of fixed PDK paths. Export them before invoking the workflow, for example:

```sh
export PDK_ROOT="$HOME/pdks"
export PDK=gf180mcuD
```

Both `$VAR` and `${VAR}` expand in command arguments. Missing or empty values
fail before commands run. Values remain single arguments, including paths
containing spaces; no shell evaluation is performed. Changing referenced
environment values requires a new run directory.

Set the shared base-chip definition in `workflow.yaml`, for example:

```yaml
base_chip: chipathon2026_gf180mcu_202609.yaml
```

Relative paths resolve against `workflow.yaml`; absolute paths also work. This
overrides the chip YAML references during discovery and integration. The example
integration command passes `--base-chip '{base_chip}'` so both stages agree.

Select shared input files in the workflow YAML:

```yaml
repo_list: repo.list
block_data: blocks.data
```

Both paths resolve relative to the workflow YAML, or may be absolute. The
example passes `{repo_list}` to download and `{block_data}` to integration via
`CHIPATHON_BLOCK_DATA`; workflow chip discovery uses that same block table.

All workflow phases stream command output to the terminal while also saving
combined stdout/stderr in per-command logs under the run directory. Each
command's log location is printed when it starts; failures retain their
original exit status in `state.json`.

Download screen output shows only the first source warning per file, followed
by `...` when more exist. Full diagnostics and download progress are retained
in `<data_root>/.download_logs/<TEAM>.log`. Reused projects retain their logs;
these operational logs are excluded from staging. Manifest and `download.report`
warnings remain complete.

Interactive staging shows changed projects with their latest downloaded repo
commit date/ID and text diffs (binary files get a change summary). Choose
skip, replace, merge, individual files, or quit. Replace includes obsolete-file
deletions. Merge copies changed candidate files, retains staged-only files,
and defaults to preserving an existing LVS configuration, including the
configured nonstandard path. You can preserve additional files by number.
Each project's proposed changes require confirmation; no staging files are
modified until review is complete. Choices are saved automatically in
`selection.json`; the prior staging tree is backed up before applying them.

After copying selected files, `stage` audits the actual staging tree. Its
`staging.report` resolves paths and `TOP_LAYOUT` from staged metadata, including
your locally maintained LVS configurations. The example's `staging_audit`
command writes `staging-audit.csv` with `--strict`; output also appears in
`staging_audit---0.log`. Failed audits block integration while retaining the
staged files and backup. Use `build` to retry the audit directly, or `stage` to review current
differences again before retrying. Existing workflow YAMLs fall back to their audit command
with the download report/CSV placeholders replaced by staging equivalents;
add the explicit `staging_audit` section from the example for custom commands.

Rerun the same `stage` command to review current differences again, including
previously skipped files and newly changed downloads. After the first staging
attempt, previous selections are never applied automatically. Each attempt
retains `selection-N.json`; applied attempts retain separate backups under
`staging-before` and `staging-before-N`. Changes to staged inputs invalidate
prior audit/integration/check results, whose logs and step records are archived.
When no differences remain, staging reports that and retries a failed audit
or reuses a successful audit with unchanged inputs.

A workflow can cover a subset of staged projects. Build reports and skips
selected projects, backup directories, and export documents outside its chip
configurations. They do not cause a missing-chip-mapping error. Only affected
chips listed by that workflow are integrated and checked.

The example's `commands.project_defs` runs `chipathon-build-project-defs`
before the staging audit; `commands.integrate` runs `chipathon-fullchip` after
the audit passes. Both use
`{run_root}/padframes`, the staged data, and the same base-chip/block-table
settings. If you copied an older workflow example, add the DEF-generation
command under `project_defs`; changing workflow configuration requires a new run.

`commands.project_defs` now runs after staged files are applied and before the
staging audit. Canonical DEF/interface artifacts remain in `{run_root}/padframes`
even if pin/text mismatches fail that audit. Use them to correct project
interfaces, then rerun staging. Chip assembly still requires audit success.
Move the `chipathon-build-project-defs` command from an older workflow's
`integrate` list into `project_defs`; older integrate entries are also recognized
for pre-audit generation.

Integration-driven `chipathon-build-project-defs` generates only the exact
team/variant pairs in the chip YAML (for example `A43/ACV`), using qualified
Make targets. It does not generate every fitting variant for each team.

Project DEF generation now checks freshness per team/variant. Unchanged GDS,
block geometry and other generation inputs reuse the existing DEF/interface
pair; changed inputs or missing/modified outputs rebuild it. Build fingerprints
are saved in each variant's `.def_build.json`. Existing artifacts without a
fingerprint rebuild once. Workflow reruns this lightweight check before audits.

LVS tool setup always pulls `extra_be_checks` with `--ff-only` from the required
`wafer.space-run1` branch after validating the checkout. Missing tools are cloned
first. Integration and project/top-level LVS commands fail if the pull fails;
local changes are not reset.

Build tasks run in parallel with `jobs: 4` by default; override using
`chipathon-workflow build ... --jobs 2` or `--jobs 1` for sequential execution.
Project audit/DRC/LVS checks run during staging before integration. Build
runs integrations followed by top-level DRC/LVS. Each chip runs DRC then LVS. Logs remain per command; terminal
output from concurrent commands can interleave. The example gives chips
separate LVS output directories. Existing commands sharing an LVS output root
are serialized to avoid overwriting shared generated configs. Git updates to
one LVS checkout are also serialized.

Staging now runs project audits and DRC as parallel pipelines (`jobs` or
`--jobs`). A project's DRC starts after its audit passes; other projects keep
running when one fails. The live terminal list updates each project through
`auditing`, `drc checking`, `audit error`, `drc error`, and `passed`. Redirected
output contains plain status transitions. Detailed command output stays in
per-project logs.

Results are saved in `state.json` under `project_checks` and in
`projects/<team>/status.json`. Individual audit CSVs are under those project
directories and combined in `staging-audit.csv`. Unchanged pass/fail results
are reused in the same run; changes to inputs/check tooling invalidate them.
Use `--force-checks` to retry unchanged failures, for example after fixing an
external dependency. The example's `project_drc` now reads `staging_root`
directly, so it needs no integrated manifest. Project LVS now follows DRC on the same staging worker; only top-level checks
remain in build. Project DRC and LVS are not repeated after integration.

Project DRC defaults to `--decks all,-cup,-density,-dummy`, excluding density
and dummy COMP/metal/poly2 checks. Top-level DRC keeps `all,-cup`, including
those checks. An explicit `--decks` overrides either default.

`prepare` now continues after a partial project download failure when the
downloader has written a fresh manifest and report. It retains the failure
logs and audits available successful projects. Failed projects and partial
`TEAM_failed` directories are excluded from staging choices; their existing
staged files are preserved instead of being proposed for deletion. Those
staged versions can still pass validation and be used for integration.
Global download failures without fresh results remain fatal.

Live progress uses one reusable line per worker, up to `jobs` lines, rather
than showing every queued project. Completed projects free their worker line
for the next task. When all tasks finish, the live area is cleared and replaced
by the ordered project/result list. Every rewritten line is cleared first.
There is no terminal-height fallback. `auto` uses in-place rendering on TTYs;
redirected output uses plain transitions. `--progress plain` and
`--progress tty` remain available as explicit overrides.

Staged DRC uses integration's project-data resolver for `LAYOUT_FILE`: bare
paths, `./` paths, and `$UPRJ_ROOT/` paths all resolve under the staged team
directory. It no longer interprets bare paths against the current directory.

Project DRC now reruns only when the GDS bytes change or `--force-checks` is
used. Metadata, repository/tool/rule changes and missing marker databases do
not trigger DRC. Audits still have their separate input checks. To rerun against
changed rules or regenerate a missing `.lyrdb`, explicitly use `--force-checks`.

DRC results survive later audit failures and are shared across run directories
through `.chipathon-drc-cache` beside the staging root. Reused artifact paths
refer to the original run. Older results without a GDS-keyed record require
one initial check to establish the new cache.

To diagnose a DRC execution, inspect
`<run>/projects/<TEAM>/drc-decision.json`. It records run/reuse, the reason,
current/cached GDS hashes, selected cache source, GDS path and force flag.
Cached results no longer display `drc checking`; that status means DRC is
actually being launched. A stale shared cache cannot replace a matching
run-local result.

DEF freshness no longer hashes unrelated workflow/DRC/LVS modules or complete
base-chip/block-table files. It checks the selected variant's geometry and the
relevant generation inputs. Reusing a team/variant in another chip with the
same geometry therefore does not rebuild it. Legacy broad stamps are narrowed
without an automatic rebuild, and each actual rebuild prints its reasons.

Project DRC status now distinguishes `drc fail` (the check completed and found
violations) from `drc error` (it could not run or complete). The helper records
the detailed outcome in `drc-status.json` beside the marker database, and
`status.json`/the DRC cache retain it as well. This does not itself force a
new DRC execution for unchanged GDS.

Project `status.json` now stores `drc` as `pass`, `fail`, or `error`, and
`gds_file` as the absolute input GDS path. Missing marker databases reconcile
stale pass/fail records to `error` without automatically rerunning DRC; use
`--force-checks` to regenerate the database. Corrections are also saved in run
state and the shared cache. A check blocked by audit records `drc: error` and
`drc_outcome: not_run`.

Pre-audit DEF checks visit every chip YAML in the workflow and each exact
project/variant pair it lists, including chips with no newly staged projects.
Only out-of-date or missing pairs are rebuilt. This coverage applies on both
stage and build invocations; affected-chip filtering still controls integration.

`prepare` generates independent project LVS configs in
`download-project-configs/<TEAM>/lvs_config.json` under the run directory;
`manifest.json` records hashes and generation errors. Layout/source paths and
includes are normalized without changing original top names or participant
files. They require no integrated layout. Staging regenerates standalone
configs from actual staged/local files in `staged-project-configs`.

Preparation audits every project in the complete download report, including
unchanged projects reused by incremental downloads. `{download_audit_report}`
points to that report; `{download_audit_csv}` writes `data_root/audit.csv`.
The audit CSV is excluded from participant staging selections. Staged audits
exclude unrelated projects/directories. DEF freshness checks still cover all
and only the exact team/variant pairs in the configured chip files.

Each staging worker now runs audit → DRC → standalone LVS for its project.
LVS uses `{project_lvs_config}`, the modified staged config in
`<run>/staged-project-configs/<TEAM>/lvs_config.json`, without an integrated
manifest. Audit failure blocks subsequent checks; DRC failure does not prevent
collecting LVS results. Live rows show `lvs checking`; status files retain
`lvs`, `lvs_config`, errors and logs. Unchanged LVS inputs reuse saved results.

The example's `project_lvs` command now uses `--config '{project_lvs_config}'`.
Older built-in commands using `--manifest` are adapted automatically during
staging. Project LVS is removed from post-integration build tasks; top-level
DRC and LVS remain there.

Skipping every proposed update still validates the existing staging tree,
even in a new run directory: DEF freshness, audit, DRC and LVS checks run or
reuse eligible results. Choosing quit cancels instead. No staging tree is
created when nothing is selected and none exists.

Standalone project LVS now uses the native tools in this order:
`set_lvs_env.py -c <config>`, `run_full_lvs <config>`, then
`check_extraction <work>/ext`. It performs no separate extraction invocation
or extracted-netlist repair. Extraction diagnostics still run after an LVS
comparison failure. Full-chip LVS behavior is unchanged.

SPICE R/C normalization matches the supported model and leading instance
character, independently of parameter spelling. `R`/`ppolyf_u` and
`C`/`cap_nmos_03v3_b` or `cap_mim_2f0fF` receive an `X` prefix even when
width/length parameters are already correct. Legacy W/L names are renamed
independently as needed; correct names and already X-prefixed instances remain
unchanged. Participant sources are preserved; generated copies carry changes.

Project check rerun rules are now separate: DRC depends only on GDS contents;
LVS depends on its selected LVS config, referenced sources/includes and layout.
Unrelated metadata, repository/tool changes and missing logs do not rerun LVS.
A shared `.chipathon-lvs-cache` beside staging permits reuse across run
folders with equivalent inputs. Use `--force-checks` when you intentionally
want to rerun against changed tools/rules or regenerate logs.

Stage file review and copying cover only projects referenced by the workflow's
chip YAMLs, including their associated export documents. Unrelated staged files
remain untouched. Preparation still downloads and audits all repo-list projects.

During stage review, choose `a` to skip the current and all remaining project
updates without further previews or prompts. Earlier approved changes still
apply, then staged validation continues. Choose `q` to cancel instead.

Staged audit errors block integration/build. Project DRC and standalone LVS
failures remain visible in status reports and caches but do not block assembly.
This also applies to reused DRC/LVS failures. Top-level check failures retain
their existing failure behavior.

Concurrent build commands write their full stdout/stderr to per-chip command
logs in the run directory (for example `integrate-<chip>--0.log` and
`top_drc-<chip>--0.log`). Live worker rows show chip progress instead of merged
subprocess output. `--progress auto|tty|plain` also controls build rendering.
The final build summary shows each chip's top-level DRC/LVS results and its
sorted, indented project statuses, including when a build command fails.

Active project and chip worker rows show elapsed `HH:MM`, refreshed every minute
even while a command is silent. Runtime continues across statuses within a task
and starts over for the next task. Plain progress emits a new elapsed line each
minute; terminal progress updates the existing row.

Build checks all configured chips for freshness, even with no selected updates.
Per-chip records are kept in `<run>/chips/<chip>/status.json` and run state.
Changes to any referenced project GDS invalidate that chip's assembly and checks;
missing status also schedules them. Unchanged successful chips are reused.
Failed phases can be retried, and an integration failure on one chip does not
prevent top-level checks on another successfully integrated chip.

Each build worker runs one chip through integration → DRC → LVS without waiting
for other chips' integrations. Up to `jobs` chip pipelines run at once; chips
sharing a declared LVS output directory serialize to protect their artifacts.

Successful chip pipelines are cached across runs in the staging sibling
`.chipathon-chip-cache/<staging-root-hash>/<chip>/`. Reused statuses retain the
original source run, artifacts and logs; keep those files available. Missing or
changed saved files require rebuilding. Incomplete pipelines can resume within
the same run; a different run starts them afresh. `--force-checks` reruns chip
checks, rebuilding integration first when needed for a cross-run result.

Project DRC/LVS and chip cache GDS fingerprints ignore library/cell timestamps
and zero trailing padding. They still detect changed geometry, layers, text,
properties, hierarchy, names, units or record order. Original files and download
hashes are unchanged. This prevents timestamp-only GDS rewrites from making
layouts dirty; it does not equate arbitrarily reordered GDS files.

A chip with DRC violations still runs LVS when its marker counts match the sum
of its projects' DRC markers per category. Equal totals with different categories
do not qualify. Missing reports or execution errors block LVS. The comparison
is saved in `<run>/chips/<chip>/drc-comparison.json`; the DRC failure remains
visible and still makes the overall build fail.

To package an integrated LVS configuration and its recursive file dependencies:

```sh
python3 chipathon2026-system/scripts/package_lvs.py \
  /path/to/SSCS_2026_01_lvs_config.json \
  --manifest /path/to/SSCS_2026_01_lvs_manifest.json \
  -o SSCS_2026_01-lvs.tar.gz
```

The installed command is `chipathon-package-lvs`. If no integration manifest is
available, source the generated LVS environment first, or supply settings with
repeatable options such as `--env LVS_ROOT=/path/to/extra_be_checks`,
`--env LVS_BUILD_ROOT=/path/to/integrated/lvs`, `--env PDK_ROOT=/path/to/pdks`
and `--env PDK=gf180mcuD`. The invoking HOME supplies `$HOME` references unless
overridden with `--env HOME=...`.

After extracting into any directory, use Bash:

```sh
source /path/to/extracted/setup_env.sh
# Use "$LVS_ARCHIVE_CONFIG" as the LVS configuration.
```

The archive contains relocated JSON/source copies, reference copies of rewritten
files, and `manifest.json` describing dependencies and checksums. Files under HOME
use `files/<home-relative-path>`; files outside HOME use `external/`. The original
home prefix is removed from textual reference copies and archive metadata.
Original checksums refer to the untouched source files. It includes
recursive config includes, globbed library files, SPICE includes/library files,
Verilog includes/memory files and static Tcl sources. Missing references fail
without replacing an existing archive. Only referenced files are copied; the
archive does not install the LVS checker or a complete PDK.

Refresh an existing run after other prepares or a configuration update with:

```sh
chipathon-workflow prepare --config workflow.yaml --run runs/latest --force
chipathon-workflow stage --config workflow.yaml --run runs/latest
```

Force archives old records/logs in `prepare-before-N`, reruns download/audit and
resets file review. It preserves staged files, staging backups and review history;
build requires stage again. Normal downloader confirmation/options still apply.
The latest download audit is `data_root/audit.csv`; each prepare also retains
its newly written CSV at `<run>/audit.csv`, so another run cannot overwrite it.

Prepare/stage operations from different run directories now coordinate through
`.chipathon-data-locks/` beside the shared download directory. If that data root
is busy, the competing command fails immediately and reports the owner PID,
host, action and run directory. Retry after that operation finishes; `--force`
does not bypass the lock. Different download roots can run concurrently.
Stage releases the data lock before audit/DRC/LVS validation. Shared lock files
remain on disk, but OS ownership releases when the process exits; do not remove
these files to bypass a live lock. Direct downloader commands/manual edits do
not participate in the workflow lock.

Staging guards now cover only projects referenced by the current workflow's
chip YAMLs and their `<TEAM>_...` export documents. Hash maps stay in the run's
`state.json`; shared staged files remain in `staging_root`. Disjoint projects
can change in shared staging without invalidating another run's guards.
Older whole-tree snapshots are filtered automatically. Referenced input changes
still fail validation/build; this does not isolate overlapping projects, shared
libraries outside those trees, or shared tool/output directories.

Full-chip assembly adds cells from `art/CHIPATHON_2026_LOGOS.gds` directly to the
`_lvs` cell before fill calculations (the public chip top references `_lvs`):

| Cell | Origin (µm) |
| --- | --- |
| IEEE_LOGO | 25, 25 |
| ORI_LOGO | 25, 2810 |
| SSCS_LOGO | 2810, 25 |
| ID_26NN | 2810, 2810 |

`NN` is the final two digits of the integration YAML filename stem (for example,
`SSCS_2026_01.yaml` selects `ID_2601`). Missing cells fail explicitly. Override
the library with `--logos-gds` if needed. Library changes invalidate chip caches.

Full-chip assembly also places `CHIPATHON_EXTRA` at (30,250) µm under `_lvs`.
The full-chip padring Verilog adds `CHIPATHON_EXTRA dummy_1 (.VSS(VSS));` and
connects a declared `VSS` wire to the existing primary ground node. Supply the
matching SPICE subcircuit through the LVS_ROOT technology configuration.

Legacy `C... n1 n2 $[mim_1p0fF] l=... w=...` sources are converted in generated
copies to `XC... n1 n2 cap_mim_2f0_m4m5_noshield c_width=... c_length=...`.
Terminal names, parameter values and other parameters are preserved.

Integration sanitizes GDS subcell names containing punctuation such as periods,
parentheses or commas. ASCII letters/digits, `_`, `$` and `=` are preserved;
collisions receive deterministic hash suffixes. Source-to-final mappings are
recorded in the chip cell-name JSON, and source GDS files remain untouched.
No fab-specific maximum length is imposed until that requirement is available.

DRC and LVS now run concurrently within each project/chip worker, after audit
(projects) or integration (chips) passes. Both finish even if one fails. Each
worker shows `[drc & lvs checking] elapsed time HH:MM`, switching to the single
remaining check without resetting the timer. Cached checks are not shown active.
The jobs limit bounds project/chip workers, each with up to two active checks.
Chip DRC/project-marker comparisons remain diagnostic and no longer gate LVS.

Audit now compares the top-level SPICE/Verilog source ports (`TOP_SOURCE`) with
the complete project DEF interface, including controls and bus bits. Matching is
case-sensitive; missing/extra/duplicate ports fail the audit even without
`--strict`. The CSV and final error list describe the differences. Staged audits
use generated DEF net names when available. Standalone audit can use
`--project-def-root /path/to/padframes`; download audit uses the same shared
DEF naming and pad-cell terminal rules before DEF artifacts are generated.

Audit checks all hierarchical geometry on every layer against the top-level
PR_bndry (0/0), including cells excluded from content-size calculations. Touching
the boundary is allowed; geometry extending outside fails audit, with layer and
outside bounds in the CSV/error summary. Text uses its transformed insertion
point. Missing/invalid boundary diagnostics remain separate.

Containment ignores empty/zero-area boolean remnants rather than reporting
reversed bounding boxes. Staged source-port audit compares only the DEF variants
selected by the current chip YAMLs. For manual audits, repeat `--project-def`
with exact files to exclude stale variants; `--project-def-root` scans all variants.

Audit silently skips missing source files/includes and unmatched source globs.
It requires `TOP_SOURCE` in at least one available source, then checks its ports.
Missing configurations/layouts and unreadable existing sources remain errors.

When configured base names overlap through an `_OUT` suffix (such as `rxd`
and `rxd_out`), their bidirectional outputs must use the bare names. Explicit
`rxd_OUT` and `rxd_out_OUT` layout labels are prohibited; the exact configured
base `rxd_out` remains valid. This also applies before bus indices.

Project DEF generation also writes `<def-stem>_stub.v` and
`<def-stem>_stub.spice` in the DEF directory. The module/subcircuit name is the
DEF design name; ports follow the resolved DEF terminals. Verilog groups
contiguous indexed terminals into packed buses and uses DEF directions.
Verilog ports are sorted alphabetically (case-sensitive); SPICE follows the
same order, expanding buses from highest to lowest index. SPICE continuation
lines pack multiple signals and wrap at 80 bytes without splitting names.
To generate stubs from an existing DEF, run:

```sh
chipathon-integrate generate-interface-stubs path/to/project.def
```

PR_bndry containment errors identify each offending shape's cell, type, layer,
local and top-level bounding boxes (µm), and hierarchy transform. Text errors
also include the text string and local/top-level insertion points. These
details appear in printed audit diagnostics and captured logs. The audit CSV
contains one out-of-bounds summary per project, with a pointer to the log.

LVS source preparation maps SRAM library `nfet_06v0`/`pfet_06v0` models to
`nfet_05v0`/`pfet_05v0`. Changed copies go under the build `sources` directory;
generated LVS configs point to those copies. Project and PDK SRAM sources
(including globs) are supported, and originals are preserved.

Standalone project configs generated during staging also convert external
PDK SRAM sources. Their rewritten references point to per-project
`sources/libraries` copies beside the generated config. Downloaded/original
configs retain their original paths.

Prepare completes and saves candidates even when download audits fail. Warnings,
return codes, logs, and the run's audit CSV retain the failures for review.
Staging audits must still pass before build.

Rerunning `prepare` checks for new downloads and reruns audits automatically.
Prior run records are archived under `prepare-before-N`, candidates are
refreshed, and selection is reset. Staged files are preserved; run `stage`
again before build. `prepare --force` additionally permits configuration changes.

Prepare audits run projects concurrently using workflow `jobs` (or
`chipathon-workflow prepare ... --jobs N`). The usual worker display shows
running audits and elapsed time. Per-project output is captured separately
and combined in download-report order into the existing audit log; CSV order
and summaries are unchanged. Progress updates are excluded from the log.
For a direct audit, use `chipathon-audit ... --jobs N`.

After changing chip YAMLs (for example, dropping a project), use
`chipathon-workflow stage --config workflow.yaml --run <run> --accept-config-change`
to revalidate existing data without another prepare or download. Prior state
is archived under `config-before-N`; normal staging review and audit still
apply. Removed projects' stored files are retained. Then run build normally.

If a project's `checks/projects/<team>/lvs` directory exists, deleting or
emptying its `work/ext/<TOP_LAYOUT>.layout.spice` makes the next stage rerun
that project's extraction and LVS. If the entire LVS directory is absent,
unchanged staged inputs can reuse the previous cached result. Changed inputs
still rerun LVS. Other projects' caches remain eligible for reuse.

Project layout changes invalidate both the extracted layout SPICE and
`layout.cells` before LVS, forcing fresh hierarchy discovery and extraction.
Source-only updates do not invalidate extraction for a known unchanged layout.
Direct project LVS also treats extraction older than its GDS as stale.

Final stage/build project lines identify the source runs independently for DRC
and LVS, for example:

```text
  A38 [passed] drc runs/20261224-12, lvs runs/20261220-1
```

Reused results retain their original run; new results show the current run.

To prepare shared downloads once and initialize separate chip runs:

```sh
chipathon-workflow prepare --config all-chips.yaml --run runs/shared
chipathon-workflow prepare --config chip-01.yaml --run runs/chip-01 --import-prepare runs/shared
chipathon-workflow stage --config chip-01.yaml --run runs/chip-01
chipathon-workflow build --config chip-01.yaml --run runs/chip-01
```

Repeat the import/stage/build commands for each chip with a separate run
directory and the same download data root. Import runs no download or global
audit commands. It verifies the chip's current files against the shared
`prepare.json`, initializes its candidates, and saves audit provenance under
`imported-prepare`. Other projects may have changed without invalidating the
import. Relevant changes or missing project coverage require refreshing the
shared prepare. Stage still reviews files and validates the chip's projects.
Older runs need one prepare with the updated tools to create the snapshot.

Generated project DEFs put each pin rectangle in a separate `+ PORT`, retaining
one logical pin/net. KLayout then creates a pin-name label on every rectangle.
Regenerate and reload the project DEF to see the additional labels; logical
Verilog/SPICE interfaces and rectangle coordinates are unchanged.

The GDS audit also runs the zero-area check from `scripts/find_zero_area.py`
on the already loaded layout. It checks all cells/layers for zero-area boxes,
polygons and paths, excluding text. Shape details go to the audit log; CSV
errors contain one summary per affected project. These errors block staging
validation; prepare still completes with audit warnings.

Generated full-chip, padring and LVS-wrapper Verilog puts module ports and
multiport instance connections on separate lines for readability.
