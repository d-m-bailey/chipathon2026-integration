# Chipathon 2026 Full-Chip Integration Subsystem Specification

## 1. Scope

This subsystem combines previously generated project artifacts into one complete
chip containing:

- one chip-wide padring;
- all selected user projects at legal transformed placements;
- an integrated top-level DEF;
- an integrated hierarchical GDS;
- structural top-level Verilog;
- a placement and transformation manifest;
- an overlap and validation report; and
- a CSV containing physical pad assignments and locations.

The existing padring/project-DEF subsystem remains the source of canonical
project pin orders, terminal mappings, and blockages. Chip dimensions, the
process I/O-cell mapping, and canonical block-variant origins and dimensions
come from the base-chip definition YAML referenced by the integration YAML.
The full-chip subsystem must not independently recreate or hard-code those
base-chip values.

This document defines the subsystem before implementation. No behavior may be
inferred from file ordering, dictionary ordering, clockwise terminology, or
unversioned external state when an explicit ordered definition is available.

## 2. Base-chip definition and coordinate system

Every integration YAML references exactly one base-chip definition YAML. The
base-chip file is the authoritative, reusable physical definition of a chip
profile. The initial profile is `chipathon2026_2935_v1`.

- Chip DIEAREA: `(0,0)-(2935,2935)` microns.
- Reflection center: `(1467.5,1467.5)` microns.
- Canonical project definitions describe the nominal NW placement.
- All calculations must use exact database-unit arithmetic after converting
  micron values with the inherited DEF `UNITS DISTANCE MICRONS` value.
- Inexact conversion is an error.

The reflection center is derived from the base-chip DIEAREA; it is not stored
as another independent value. Authoritative base-chip values are loaded from
YAML and are not duplicated in the integration YAML or centralized as Python
constants.

The base-chip definition has this form:

```yaml
schema_version: 1

chip:
  name: chipathon2026_2935_v1
  diearea_um: [0, 0, 2935, 2935]

io_cells:
  input_cmos: gf180mcu_fd_io__in_c
  input_schmitt: gf180mcu_fd_io__in_s
  bidirectional: gf180mcu_fd_io__bi_t
  bidirectional_24ma: gf180mcu_fd_io__bi_24t
  analog: gf180mcu_fd_io__asig_5p0
  power: gf180mcu_fd_io__dvdd
  ground: gf180mcu_fd_io__dvss

block_variants:
  EH:
    origin_um: [350, 1475]
    size_um: [605, 495]
  EV:
    origin_um: [965, 1980]
    size_um: [495, 605]
  EH2:
    origin_um: [350, 965]
    size_um: [495, 1225]
  EV2:
    origin_um: [965, 1980]
    size_um: [1225, 495]
  D:
    origin_um: [350, 1980]
    size_um: [605, 605]
  CH:
    origin_um: [350, 1475]
    size_um: [1110, 495]
  CH2:
    origin_um: [350, 965]
    size_um: [1110, 1225]
  CV:
    origin_um: [965, 1475]
    size_um: [495, 1110]
  CV2:
    origin_um: [965, 1475]
    size_um: [1225, 1110]
  BV:
    origin_um: [350, 1475]
    size_um: [605, 1110]
  BVE:
    origin_um: [350, 965]
    size_um: [605, 1620]
  BH:
    origin_um: [350, 1980]
    size_um: [1110, 605]
  BHE:
    origin_um: [350, 1980]
    size_um: [1620, 605]
  A:
    origin_um: [350, 1475]
    size_um: [1110, 1110]
  ACV:
    origin_um: [350, 1475]
    size_um: [1620, 1110]
  ACH:
    origin_um: [350, 965]
    size_um: [1110, 1620]
  ACE:
    origin_um: [350, 965]
    size_um: [1620, 1620]
  ACE2:
    origin_um: [350, 350]
    size_um: [2235, 2235]
```

`io_cells` is the complete allowlist mapping participant `io_type` values to
physical I/O macro names for this base chip. An `info.yaml` pin whose `io_type`
is absent from this mapping is invalid. Empty macro names, duplicate keys, and
unknown fields are errors. Multiple I/O types may intentionally map to the
same macro.

Every selectable block variant must occur in `block_variants`. `origin_um` is
the lower-left coordinate of its canonical NW placement in top-level chip
coordinates. `size_um` is its local `(width, height)`. Values must be finite,
nonnegative, exactly convertible to the inherited DEF DBU, and describe a
positive-area rectangle wholly inside the chip DIEAREA. The variant's slot
order, pin limit, special endpoint rules, placement/routing blockages, and
other project-DEF policy remain defined by the canonical project-DEF
specification. The base-chip variant set and canonical variant set must match;
missing or extra variants are errors.

## 3. Integration YAML

The input YAML has this form:

```yaml
schema_version: 2

base_chip: base_chips/chipathon2026_2935_v1.yaml

chip:
  name: chipathon_example
  minimum_project_gap_um: 10

projects:
  - team: A01
    variant: A
    quadrant: NW
  - team: D05
    variant: EV
    quadrant: SE
```

Required top-level keys are `schema_version`, `base_chip`, `chip`, and
`projects`. `base_chip` is a path to the base-chip definition YAML. A relative
path is resolved relative to the directory containing the integration YAML,
not relative to the current working directory. The resolved file path and its
content hash are recorded in the placement manifest.

The integration YAML does not repeat the floorplan name, DIEAREA, I/O-cell
mapping, or block origins and sizes. Those values are obtained solely from the
referenced base-chip definition. Conflicting command-line overrides for these
authoritative values are not permitted.

Each project entry contains exactly the logical selection data:

- `team`: participant team code;
- `variant`: one authoritative canonical block variant; and
- `quadrant`: one of `NW`, `NE`, `SE`, or `SW`.

Artifact roots, PDK paths, tool paths, layer overrides, and output paths are
command-line or Makefile parameters, not per-project YAML overrides.

The same team may not appear more than once unless a future schema explicitly
defines multiple instances. Multiple different projects may occupy the same
quadrant when all geometry and spacing checks pass.

## 4. Project artifact discovery

For each team, the subsystem reads:

- `data/<team>/info.yaml` from an overrideable common data root;
- the downloaded project `lvs_config.json` at the repository-relative path
  named by `project.lvs_config` in that `info.yaml`;
- the project GDS at the repository-relative path obtained by expanding
  `LAYOUT_FILE` in that `lvs_config.json`; and
- the previously generated canonical project DEF for the requested variant
  from an overrideable project-artifact root.

The first GDS file in a directory must never be selected implicitly. Integration
and every audit or validation program must resolve project GDS data through the
project's downloaded `info.yaml` and `lvs_config.json` below the common data
root. The legacy `info/<team>_*` and `gds/<team>` locations are not fallback
inputs.

The existing canonical project DEF is reused. Its variant, team mapping,
dimensions, DBU, pins, blockages, and interface metadata must agree with the
requested project.

## 5. Project eligibility validation

Before placement, the subsystem validates each project against the selected
variant:

1. Load and validate `info.yaml` using the existing participant schema.
2. Reject the project when its participant pin count exceeds the variant's
   maximum pin count.
3. Apply all variant endpoint constraints from the canonical subsystem, such as
   required power/ground placement at the first or last allocated I/O.
4. Resolve the authoritative project GDS through `LAYOUT_FILE`.
5. Require exactly one project GDS top cell.
6. Require exactly one rectangle and no other shapes directly in that top cell
   on the configured PR-boundary layer/datatype, default `0/0`.
7. Require the PR-boundary rectangle lower-left coordinate to be exactly
   `(0,0)`.
8. Require positive PR-boundary width and height.
9. Require the PR-boundary width and height to fit the selected variant's
   usable width and height.
10. Require the canonical project DEF DIEAREA and origin assumptions to match
    the selected variant. During project-DEF generation, if the valid PR-boundary
    width and height exactly match exactly one block variant, select that variant
    before estimated minimum-area selection, subject to pin-capacity and endpoint
    rules. Otherwise select using the physical-content bounding box; do not
    require that bbox to equal the PR boundary.

Both PR-boundary size and origin are mandatory checks. A size-only bounding-box
test is insufficient. The PR boundary remains the project footprint for
full-chip containment, overlap, and spacing checks. It determines the generated
variant only when its dimensions uniquely and exactly match one block size;
otherwise estimated physical-content selection applies.

## 6. Quadrant transformations

For a point `(x,y)` in the nominal NW coordinate system and the base-chip
DIEAREA `(X0,Y0)-(X1,Y1)`, use `W=X1-X0`, `H=Y1-Y0`:

```text
NW: (x,     y)
NE: (X0 + X1 - x, y)
SE: (X0 + X1 - x, Y0 + Y1 - y)
SW: (x,     Y0 + Y1 - y)
```

For rectangles and polygons, transform every vertex and normalize the result.
Do not transform only a lower-left coordinate.

The equivalent DEF orientations are:

| Quadrant | Orientation | Operation |
| --- | --- | --- |
| NW | N | identity |
| NE | FN | reflection across the chip Y axis |
| SE | S | reflection across both chip axes / 180-degree rotation |
| SW | FS | reflection across the chip X axis |

The DEF component coordinate for every quadrant is the lower-left corner of
the fully transformed project block bounding box. With explicit abstract LEF
macro dimensions loaded, KLayout applies the required width/height translation
for `FN`, `S`, and `FS` internally. The generator must not instead write the
reflection-axis/right-or-top anchor, because that applies the macro-size offset
twice and moves reflected projects out of their assigned blocks.

The transform applies consistently to:

- project PR boundaries;
- project GDS instances;
- project DEF components and pins;
- canonical project blockages;
- physical I/O-slot allocation;
- pad-facing and user-facing pin geometry; and
- pin-location reporting.

## 7. Physical I/O-slot derivation

The canonical slot order for a variant is the NW definition. Other quadrant
orders are derived geometrically from immutable physical slot coordinates.
They must not be maintained as independent hand-written tables.

For the A variant, the resulting authoritative examples are:

```text
NW: W12-W22, N01-N11
NE: E12-E22, N22-N12
SE: E11-E01, S22-S12
SW: W11-W01, S01-S11
```

The transformed ordered list must contain the same number of slots as the
canonical list, contain no duplicates, and map each canonical slot to exactly
one physical slot.

Two projects may not allocate the same physical I/O slot.

### 7.1 Per-pad orientation after quadrant transformation

Quadrant transformation also controls the orientation of each project-owned
I/O cell. The padring configuration supports this per cell with the optional
`FLIP` modifier on an individual `PAD` directive. The integration subsystem
must emit that modifier where required. No configuration-grammar or row-
placement algorithm change is required. Output writers must use the placement
engine's resolved position directly without adding their own flip-dependent
translation.

Apply `FLIP` to every project-allocated I/O cell, including signal, analog,
power, and ground cells, matching the following transformed quadrant and side:

| Project quadrant | Transformed padring side | Required reflection | `FLIP` |
| --- | --- | --- | --- |
| NW | any | none beyond normal side placement | no |
| NE | N | about the Y axis | yes |
| NE | E | about the Y axis | yes |
| SE | S | none beyond normal side placement | no |
| SE | E | none beyond normal side placement | no |
| SW | W | about the X axis | yes |
| SW | S | about the X axis | yes |

Any quadrant/side combination not listed as requiring reflection retains the
normal orientation for that physical side. This rule applies to allocated I/O
cells, not automatically to corners, fillers, break fillers, or unused slot
placeholders.

Equivalently, using the NW project as the nominal orientation:

- NW and SE projects use normal padring cell orientations;
- NE projects flip their north- and east-side I/O cells; and
- SW projects flip their south- and west-side I/O cells.

`FLIP` changes orientation about the placed cell's bounding-box center. It
must not change the occupied physical slot or translate the cell into an
adjacent gap. After placement, the normalized top-level bounding box of each
flipped I/O-cell instance must be identical to the bounding box produced for
the same cell in that slot without `FLIP`; only the internal geometry and pin
orientation may differ. A bounding-box coordinate or dimension change is a
generation error.

Padring's placement engine supplies the physical slot coordinate. DEF, GDS,
and SVG writers must not add a second flip-dependent X or Y translation.
Changing `FLIP` therefore changes only orientation; its additional placement
offset is exactly `(0,0)`. In particular, writers must not add or subtract the
75-micron GF180 I/O-cell width.

If a future physical template supplies an explicit orientation for an
allocated slot, the generator must resolve the requested project reflection
against that orientation deterministically and emit the effective per-pad
orientation exactly once. It must not produce duplicate orientation tokens or
silently discard the project reflection.

## 8. Chip-wide padring generation

The subsystem generates one new chip-wide padring configuration from all
project mappings and runs padring exactly once.

It must not overlay multiple project-specific 88-pad padring DEF files.

Generation proceeds in deterministic project/YAML order while preserving each
project's authoritative internal pin order. For every project:

- place its transformed I/O cells in its derived physical slots;
- apply the per-pad `FLIP` rules in section 7.1;
- retain a break immediately before its first allocated I/O cell;
- retain a break immediately after its last allocated I/O cell, including when
  the next project begins in an adjacent slot range;
- preserve the canonical power/ground grouping rules inside the project; and
- fill all unallocated physical slots with the canonical unused placeholder
  policy.

Break gaps contain only the configured break-cell family. A project boundary
must never be removed as an optimization.

The generated padring top cell and Verilog module are named
`<chip_name>_padring`.

After padring runs, validate every allocated I/O-cell instance against its
expected physical slot bounding box. Report the quadrant, side, effective
orientation, and pre-/post-reflection bounding boxes in the placement manifest.

## 9. Project spacing and overlap validation

Transform every project PR boundary into chip coordinates before comparison.
Reject the integration if:

- a transformed PR boundary extends outside the chip DIEAREA;
- two transformed project PR boundaries overlap;
- the edge-to-edge separation between two project PR boundaries is less than
  `minimum_project_gap_um`, default 10 microns;
- transformed project placement or routing blockages conflict with another
  project's allowed area;
- two projects allocate the same physical I/O slot; or
- any transformed geometry is inconsistent between DEF, GDS, and the placement
  manifest.

Exactly 10 microns of separation is legal. Boundary touching is not legal
because it provides zero separation.

The validation report lists every project pair checked, their transformed
boundaries, measured separation, and pass/fail result. It must report all
detected conflicts in one run where practical rather than stopping after the
first pair.

## 10. Project GDS isolation and cell naming

Each project GDS is read into a new, separate `pya.Layout`. It must never be
read directly into the destination chip layout. The source layout retains the
DBU declared by that GDS, so projects with different source DBUs remain
independent during import.

For each source, require exactly one top cell. Create or resolve the
team-prefixed destination project cell corresponding to the component already
created by the integrated DEF, then copy the source hierarchy with
`destination_project.copy_tree(source_top)`. KLayout performs source-to-
destination DBU conversion during this cross-layout copy. Do not manually
rescale integer source coordinates and do not place a second project instance
in addition to the instance created from DEF.

Project hierarchies must remain logically separate while composing the
integrated layout. Before or during `copy_tree`, apply an explicit destination
cell-name mapping so a source subcell cannot be merged with an unrelated
same-named cell already in the destination. Participant hierarchy cells are
team-namespaced when necessary, and the final mapping is recorded.

Team-code matching is case-insensitive. Each project top cell in the integrated
copy must begin with its team code. If it does not, rename the integrated copy
to `<team_code>_<original_top_cell>`. Never modify the participant's source GDS.

The top-cell rename map records:

- team code;
- source GDS;
- original top-cell name;
- integrated top-cell name; and
- final exported top-cell name.

For tapeout GDS export, disable KLayout cell-context saving. No project library
proxy or context cell is permitted in the destination or exported hierarchy.
After writing, reopen the exported GDS and validate that:

- every cell has a globally unique stream name;
- each project instance resolves to the intended hierarchy;
- no source hierarchy was silently merged with another project;
- the integrated top cell is unique; and
- no KLayout context helper top cell remains.

The placement manifest records KLayout's final cell-name mapping, including any
automatic uniqueness suffixes.

## 11. Integrated GDS and DBU conversion

The integrated GDS top cell is exactly `<chip_name>`.

The integrated DEF and its assembly layout use `layout.dbu = 0.005` microns,
which is 200 database units per micron, and the DEF contains
`UNITS DISTANCE MICRONS 200`. The final exported GDS uses `layout.dbu = 0.001`
microns (1000 database units per micron). A mismatch at either stage is fatal.

Create the assembly chip layout and its `<chip_name>` top cell by reading
the integrated top-level DEF with the required LEFs into this canonical
0.005-micron layout. The DEF is authoritative for top-level component
placements and orientations. Populate the DEF-created padring and project
component cells by copying their GDS hierarchies into those destination cells.
After assembly, create a fresh layout with a 0.001-micron DBU and copy the
complete assembled top hierarchy into it with `copy_tree`. KLayout performs
the DBU conversion. Verify that the physical bounding box is unchanged, and
export only this 0.001-micron layout.

Run GF180 dummy-fill generation as a mandatory post-integration stage. Vendor
Luighi Viton-Zorrilla's patched KLayout scripts from
`LuighiV/globalfoundries-pdk-libs-gf180mcu_fd_pr`, pinned to commit
`a263527893d34f0ea6b533508fbc878df54561ef`, rather than modifying the installed
PDK. Assembly writes `<chip_name>_unfilled.gds`; `fill_all.rb` adds hierarchical
dummy COMP, Poly2, and Metal1 through Metal5 fill and writes the public
`<chip_name>.gds` with `no_scribe_line=true`. Reopen the filled GDS and require
the expected sole top cell, globally unique cell names, no context helper
cells, and a 0.001-micron DBU before generating LVS configuration.

The final hierarchy separates fill from the LVS view. After assembly, remove
all text directly owned by the imported padring top cell and flatten the sole
padring instance by one hierarchy level into `<chip_name>_lvs`. This preserves
the I/O-cell hierarchy and geometry while eliminating the padring-cell
boundary and its port labels before Magic extraction. The fill-free
`<chip_name>_lvs` cell therefore contains the flattened padring contents and
all project instances. Immediately delete the orphaned
`<chip_name>_padring` cell definition after flattening; it must not be exported
as an additional GDS top cell. The final layout contains no
`<chip_name>_padring` instance or cell. The
public `<chip_name>` top contains exactly one `<chip_name>_lvs` instance plus
the generated fill-cell instances. Top-level LVS reads the final filled GDS but
sets `TOP_LAYOUT` to `<chip_name>_lvs` and `TOP_SOURCE` to `<chip_name>`, so
Magic does not traverse or extract the dummy-fill hierarchy. `LAYOUT_FILE`
continues to name `<chip_name>.gds` and must not be derived from `TOP_LAYOUT`.

Every floating padring DVSS island is exposed as a `FLOAT_DVSS_<n>` padring
port and as a DEF pin carrying matching layout text before final assembly. Use its representative
I/O cell's Metal2 DVSS geometry when present; otherwise use one Metal5 DVSS
rectangle. Padring-owned text is removed when the padring is flattened. The chip-level
structural Verilog declares a separate floating wire for every such port and
connects it to the padring instance. Text-purpose GDS layers contain text
objects only; generated square, box, and polygon markers are removed while
the terminal rectangles remain on their routing-metal layers.

Before reading the integrated DEF, generate an abstract component LEF that
defines `<chip_name>_padring` and every team-prefixed integrated project top
cell as `CLASS BLOCK` macros with their authoritative block dimensions and
`SYMMETRY X Y R90`. Supply this LEF alongside the process I/O LEFs. The DEF
reader must never depend on a KLayout version implicitly creating undefined
component macros. Disable generated outlines and other LEF geometry so these
abstract macros establish only the component hierarchy, dimensions,
placements, and orientations; the separately imported GDS remains the sole
source of mask geometry.
Write the generated component LEF in the same directory as the integrated DEF
and store only its basename in the GDS-assembly manifest. KLayout resolves that
basename against the imported DEF's directory. Process LEFs outside that
directory must use absolute paths. Never store an output-root-relative path
such as `build/integrated/<chip>_components.lef`, because KLayout would prefix
it with the DEF directory a second time.

The required project import sequence is:

1. Create a fresh source `pya.Layout` for one project.
2. Read only that project's GDS into the source layout and retain its original
   `source.dbu`.
3. Require exactly one source top cell.
4. Resolve the project cell created in the destination by the integrated DEF.
5. Call `destination_project.copy_tree(source_top)` using an explicit,
   collision-safe cell mapping where required.
6. Verify that physical dimensions in microns are unchanged by the copy and
   that the DEF-created instance remains the sole top-level project instance.

Repeat with a new source layout for every project. Never reuse a source layout
and never infer that all source GDS files use the same DBU.

It contains:

- one `<chip_name>_padring` instance; and
- one transformed instance of each team-prefixed project top cell.

Before copying each isolated project hierarchy into the integrated layout,
recursively inspect every reachable project cell and replace each cell-instance
array with equivalent individual cell instances. Preserve the child cell,
every per-element complex transform (including reflection and rotation), and
instance properties, and verify that the project top-cell physical bounding box
does not change. Record examined-cell, resolved-array, and created-instance
counts plus per-array details in the integration cell-name/DBU report. This
operation applies only to project source hierarchies: do not process the
padring, chip-level hierarchy, post-integration fill cells, or any geometry
shapes. In particular, do not alter arrays or repetitions of shapes.

Apart from resolving project cell-instance arrays, project GDS geometry is not
flattened. Hierarchy is preserved through tapeout export subject to the globally
unique cell-name validation above.

At every physical pad location, add the actual top-level project pin name as a
GDS text object. The name is prefixed with the team code unless it already
starts with that team code case-insensitively. Prefixing uses
`<team_code>_<project_pin_name>`.

The text location is the physical-pad center used by the chip pin CSV. The text
layer/texttype is the I/O-cell Metal5 label layer, default `81/10`, and is
overrideable by command-line or Makefile parameters. The integrated GDS and CSV
must use the same resolved name and coordinates.

DEF-reader-generated top-level pin text on this layer must be suppressed or
removed before inserting the CSV-derived labels. The final top cell contains
exactly one text object per CSV row, at the CSV coordinate; it must not retain
a second DEF-derived copy at the DEF pin-geometry coordinate.

Reject case-insensitive collisions between final top-level project pin names.

## 12. Integrated top-level DEF

The integrated DEF design name is exactly `<chip_name>` and inherits the
chip-wide padring DEF units.

Its DIEAREA is the referenced base-chip DIEAREA. It contains:

- the chip-wide padring as a component;
- one component for each transformed project top cell;
- transformed project pins and blockages required for top-level connectivity;
- physical top-level pad pins corresponding to the chip-wide padring; and
- nets connecting each padring user-facing terminal to its project terminal.

Project component names are deterministic and team-prefixed. DEF and GDS
placement transforms must agree exactly after unit conversion.

The integrated DEF must not silently discard a canonical project blockage or
move a project to satisfy spacing.

Both copied/transformed and newly emitted blockage geometry must use DEF
`RECT` syntax without a `+` prefix, for example:

```def
- PLACEMENT RECT ( x1 y1 ) ( x2 y2 ) ;
- LAYER Metal2 RECT ( x1 y1 ) ( x2 y2 ) ;
```

The full-chip blockage reader must parse this standards-compliant form. It
must not require or generate the invalid legacy form `+ RECT`.

## 13. Structural Verilog

Generate:

1. the structural `<chip_name>_padring` Verilog module; and
2. the structural `<chip_name>` top-level module.

The top-level module instantiates:

- one `<chip_name>_padring` instance; and
- one externally defined project module instance for every project.

The generated output does not emit black-box module declarations or copy user
project module definitions. User project Verilog is supplied externally.

Each project module name uses the case-insensitively team-prefixed integrated
top-cell/module name policy. Each instance name is deterministic and
team-prefixed.

Connections use the resolved participant terminal names from project interface
metadata. Bidirectional pad terminal mappings remain:

```text
I/O-cell Y -> <project-pad>_IN
I/O-cell A -> <project-pad>_OUT
```

Control signals, bus suffixes, power, ground, and analog terminals retain the
existing canonical project-interface rules. Top-level signal names are
team-prefixed unless already prefixed case-insensitively.

Integrated structural Verilog represents top-level signals ending in a
numeric bus select as vectors. Contiguous names `<net>[m]` through `<net>[n]`
appear once in the module port list as `<net>` and are declared using
`inout [m:n] <net>;`, with the larger index first. Individual padring instance
connections continue to select the corresponding vector bit. Scalar signals
and their existing port types are unchanged. Indexed internal wires and user
project instance ports are grouped consistently so the emitted file remains
valid structural Verilog. A scalar/bus name collision or non-contiguous set of
indices is an error.

An input cell's external physical PAD net and project-facing `Y` net must not
be shorted merely because both derive from the same participant pad name. The
external port and GDS label retain `<team>_<pad>`, while the structural wrapper
uses a distinct internal net such as `<team>_<pad>__CORE` to connect padring
terminal `Y` to the project's bare `<pad>` port. Direct power, ground, and
analog pad connections remain intentionally common.

The structural Verilog hierarchy and integrated GDS hierarchy must contain the
same chip, padring, and project instances.

## 14. Pin CSV

Write a CSV with this header:

```text
team_code,project_pin_name,canonical_pad_name,type,x,y
```

For each allocated physical I/O pad:

- `team_code` is the normalized participant team code;
- `project_pin_name` is the final team-prefixed top-level name;
- `canonical_pad_name` is the final physical slot such as `N03` or `E18`;
- `type` is the participant `io_type`;
- `x` and `y` are the physical-pad center in microns.

Pad centers use the existing process-configured marker geometry algorithm, not
LEF macro centers. Names and coordinates must match the GDS text objects.

## 15. Placement and transformation manifest

The machine-readable manifest records at least:

- specification/schema version;
- chip name, base-chip name, resolved base-chip path and hash, DIEAREA, DBU,
  I/O-cell mapping, and minimum gap;
- the resolved origin and size of every selected block variant;
- all resolved input and output paths;
- project team, variant, quadrant, pin count, and measured PR boundary;
- each source GDS DBU, the assembly `0.005`-micron DBU, the destination
  `0.001`-micron DBU, and the verified
  source/destination physical bounding boxes;
- canonical and transformed PR boundaries;
- exact DEF and GDS transforms;
- canonical-to-physical I/O-slot mapping;
- requested and effective per-pad orientation plus pre-/post-flip bounding
  boxes;
- source and final project top-cell names;
- final hierarchy cell-name mapping;
- resolved project-pin names;
- padring break boundaries;
- all validation results; and
- hashes of input YAML, info files, mappings, DEFs, GDS files, and generated
  outputs where practical.

The manifest must be sufficient to reproduce and audit every placement and
name transformation.

## 16. Validation report

Produce a human-readable and machine-readable validation report. At minimum it
reports:

- integration-YAML and base-chip-YAML schema validation;
- base-chip/canonical variant-set agreement and I/O-type allowlist validation;
- artifact discovery and `LAYOUT_FILE` resolution;
- pin-count and variant eligibility;
- PR-boundary origin and size validation;
- project/chip containment;
- pairwise overlap and 10-micron spacing;
- duplicate physical-slot allocation;
- per-pad quadrant/side orientation and bounding-box invariance;
- project pin-name collision checks;
- DEF/GDS/Verilog instance consistency;
- imported hierarchy and exported cell-name uniqueness;
- source-GDS DBU preservation, cross-layout DBU conversion, 0.005-micron DEF
  assembly validation, and final `0.001`-micron GDS DBU validation;
- padring generation and project-boundary breaks;
- GDS text/CSV name and coordinate consistency; and
- output existence and top-cell/module naming.

Any failed mandatory check makes the integration command fail with a nonzero
exit status. Partial outputs must be clearly marked invalid and must not be
presented as tapeout-ready.

## 17. Command-line and Makefile interface

The subsystem has its own CLI entry point or a clearly separated command group.
It accepts:

- integration YAML;
- common project-data root, defaulting to `data`;
- project-artifact root;
- PDK/tool paths;
- output root;
- PR-boundary layer/datatype overrides;
- Metal5 text layer/texttype overrides, default `81/10`; and
- an optional validation-only mode.

Per-project paths are not embedded in the integration YAML. Global roots and
tool settings are overrideable on the command line and in the Makefile.
The base-chip path is normally obtained from the integration YAML; a CLI or
Makefile base-chip-path override may replace only the path used to locate the
file, not individual values within it, and the resolved override must be
recorded in the manifest.

The normal build performs validation before expensive padring or GDS work and
validates the final exported artifacts again afterward.

A separate batch project-DEF command accepts an integration YAML and generates
canonical project DEF artifacts for every distinct team named by that file.
It uses the common downloaded data root and each project's configured GDS,
delegates to the same measurement and minimal-variant selection flow as the
single-project Makefile target, and applies one consistent set of PDK, padring,
KLayout, template, DBU, and output-root options to the complete batch. A failed
project makes the batch command return nonzero and identifies the failing build.

## 18. Initial implementation boundaries

The first implementation includes the outputs and checks defined above. It does
not include:

- automatic relocation to repair overlap or spacing failures;
- arbitrary rotations beyond the four defined quadrant transforms;
- per-project path overrides inside integration YAML;
- flattening participant GDS hierarchies;
- synthesized black-box declarations for user modules; or
- support for a project appearing multiple times in one chip.

These require explicit future specification changes.

## 19. Integrated device-level LVS

### 19.1 Scope and authoritative LVS implementation

The integration subsystem shall generate the local source tree and hierarchical
`lvs_config.json` files needed to run device-level LVS between the integrated
GDS and the generated structural Verilog hierarchy.  It shall also provide a
command that invokes the LVS run and reports its result.

The authoritative LVS implementation is
[`d-m-bailey/extra_be_checks`](https://github.com/d-m-bailey/extra_be_checks),
checked out from the `wafer.space-run1` branch.  Its checkout directory is
`LVS_ROOT`.
If no checkout is available at the configured location, the command shall clone
that repository and branch.  An existing directory must not be deleted or
silently replaced.  An existing checkout must be validated for the expected
repository and branch; a mismatch is an error with corrective instructions.

The integrated top-level configuration shall include
`$LVS_ROOT/tech/$PDK/lvs_config.chipathon_io.json`.  That file is responsible for the
standard-cell and GF180 I/O device-level netlists, so the generated top-level
configuration must not add those PDK netlists separately.  A missing file is a
fatal configuration error.

### 19.2 Inputs

The LVS flow consumes:

- the integration YAML and its project list;
- the existing `repo.list` team-to-`owner/repository` mapping;
- `data/<team>/info.yaml` and `data/<team>/lvs_config.json`;
- the integrated GDS;
- the generated chip-level and padring structural Verilog;
- each project's downloaded SPICE and/or Verilog netlists; and
- the configured `LVS_ROOT`, common data root, PDK, work, log, signoff, and
  output roots.

Team lookup remains case-insensitive and uses the canonical team code selected
by integration.  Every integrated project must have exactly one repository
mapping.  Missing or ambiguous mappings are errors.

### 19.3 Unified project download stage

GDS and netlist acquisition must be one repository-list download operation, not
independent GDS and LVS download workflows. The old external
`download_chipathon_gds_v2_lfs.py` program is replaced by a downloader inside
the `chipathon2026-system` package and is no longer part of the documented or
invoked workflow. The downloader does not consume an integration YAML. For
every team/repository entry in `repo.list`, the same invocation shall download:

- `info.yaml`;
- the optional export-control document named by `project.export_control` in
  that `info.yaml`;
- the `lvs_config.json` named by `project.lvs_config`, saved below
  `data/<TEAM>` at that same repository-relative path;
- the GDS named by the resolved `LAYOUT_FILE`;
- every nonempty path in `LVS_SPICE_FILES`; and
- every nonempty path in `LVS_VERILOG_FILES`.

Both a JSON string and a JSON list are accepted for either source-file field.
Empty strings are ignored.  Variables defined by the project configuration are
resolved before repository paths are selected.  `$UPRJ_ROOT` denotes the root
of that project's source repository during download.  Any other unresolved
variable in a downloadable path is an error.

`LVS_SPICE_FILES_TO_FIX` is deprecated. If it contains any nonempty string,
whether supplied directly or in a list, project download and LVS-environment
generation must reject that project with a clear configuration error. A
missing key, an empty string, or an empty list is accepted but produces no
downloaded source and is omitted from generated configurations.

Within `lvs_config.json`, a file path beginning with `./` is equivalent to the
same path beginning with `$UPRJ_ROOT/`. This applies to `LAYOUT_FILE` and every
participant source-file field consumed by the downloader and generated LVS
configuration. For example, `./verilog/gl/top.v` resolves to
`$UPRJ_ROOT/verilog/gl/top.v`. A bare relative path without the leading `./`
retains its existing meaning and is not implicitly converted.

Ordinary GitHub files and Git LFS pointers are supported for both layout and
netlist data.  Every transfer is checked for HTTP success; LFS objects are
additionally checked for declared size and SHA-256 identity.

When `project.export_control` is present, it must be a nonempty
repository-relative path to one document in the same project repository. The
path may begin with `$UPRJ_ROOT/` or `${UPRJ_ROOT}/`; this prefix denotes the
repository root and is removed before resolving the repository-relative path.
The same normalization applies to `project.lvs_config` in `info.yaml`. Any
other unresolved path variable is invalid. The
document is downloaded from the same immutable revision as the project's other
artifacts. Its local destination is the shared export-control directory below
the data root, and its basename is prefixed with the canonical team code:

```text
<data_root>/export_control/<TEAM>_<source-basename>
```

For example, `project.export_control: docs/export.pdf` for team `A01` is saved
as `data/export_control/A01_export.pdf`. An absent key means that project has no
export-control document to download. A present value of any other type, an
empty value, an absolute or escaping path, or a missing document is an
individual-project failure. If the document was downloaded successfully but
that project later fails for another reason, retain the prefixed export-control
document alongside the project tree preserved under the `_failed` name defined
below. The download manifest records the source and destination when present.
The corresponding failure entry also lists every retained export-control local
path.

The downloader prints progress before every file transfer. Each message
identifies the team, repository and immutable revision, repository-relative
source path, and final local destination. Output is flushed so progress remains
visible during long GDS and Git LFS transfers.

The downloader performs advisory LVS-source checks without rejecting the
project. Flag a SPICE source as a layout-extracted netlist when its first line
states that it was created from an `.ext` file. Flag a Verilog source as
non-structural when comment/string-stripped source contains an `always`,
`always_comb`, `always_ff`, or `always_latch` statement, or when a continuous
`assign` right-hand side is not a single net reference (optionally with bit or
part selects). Simple net-to-net alias assignments are structural and are not
flagged. For Verilog sources, use `STD_CELL_LIBRARY` from the project
`lvs_config.json` to recognize instances whose cell name begins with
`<STD_CELL_LIBRARY>__`. Require every such instance to have explicit named
`.VDD(...)` and `.VSS(...)` connections. Flag each instance missing either
connection; positional standard-cell connections are also flagged because
their supply connectivity cannot be verified. Print each finding as a warning, attach structured finding codes and
messages to the source and project records in the download manifest, and add a
warning containing the repository-relative source path to `download.report`.
Warnings do not move the project to the failed directory or stop other
downloads.

Repository probing assumes the branch is `main`. The downloader first requests
`info.yaml` from `main` without querying the GitHub repository metadata API.
Only when `main/info.yaml` is missing may it discover a different default
branch, using the Git remote symbolic `HEAD`; it must not use a per-repository
GitHub API request for the normal path. The selected branch is then resolved to
one immutable commit before downloading the project artifact set.

Except for the deliberately collected and team-prefixed export-control
documents, downloaded project artifacts preserve their full
repository-relative paths below one common root:

```text
<data_root>/<TEAM>/info.yaml
<data_root>/export_control/<TEAM>_<project.export_control basename>
<data_root>/<TEAM>/<project.lvs_config repository-relative path>
<data_root>/<TEAM>/<LAYOUT_FILE repository-relative path>
<data_root>/<TEAM>/<LVS source repository-relative path>
```

For example, a participant layout referenced as
`$UPRJ_ROOT/final/gds/chip_top.gds` and netlist referenced as
`$UPRJ_ROOT/final/pnl/chip_top.pnl.v` are stored as:

```text
data/A01/final/gds/chip_top.gds
data/A01/final/pnl/chip_top.pnl.v
```

GDS, LVS configuration, and netlist files are not flattened, renamed, or
copied into separate GDS and netlist trees. Within generated configurations,
`<TEAM>_ROOT` is the absolute path to
`<data_root>/<TEAM>`, so the repository-relative suffix remains unchanged.

Relative `include` directives inside SPICE or Verilog source files are not
supported as a means of discovering additional files.  Every required source
file must be listed by the project LVS configuration.  Preserving directories
is required to avoid basename collisions and to provide deterministic source
provenance.

If `data_root` exists when the command starts, the downloader asks for
confirmation to remove and recreate the complete directory. Declining aborts
without changing it. A `--yes` option may provide confirmation for unattended
use. The downloader rejects unsafe roots such as the filesystem root, the
current working directory, symlinks, and non-directory paths. If `data_root`
does not exist, it is created automatically without prompting.

To avoid filesystem races from tools that recreate metadata such as macOS
`.DS_Store`, replacement first atomically renames the existing data directory
to a unique hidden retirement path and then recursively deletes the renamed
tree. If deletion fails, the downloader restores the old directory when
possible and aborts before downloading. It then creates the new `data_root`.

After this initialization, each downloaded file is written immediately to its
final repository-relative location. The downloader must not retain the complete
multi-project artifact set in memory or defer all filesystem output until every
repository has been downloaded. Consequently, interruption or a failed
transfer may leave a visibly partial new data tree; a later invocation must
confirm removal of that tree before retrying. A malformed, duplicate, or
unknown repository-list entry is a command-level error.

Any expected failure while downloading or validating an individual project is
isolated to that project. This includes malformed YAML or JSON, missing files,
HTTP and Git failures, invalid configuration, unsupported relative includes,
and local file-write errors. The downloader prints a concise team-qualified
error rather than a Python traceback and atomically renames an existing partial
`<data_root>/<TEAM>` tree to `<data_root>/<TEAM>_failed`. This preserves the
downloaded files for diagnosis while ensuring integration cannot consume them
as successful project data. The manifest records the failure reason and failed
directory path, and the downloader continues with the remaining repositories.
If failure occurs before the team directory is created, no empty failed
directory is required. The command exits nonzero after completing the other
downloads.

At the end of the operation, the downloader prints the number of successful
and failed projects. It also writes `data_root/download.report` alongside
`download_manifest.json`; `--report PATH` overrides the report destination.
The UTF-8 report preserves the legacy downloader grammar: each record starts
with `TEAM: owner/repository`. Successful records contain indented `info.yaml`,
`TOP_LAYOUT`, and `GDS saved` fields. File paths are relative to the project directory and `TOP_LAYOUT`
is the resolved configuration value, also recorded as `top_layout` in the
JSON manifest. Failed records contain an indented `ERROR` field and never
`GDS saved`, even if a partial GDS exists. Multiline errors are flattened to
one line. Records follow repository-list order, interleaving successful and
failed designs, followed by `Successful: N` and `Failed: N` summary lines.
The manifest records this order in `repository_order`. Every record includes
`info.yaml`: the project-relative saved path, including the relocated failed-project
path after subsequent errors, or `none` if no file was saved. Failed manifest
entries retain the saved path in `info.local_path`, or `info: null`.
All saved file fields (`info.yaml`, `lvs_config`, `export_control`, `GDS saved`)
are relative to `data_root/TEAM` (or `data_root/TEAM_failed` for failed designs).
A `Data root: path` header identifies the data root relative to the report's
directory; the manifest records its absolute `data_root` separately. Shared
export documents use `../export_control/filename`. The audit uses the header
and team code to resolve paths, while retaining support for legacy reports.
All saved file fields
append `: ` and the saved file's 64-digit hexadecimal SHA-256 checksum to the
project-relative path, including files retained after project failure. Status values
such as `none`, `unknown`, `invalid: value`, and `NOT FOUND: filename` have no
checksum. Audit consumers must accept both this form and legacy plain paths,
stripping only a terminal colon followed by a 64-digit hexadecimal checksum
before resolving a file path.
Every record also includes `lvs_config` and `export_control`:
downloaded files use project-relative paths, including relocated failed-project files.
An absent export-control declaration is `none`; a declared document that cannot
be retrieved is `NOT FOUND: filename`, retaining the project failure behavior.
Unavailable declared LVS configurations likewise use `NOT FOUND: filename`.
Metadata not yet read is `unknown`, and invalid export-control declarations
use `invalid: value`. Failure records retain these reporting fields in the
manifest as `report_fields`.

The report is written after all projects are processed, including partial
success runs; a report-write error is a command failure. Progress output
remains separate. Existing audit scripts must be able to consume this report
without modification.

The downloader prints the number of successful
and failed projects, followed by every failed project code and its recorded
reason. The final summary also reports total elapsed wall-clock download time
in `HH:MM:SS.mmm` form, including when a command-level error aborts the run.
Timing begins only after the user accepts data-directory removal when a prompt
is required; time spent waiting for confirmation is excluded. Without a
prompt, timing begins immediately before data-root initialization.

There shall be one canonical integration command and Makefile target for this
unified download. No separate GDS-only downloader is used by integration or
audit commands. The manifest records one resolved revision per project and
applies it to all files for that project; mixing files from different revisions
is an error.

Full-chip integration and audit commands subsequently select only the teams
named by their integration YAML from this complete downloaded snapshot.
Projects that are not part of a particular chip remain downloaded and
available for other integrations.

### 19.4 Rewritten project configurations

The downloader preserves the selected configuration byte-for-byte below
`data/<TEAM>` at the repository-relative path named by `project.lvs_config`.
It must not rewrite `UPRJ_ROOT` or otherwise modify the downloaded file.
During integration, generate a derived configuration named
`<TEAM>_lvs_config.json` below the integration LVS configuration directory.

Every source path rooted at `$UPRJ_ROOT` is rewritten to the corresponding
team-root variable while preserving the repository-relative suffix.  For
example:

```text
$UPRJ_ROOT/team_src/magic/chip_top_golden.spice
```

becomes:

```text
$A01_ROOT/team_src/magic/chip_top_golden.spice
```

The rewritten path must resolve to a downloaded regular file. Each derived
project configuration defines its own `<TEAM>_ROOT` as its first key, before
any setting that can reference it. The chip-level configuration and generated
environment file do not define project-root variables.

Project extraction and comparison settings required by that project, including
`EXTRACT_FLATGLOB`, `EXTRACT_ABSTRACT`, `LVS_FLATTEN`, `LVS_NOFLATTEN`, and
`LVS_IGNORE`, are preserved as cell-name/pattern lists and must never be
resolved or validated as filesystem paths. Only `LVS_SPICE_FILES` and
`LVS_VERILOG_FILES` receive source-file existence validation. Preserve all
nonempty scalar project-run values, including `TOP_SOURCE`, `TOP_LAYOUT`, and
`LAYOUT_FILE`, in each generated project configuration so it can drive a
standalone extraction. Rewrite project-root references in those values to the
corresponding team-root variable. The chip configuration lists project
configurations in `INCLUDE_CONFIGS` before declaring its own top-level scalar
values, so the chip's `TOP_SOURCE`, `TOP_LAYOUT`, and `LAYOUT_FILE` overwrite
the included project values and remain authoritative for full-chip LVS.
The derived project files act as hierarchical source/configuration fragments;
the generated chip-level file owns the final integrated layout and top-cell
settings.

When generating a derived project configuration, namespace each nonempty
`EXTRACT_FLATGLOB` entry that does not begin with `*` by prepending the
integrated project-cell prefix `<TEAM>__`, even when the entry already begins
with that text, because layout integration applies the namespace prefix
unconditionally. Entries beginning with `*` remain unchanged as explicitly
global patterns. Thus `macro*` for project `A01` becomes `A01__macro*`,
`A01__macro*` becomes `A01__A01__macro*`, and `*macro*` remains unchanged.
This prevents ordinary project flatten patterns from matching another
project's cells.

Derived project configurations preserve every nonempty original setting,
including recognized and unrecognized scalar, list, boolean, numeric, and
object-valued settings. Empty settings may be omitted. Any `UPRJ_ROOT`
reference in a preserved setting is rewritten to the corresponding
project-local `<TEAM>_ROOT`; only source-list paths are subject to local-file
existence validation.

### 19.5 Integrated top-level configuration

Generate an authoritative chip-specific configuration at
`build/integrated/lvs/<chip_name>_lvs_config.json`, hierarchically including
in deterministic order:

1. `$LVS_ROOT/tech/$PDK/lvs_config.chipathon_io.json`; and
2. one derived `<TEAM>_lvs_config.json` for every integrated project.

It shall set `TOP_SOURCE` to the integrated chip name and `TOP_LAYOUT` to the
fill-free `<chip_name>_lvs` cell,
`LAYOUT_FILE` to the integrated GDS, and add the generated padring and chip-level
structural Verilog in leaf-to-root order.  Project netlists precede the padring
and chip-level wrappers.  The emitted configuration must contain no unresolved
project-root variables and every referenced local file must exist before LVS
is started.

Before LVS, normalize every `ppolyf_u` SPICE instance whose name starts with
`R`, irrespective of its containing subcircuit. Prefix the instance name with
`X`, rename a `W` parameter to `r_width` and an `L` parameter to `r_length`
when present, and change the third terminal from `VSS` to `VDD` only when that
terminal is exactly `VSS` (case-insensitive). Preserve all other terminals and
parameters. Do not modify downloaded data. Write a generated
source copy below `LVS_BUILD_ROOT/sources/<TEAM>`, make the derived project
configuration reference that copy, and record source/generated hashes and the
replacement count in the chip LVS manifest. Print one progress message for each
updated subcircuit, including its source and generated file paths.

Also normalize old-format `cap_nmos_03v3_b` instances in every SPICE
subcircuit. When an instance name starts with `C` and the instance has both `W`
and `L` parameters, prefix its instance name with `X`, rename `W` to `c_width`,
and rename `L` to `c_length`. Preserve both terminals and every other parameter.
Use the same generated-copy, manifest, and progress-message behavior as the
secondary-ESD normalization.

Apply the same capacitor conversion to old-format `cap_mim_2f0fF` instances:
when a `C` instance has both `W` and `L`, prefix its name with `X` and rename
those parameters to `c_width` and `c_length`. Preserve all other parameters,
including multiplicity. Also prefix every SPICE device-instance name whose
first non-whitespace character is `M` with `X`, preserving the rest of the
line. Do not treat comments or directives such as `.model` as instances. Use
the same generated-copy, manifest, and progress-message behavior.

The top-level `LVS_NOFLATTEN` list shall contain the final integrated top-cell
name of every project, in integration-project order. Use the renamed wrapper
top when integration has prefixed a source top with its team code.

The derived project configurations, rather than the top-level configuration or
environment script, define the `<TEAM>_ROOT` values. This keeps each project
configuration self-contained for extraction while preserving repository-relative
suffixes after `$UPRJ_ROOT` is rewritten to `$<TEAM>_ROOT`.

Do not generate a shared `build/integrated/lvs_config.json`. Multiple chips may
share `build/integrated`, so manifests and LVS execution must use the
chip-specific configuration.

### 19.6 Renamed project-top wrappers

If integration changed a project's layout top-cell name to enforce the
team-prefix rule, LVS shall use a generated source wrapper with the same final
name rather than editing the participant's downloaded netlist.  The wrapper
instantiates the participant's original top module or subcircuit and preserves
the exact terminal names and order required by the source format and project
interface metadata. Verilog wrappers also preserve each source port's
direction, signedness, and packed bus dimensions; they must not coerce the
interface to scalar `inout` declarations. No wrapper is generated when source and integrated layout
top names already agree.

Generated wrapper names, wrapped source names, source file, language, and port
mapping are recorded in the LVS manifest.  Failure to find exactly one source
definition for the expected project top is an error. Match the complete
Verilog module or SPICE subcircuit identifier; a subordinate name beginning
with the top name, such as `E03_macro` for top `E03`, is not a top definition.

### 19.7 Cross-project source-name validation

Before LVS, parse all downloaded and generated source definitions and construct
a case-sensitive name-to-project ownership table.  If the same non-standard
module, subcircuit, or model name is defined by more than one project, report
every owner and source location and fail before comparison.  This includes
conflicting subordinate-cell names, not only project tops.

Repeated standard-cell definitions are permitted silently.  A definition is a
standard cell when it belongs to a standard-cell library identified by the
project configurations or by `lvs_config.chipathon_io.json`; GF180 standard-cell naming
alone may be used only when it agrees with those configured libraries.  I/O
cells and arbitrary participant cells are not implicitly covered by this
exception.

### 19.8 LVS environment setup

The integration program, rather than the user, is responsible for constructing
the LVS runtime environment. Configuration generation shall emit a sourceable
POSIX shell file named `<chip_name>_lvs.env`. The LVS runner shall construct and
pass the identical environment directly to `run_full_lvs`; sourcing the file
manually is optional and must produce the same values.

The environment file shall export at least:

- `LVS_ROOT`, resolved to the validated `extra_be_checks` checkout;
- `PDK_ROOT` and `PDK`;
- `WORK_ROOT=$HOME/work/<TOP_SOURCE>`,
  `LOG_ROOT=$HOME/logs/<TOP_SOURCE>`, and
  `SIGNOFF_ROOT=$HOME/signoff/<TOP_SOURCE>`, where `<TOP_SOURCE>` is replaced
  by the actual integrated source-top name and never includes the layout-only
  `_lvs` suffix;
- `INTEGRATION_ROOT`, containing the integrated GDS and generated top-level and
  padring Verilog;
- `LVS_BUILD_ROOT`, containing generated LVS configurations and wrappers.

For extraction, additionally set `EXT_DIR=$WORK_ROOT/ext`, `CIFIN_STYLE=` and
`EXTRACT_STYLE=` explicitly.

All emitted values must be shell-quoted safely. Environment files must not
contain authentication tokens or inherit unrelated project-root variables.
Required directories are created before execution. Existing caller values for
these variables must not silently override the generated values; explicit CLI
or Makefile path options are resolved first and then written into the generated
environment.

Before invoking LVS, validate the environment by processing the generated
top-level configuration through `$LVS_ROOT/set_lvs_env.py`. Any undefined
variable, missing included configuration, missing source/layout file, or
disagreement between the environment file and direct runner environment is a
fatal preflight error.

The environment path, effective values, selected PDK, and hashes of the
generated environment and configuration files are recorded in the LVS
manifest. Because the environment contains machine-local absolute paths, it is
a generated build artifact and not an input committed as portable project
configuration.

### 19.9 Execution, outputs, and safety

Successful full-chip integration always generates the LVS configurations,
wrappers, manifest, and environment as integration outputs. There is no
separate command or Makefile target for LVS-environment or configuration
generation. The user-facing flow provides a project-data download command, the
full-chip integration command, and an LVS-run command. The run stage consumes
the artifacts already emitted by integration and the exact project files under
`data_root` that integration validated. It must not download, replace, or
otherwise mutate project input data. Project acquisition remains exclusively a
separate pre-integration operation. The run stage performs extraction and
comparison separately. Extraction is complete only when nonempty
`<TOP_LAYOUT>.layout.spice` and `<TOP_LAYOUT>.ext` (or `.ext.gz`) exist and the
SPICE file contains an ordered top-level `.subckt`/`.ends` pair. Missing or
incomplete output always invokes
`$LVS_ROOT/run_extract <generated-chip-lvs-config>`; a skip request is ignored
with a warning. For complete output, compare the extracted-netlist timestamp
with `LAYOUT_FILE`. When the netlist is older, extract by default but allow
`--skip-extraction`, printing a stale-extraction warning. When it is newer than
or the same age as the layout, reuse it by default but allow
`--force-extraction`, printing a forced-extraction warning. The switches are
mutually exclusive. Then invoke `$LVS_ROOT/check_extraction $WORK_ROOT/ext`.
Before making this extraction decision, delete `$WORK_ROOT/layout.cells` if it
exists. This forces `run_extract` or `run_full_lvs --noextract` to regenerate
the layout hierarchy list rather than accepting stale integration data.

Parse the merge-short report for `<TOP_LAYOUT>` into separate short groups.
Before editing `$EXT_DIR/<TOP_LAYOUT>.layout.spice`, inspect
`$EXT_DIR/<TOP_LAYOUT>.org.layout.spice`. If the backup is missing, create it
from the current layout SPICE file. If `<TOP_LAYOUT>.ext` is newer than the
backup, a new extraction occurred, so replace the backup with the fresh layout
SPICE file. Otherwise restore the layout SPICE file from the backup before
repairing it. For each reported group, add every dropped port to the
top `.subckt` port list and insert a uniquely named zero-ohm resistor from each
added port to an existing port in the same group immediately before the top
`.ends`. Never join separate report groups.

After repair, invoke
`$LVS_ROOT/run_full_lvs --noextract <generated-chip-lvs-config>`. Every command
uses the complete generated environment described above and returns nonzero
for any prerequisite, download, environment preflight, configuration,
extraction, collision, or LVS comparison failure.

Outputs include:

- the generated chip and per-project LVS configurations;
- the generated sourceable LVS environment file;
- any generated project-top wrappers;
- a download/configuration manifest containing repositories, branch/revision,
  the branch-tip commit date obtained through Git without a hosting API,
  remote paths, local paths, sizes, and hashes;
- the exact effective command and environment roots;
- extraction and Netgen logs;
- the device-level LVS report; and
- a concise machine-readable and human-readable pass/fail summary.

No downloaded participant source is modified in place.  A failed run retains
diagnostic outputs but must mark them invalid and must not report the integrated
design as LVS-clean.

Project DEF geometry and selectable variants are loaded from the repository-root
`blocks.data` by default. `Makefile.fullchip` and `Makefile.padframe` shall
expose a `BLOCK_DATA` override and pass it to the integration process before
Python imports the block table. `BLOCK_DATA` is the sole public Make interface;
the internal environment variable used to transport it into Python shall not
act as a second Make override. Digital projects first check width and height, falling back to
measured bounding-box area strictly below 90% of usable `Area` only when
dimensions do not fit. Pin capacity always applies; other block types retain
dimension checks only. Endpoint requirements and minimum-area selection
still apply. The measurement JSON supplies `block_type`.
When D or B-family variants are selected, also generate the next larger fitting
E-family or C-family variants, respectively, by usable area, including all ties.
These alternatives must meet the same fit and pin requirements. A lack of
fitting non-corner alternatives does not invalidate the corner selection.
For selected BVE or BHE variants, also generate A when it meets the same fit
and pin requirements, in addition to C-family alternatives, without duplicates.

Project DEF geometry and selectable variants are loaded from the selected
`blocks.data` TSV as specified in ChatGPT_spec.md section 24.1. Base-chip YAML
geometry remains explicit and must include all variants from the table.
