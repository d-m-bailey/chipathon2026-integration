# Chipathon 2026 Integration Specification

> **Normative authority:** This file is the sole normative specification for the
Chipathon 2026 integration system. README files provide operational guidance,
and tests verify this specification; neither independently defines requirements.

The specification covers project metadata, padframe and project-DEF generation,
full-chip integration, downloads, audits, generated netlists, and LVS.

## Part I — Padframe and project integration requirements

### **1\. Objective**

Develop a Python-based integration system for the 2026 SSCS Chipathon using the GF180MCU process.


The system must:

1\. Read each project's info.yaml.

2\. Locate the project's existing lvs\_config.json.

3\. Use the existing cf-precheck lvs\_config.json format without redefining it.

4\. Read the project's I/O pin definitions from info.yaml.

5\. Convert those pin definitions into GF180MCU I/O pad cells.

6\. Generate a YosysHQ padring configuration from a fixed physical padframe template.

7\. Generate the project-side DEF / virtual padframe used as an implementation constraint.

8\. Allow a completed project to be transformed into any valid physical block location on the final die without rerouting its project-side interface.

9\. Ultimately generate the final top-level padframe and project placement.

The target I/O library is:

gf180mcu\_fd\_io

The padring generator is:

https://github.com/YosysHQ/padring

### **2\. Existing lvs\_config.json**

The lvs\_config.json format is already defined by cf-precheck. Do not create a new format.

The authoritative specification is the existing ChipFoundry cf-precheck documentation.

info.yaml identifies the file as:

project:
  lvs\_config: "lvs\_config.json"

or, if stored elsewhere:

project:
  lvs\_config: "lvs/my\_design/lvs\_config.json"

The parser must therefore access:

config\["project"\]\["lvs\_config"\]

or defensively:

config.get("project", {}).get("lvs\_config")

The integration program then reads the referenced lvs\_config.json.

The existing configuration contains the layout information such as:

TOP\_LAYOUT
LAYOUT\_FILE

and other cf-precheck parameters.

Variable references such as:

$TOP\_SOURCE
${TOP\_SOURCE}
$UPRJ\_ROOT

may need to be resolved according to the existing precheck conventions.

### **3\. info.yaml pin specification**

The participant-facing YAML must remain simple.

Example:

project:
  title: "Example Project"
  team: "Example Team"
  description: \>
    Example project.
  lvs\_config: "lvs\_config.json"

pins:
  \- name: reset\_n
    io\_type: input\_cmos

  \- name: clock
    io\_type: input\_schmitt

  \- name: gpio0
    io\_type: bidirectional

  \- name: high\_drive\_gpio
    io\_type: bidirectional\_24ma

  \- name: "sensor\[0\]"
    io\_type: analog
    secondary\_esd: true

Each pins: entry represents exactly one physical I/O cell.

The order of entries in pins: is significant.

pins:
  \- name: first\_pin
    io\_type: bidirectional

  \- name: second\_pin
    io\_type: bidirectional

This means first\_pin is assigned to the first available physical project pad slot and second\_pin to the next one.

### **4\. Pin-name quoting**

Simple pin names do not require quotes:

\- name: reset\_n
  io\_type: input\_cmos

Pin names containing punctuation should preferably be quoted:

\- name: "data\[7\]"
  io\_type: bidirectional

This is especially important when YAML flow syntax is used:

\- { name: "data\[7\]", io\_type: bidirectional }

because this is invalid or ambiguous:

\- { name: data\[7\], io\_type: bidirectional }

Block-style YAML is preferred.

### **5\. Supported io\_type values**

The integration system maintains the mapping from user-facing io\_type to GF180 I/O cell.

Initial mapping:

| io\_type | GF180 cell |
| :---- | :---- |
| input\_cmos | gf180mcu\_fd\_io\_\_in\_c |
| input\_schmitt | gf180mcu\_fd\_io\_\_in\_s |
| bidirectional | gf180mcu\_fd\_io\_\_bi\_t |
| bidirectional\_24ma | gf180mcu\_fd\_io\_\_bi\_24t |
| analog | gf180mcu\_fd\_io\_\_asig\_5p0 |
| power | gf180mcu\_fd\_io\_\_dvdd |
| ground | gf180mcu\_fd\_io\_\_dvss |

The mapping must be maintained in the integration code rather than duplicated in every user's YAML.

### **6\. Output-only signals**

A separate output-only io\_type is not required unless a distinct physical GF180 I/O cell is later selected.

Normal digital outputs may use:

gf180mcu\_fd\_io\_\_bi\_t
gf180mcu\_fd\_io\_\_bi\_24t

with the project itself driving the I/O-cell control terminals appropriately.

The integration system must not synthesize output-enable logic on behalf of the project.

### **7\. Pad control signals belong to the project**

All functional and control inputs of an I/O cell are the responsibility of the project.

Examples include, where applicable:

OE
IE
PU
PD
CS
SL
PDRV0
PDRV1

and similar I/O-cell control terminals.

The integration layer must not automatically generate:

* pull-up control logic;
* pull-down control logic;
* output-enable control;
* input-enable control;
* slew-rate control;
* drive-strength control;
* POR control;
* startup logic.

The generated project DEF must expose the necessary project-side connections for the chosen physical I/O cell.

The exact terminal list must come from the authoritative GF180 cell definitions.

### **8\. Analog pins**

An analog pin requires only its name and `io_type: analog`:

\- name: ain
  io\_type: analog

The `secondary_esd` field is no longer required and does not affect the
perimeter I/O cell, which remains `gf180mcu_fd_io__asig_5p0`. For compatibility
with existing project metadata, an optional boolean `secondary_esd` field may
be present on an analog pin; it is retained as inert metadata and must not
change validation, pad mapping, or analog pin categorization. The field is not
valid on non-analog pin types.

### **9\. Power architecture**

The intended system architecture is:

* common chip-wide VSS/ground;
* independent positive supply domains for individual projects or project blocks.

The purpose of separate positive supplies is to prevent a failed or shorted project from disturbing the other projects on the die.

Do not assume a common VDD or VDDIO across all projects.

Shared digital inputs across independently powered project domains are therefore not part of the baseline architecture.

### **10\. Physical die padframe**

The die has 88 physical I/O positions, with 22 pads per side.

Use immutable physical slot names.

N01 ... N22
E01 ... E22
S01 ... S22
W01 ... W22

For the left and right sides, numbering is explicitly defined from bottom to top:

W01 \= bottom-most left pad
W22 \= top-most left pad

E01 \= bottom-most right pad
E22 \= top-most right pad

The top/bottom numbering direction should likewise be explicitly documented in the physical template rather than inferred from clockwise/counter-clockwise terminology.

Physical slot names should remain constant even if the cell occupying the slot changes.

For example, W13 always means the same physical pad location.

### **11\. Dynamic power/ground groups**

E11, E12, W11, and W12 are ordinary project pad slots. They have no default or
fixed ground-pad assignment, are not owned by the integration template, and
may receive any participant pad type permitted at another ordinary slot. No
invariant break is attached to any of these four locations.

Every allocated project I/O sequence is enclosed by breaks: one break occurs
immediately before its first I/O cell and another immediately after its last
I/O cell. Within that sequence, pads are scanned in physical allocation order
while maintaining a power count and a ground count for the current group. A
break is inserted immediately before a power pad if the group already contains
one power pad, or immediately before a ground pad if the group already contains
one ground pad. Inserting any break resets both counts to zero before processing
the next pad.

Consequently every group delimited by breaks must contain exactly one power pad
and exactly one ground pad. Signal and analog I/O cells may occur anywhere
between them. For example:

```text
BREAK, ground, ..., power, ..., BREAK, power, ..., ground, ..., BREAK
```

Generation must fail if the first/last boundaries or the repeated-supply rule
would leave a completed group without exactly one power and one ground pad.
DVDD pads inherently divide the VDD/DVDD rails into distinct electrical
segments.

Additional gf180mcu\_fd\_io\_\_brk5 cells are generated dynamically:

* immediately before the first I/O pad allocated to each project;
* immediately after the final I/O pad allocated to each project;
* immediately before a power pad when the current region already contains a
  project power pad;
* immediately before a ground pad when the current region already contains a
  project ground pad.

All break placement belongs in the template-transformation logic because
project extent and participant power/ground-pad order come from info.yaml. A break cell
is auxiliary physical geometry: it is not one of the 88 immutable I/O slots, it
does not consume a participant pin, and it must not appear in the pad-center CSV.

At every fixed or dynamic break boundary, `brk5` replaces all `fill5` filler
cells in that gap; it is not added alongside them. The padring configuration
language provides separate default filler families and a parameterless break
directive. The resulting sequence is conceptually:

```text
FILLER gf180mcu_fd_io__fill5 ;
BREAKFILLER gf180mcu_fd_io__brk5 ;

PAD <preceding-io> ... ;
BREAK ;
PAD <following-io> ... ;
```

`BREAK ;` preserves the ordinary automatically calculated gap width but fills
the complete gap using only the `BREAKFILLER` family. It must not introduce an
additional cell or fixed space, and no default `FILLER` cell may occur in that
gap. For example, a 25-micron gap uses five `brk5` cells.

### **12\. Quadrant placement**

Projects are placed in die quadrants.

Each block type has a canonical floorplan.

A participant implements against the canonical floorplan. A final project placement elsewhere on the die is a geometric transformation of that canonical placement.

This allows the same project layout to be placed in multiple legal locations while preserving alignment between:

* project-side interface;
* I/O cells;
* final padframe.

The canonical user DEF should be generated as though the project occupies the designated canonical position, currently the upper-left valid location.

### **13\. Project block types**

Current planned block configurations are:

| Block | Area | Physical pad/interface sites | Possible locations |
| :---- | :---- | :---- | :---- |
| A | 1/4 die | 22 | 4 |
| B | 1/8 die | 16 | 4 |
| C | 1/8 die | 6 | 8 |
| D | 1/16 die | 10 | 4 |
| E | 1/16 die | 6 | 8 |

Every listed physical pad/interface site is available for participant mapping,
including power and ground pads declared by the participant. There are no
template-reserved VSS sites to subtract from a block's pin capacity.

The exact allocation for each block type should be encoded explicitly rather than inferred mathematically.

### **14\. Canonical A-block pin sequence**

The definitive A variant has these 22 ordered participant-configurable
positions:

```text
A_SLOTS = [
    "W12", "W13", "W14", "W15", "W16", "W17",
    "W18", "W19", "W20", "W21", "W22",
    "N01", "N02", "N03", "N04", "N05", "N06",
    "N07", "N08", "N09", "N10", "N11",
]
```

The exact edge numbering direction is fixed by the production 88-pad template.
The corresponding configurable lists for every other definitive variant are
the complete ordered slot lists in section 24.1. These lists are authoritative
for padring generation; no fixed supply positions are removed from them.

### **15\. YosysHQ padring configuration**

Use the existing padring .cfg itself as the physical template.

Do not create a redundant YAML representation of:

* chip AREA;
* GRID;
* corners;
* pad side;
* pad ordering;
* FLIP;
* spacing;
* fillers.

The template already contains this information.

Example:

DESIGN workshop\_padring;

AREA 2935 2935;

GRID 0.005;

CORNER CORNER\_1 SE gf180mcu\_fd\_io\_\_cor ;
CORNER CORNER\_2 SW gf180mcu\_fd\_io\_\_cor ;
CORNER CORNER\_3 NE gf180mcu\_fd\_io\_\_cor ;
CORNER CORNER\_4 NW gf180mcu\_fd\_io\_\_cor ;

FILLER gf180mcu\_fd\_io\_\_fill5 ;

PAD N01 N gf180mcu\_fd\_io\_\_asig\_5p0 ;
PAD N02 N gf180mcu\_fd\_io\_\_asig\_5p0 ;
...

The template is the physical source of truth.

The production template must contain exactly 88 ordinary PAD entries: N01...N22,
E01...E22, S01...S22, and W01...W22. Legacy PAD entries must not be retained in
addition to these slots. YosysHQ padring does not support LOC directives; the
side is specified directly on each PAD line.

### **16\. Template transformation**

The converter should:

1\. Read the original padring .cfg.

2\. Preserve all comments and physical directives whenever possible.

3\. Locate physical slots belonging to the selected project block.

4\. Assign info.yaml pins to those slots using the predefined ordered slot sequence.

5\. Replace the cell type at those positions.

6\. Keep the pad instance name equal to its canonical physical slot name.

7\. Leave all unrelated padframe cells untouched.

8\. Convert unused project signal slots into analog placeholder pads.

The converter should preserve:

AREA
GRID
CORNER
FILLER
SPACE
FLIP

and all fixed PAD entries.

For a production template, "unrelated" fixed PAD entries means the immutable
slots outside the selected project block. Unexpected legacy PAD instance names
are an error because they add physical pads beyond the canonical 88 positions.

### **17\. Canonical padring names and project names**

The physical slot identity is also the canonical padring PAD instance name.

Example:

physical slot: W13
user pin:      reset\_n
cell:          gf180mcu\_fd\_io\_\_in\_s

The generated padring directive is:

PAD W13 W gf180mcu\_fd\_io\_\_in\_s ;

while the integration metadata records:

slot: W13
instance: W13
pin\_name: reset\_n
cell: gf180mcu\_fd\_io\_\_in\_s

The padring DEF, GDS, and Verilog use canonical names. Team-code prefixes and
participant pad names are applied only when the padring and projects are
instantiated in the future top-level design. The pad-center CSV reports the
intended top-level project pin name, including its team-code prefix, as mapping
metadata; this does not rename objects inside the padring layout.

### **18\. User-area-facing pin names**

Each project-facing I/O-cell terminal in the padring DEF and Verilog is named
`<canonical-pad>_<cell-terminal>`, for example `W01_A` or `W01_Y`. The DEF PINS
geometry is derived from the corresponding transformed LEF pin rectangles so
that the same named terminals exist in the generated layout.

The corresponding pin in a user project DEF is based on the participant pin
name and I/O-cell terminal, for example `RST_A`. A scalar name may be sanitized
as required for a DEF/Verilog identifier, and collisions after sanitization are
errors. A valid bus suffix must not be flattened or replaced with underscores.
Terminal qualifiers are inserted before the bus suffix. For example, the
control terminals for participant pin `DATA[0]` are `DATA_PU[0]`, `DATA_PD[0]`,
and so on, not `DATA_0_PU` or `DATA_0__PU`. The generated DEF declares
`BUSBITCHARS "[]"` and retains the bracketed form.

### **19\. Unused project slots**

If a project uses fewer signal pins than its block permits, the remaining allocated I/O positions should use:

gf180mcu\_fd\_io\_\_asig\_5p0

Example:

PAD W18 W gf180mcu\_fd\_io\_\_asig\_5p0 ;

These placeholder analog cells:

* maintain the physical padframe geometry;
* are not project-visible signals;
* do not require secondary\_esd;
* do not appear as user pins.

They are physical placeholders only.

### **20\. Power and ground cells are not unused placeholders**

Participant pads declared as VDD/VSS must use proper power cells such as:

gf180mcu\_fd\_io\_\_dvdd
gf180mcu\_fd\_io\_\_dvss

They must not be replaced with analog placeholders. Power and ground locations
come exclusively from the participant pad mapping; the project-block template
does not preassign them.

### **21\. Padring LEF files**

The Makefile invoking padring must provide LEFs for every pad cell the generator may emit.

At minimum, based on the current pin types:

gf180mcu\_fd\_io\_\_cor.lef
gf180mcu\_fd\_io\_\_fill5.lef
gf180mcu\_fd\_io\_\_brk5.lef
gf180mcu\_fd\_io\_\_bi\_t.lef
gf180mcu\_fd\_io\_\_bi\_24t.lef
gf180mcu\_fd\_io\_\_in\_c.lef
gf180mcu\_fd\_io\_\_in\_s.lef
gf180mcu\_fd\_io\_\_asig\_5p0.lef
gf180mcu\_fd\_io\_\_dvdd.lef
gf180mcu\_fd\_io\_\_dvss.lef

A Makefile invocation therefore needs entries such as:

\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_cor.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_fill5.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_brk5.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_bi\_t.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_bi\_24t.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_in\_c.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_in\_s.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_asig\_5p0.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_dvdd.lef \\
\--lef $(TECH\_PDK)/libs.ref/gf180mcu\_fd\_io/lef/gf180mcu\_fd\_io\_\_dvss.lef

### **22\. Typical padring invocation**

Current style:

$(BIN\_DIR)/padring \-v \\
    \--lef .../gf180mcu\_fd\_io\_\_cor.lef \\
    \--lef .../gf180mcu\_fd\_io\_\_fill5.lef \\
    \--lef .../gf180mcu\_fd\_io\_\_brk5.lef \\
    \--lef .../gf180mcu\_fd\_io\_\_bi\_t.lef \\
    \--lef .../gf180mcu\_fd\_io\_\_asig\_5p0.lef \\
    \--lef .../gf180mcu\_fd\_io\_\_dvdd.lef \\
    \--lef .../gf180mcu\_fd\_io\_\_dvss.lef \\
    \--svg $(PADRING\_DIR)/outputs/workshop\_padring.svg \\
    \--def $(DEF) \\
    \--ver $(PADRING\_DIR)/outputs/workshop\_padring.v \\
    $(PADRING\_DIR)/workshop\_padring.cfg \\
    | tee $(PADRING\_DIR)/workshop\_padring.log

Add additional LEFs whenever additional io\_type mappings can emit those cells.

### **23\. Generated pad mapping metadata**

In addition to the .cfg, generate a machine-readable mapping.

Example:

pads:
  \- pin\_index: 0
    pin\_name: reset\_n
    slot: W13
    instance: W13
    io\_type: input\_schmitt
    cell: gf180mcu\_fd\_io\_\_in\_s

  \- pin\_index: 1
    pin\_name: "data\[7\]"
    slot: W14
    instance: W14
    io\_type: bidirectional
    cell: gf180mcu\_fd\_io\_\_bi\_t

  \- slot: W20
    instance: W20
    generated: true
    cell: gf180mcu\_fd\_io\_\_asig\_5p0

This mapping becomes the connection between:

info.yaml
      ↓
physical pad slots
      ↓
padring configuration
      ↓
padring-generated DEF
      ↓
project virtual-padframe DEF
      ↓
final chip integration

Both YAML and JSON serializations may be generated. The JSON form is used by
the KLayout conversion stage without requiring a YAML package in KLayout's
embedded Python environment.
The mapping records the team code supplied by the project-ID Make target so
downstream outputs can construct globally unique project pin names.

### **24\. Generated project DEF / virtual padframe**

The project DEF is not merely documentation.

It is an input physical constraint to the participant's implementation flow.

It defines the project-side connection locations associated with its I/O cells.

The participant places and routes the project against those locations.

Therefore, when the completed block is inserted into the final chip:

* project-side interfaces already align;
* no project I/O rerouting should be necessary;
* placement transformation is deterministic.

Project DEF pins use the participant's pin name followed by one underscore and
the I/O-cell terminal name, such as `RST_A`. The mapping metadata for every
such pin also records its canonical padring slot.

Analog project pins are the exception: the project DEF pin uses the user pad
name from info.yaml without an `_ASIG5V` suffix and uses only the inward-facing
Metal2 ASIG5V geometry. Analog pads requesting secondary ESD will be handled by
a later, separately specified integration stage.

Mapped power and ground pads also use their user names from info.yaml. Their
project DEF pins use the inward-facing Metal2 geometry of the corresponding
DVDD or DVSS padring pin.

The canonical DEF represents the project in its canonical upper-left
placement. Its local lower-left coordinate is always `(0, 0)`. Only this
canonical placement is generated in the current task; transforms to other
legal top-level locations remain future work.

The generator inputs are:

* the padring-generated top-level DEF;
* pad mapping metadata;
* one selected block type;
* the canonical block lower-left origin in top-level coordinates;
* block width and height;
* GF180 I/O LEFs used to associate named terminals with pin geometry and layers.

Origin, width, and height CLI values are specified in microns. The generated
DEF inherits the padring DEF `UNITS DISTANCE MICRONS` value. Every micron input
must convert exactly to an integer number of inherited DEF database units;
non-grid-aligned values are rejected rather than rounded.

The generated DIEAREA is exactly:

```text
DIEAREA ( 0 0 ) ( <block-width-dbu> <block-height-dbu> ) ;
```

For every mapped user pad, the generator emits every project-facing I/O-cell
terminal. Input-pad `Y` terminals use the bare user pad name, such as `RST` or
`DATA[0]`, rather than `RST_Y` or `DATA_Y[0]`. For bidirectional pads, `Y` uses
`<user-pad-name>_IN` and `A` uses `<user-pad-name>_OUT`. For a bus pin, these
qualifiers precede the index: `DATA_IN[0]` and `DATA_OUT[0]`. Other digital
terminals retain `<user-pad-name>_<cell-terminal>`, such as `RST_PU`,
`DATA_PU[0]`, `DATA_PD[0]`, or `DATA_OE[0]`. Directions are inverted relative
to the padring-facing terminal, while DEF `USE` and other applicable pin
properties are preserved.

More generally, a participant name is separated into its scalar base and its
trailing bracketed bus suffix. The terminal qualifier is appended to the base,
then the unchanged suffix is restored. This applies to every trailing index in
a multidimensional name: `DATA[3][0]` with terminal `PU` becomes
`DATA_PU[3][0]`. Malformed or non-trailing bracket syntax is rejected rather
than silently flattened.

#### **24.0.1 Project-layout text case resolution**

The default spelling of a generated project-interface signal uses the
participant pin-name case from info.yaml and the authoritative I/O-cell
terminal case. For example, pad `DATA` with terminals `OE` and `IE` defaults to
`DATA_OE` and `DATA_IE`. The same rule applies before a bus suffix, producing
names such as `DATA_OE[0]`.

Before finalizing project-interface names, the generator examines text objects
placed directly in the top cell of the project GDS selected by `LAYOUT_FILE`.
Text in referenced lower-level cells is not a top-level signal declaration and
is ignored. Direct top-cell text may be considered on any GDS layer because a
candidate is relevant only when its configured base name matches exactly,
including case, and its terminal suffix matches without regard to case.

For each expected signal, use the unique matching top-cell layout spelling in
the generated DEF pin/net, interface metadata, and corresponding Verilog
project port. If there is no match, retain the default spelling; audits still
validate required layout and source ports. Repeated identical text is allowed.
Distinct matching spellings are ambiguous and must fail generation.

For bidirectional pads only, the bare base name also matches the `_OUT` (A)
terminal. When that alias is present, DEF and Verilog use the bare base name.
It never aliases `_IN` (Y). The core-side output net remains separate from the
external pad net. For example, `DATA`, `DATA_in`, and `DATA_oe` resolve the
corresponding interface names exactly as written. `data` cannot match `DATA`.
Suffixes precede any unchanged bus index: `DATA[0]` can replace `DATA_OUT[0]`,
and `DATA_oe[0]` can replace `DATA_OE[0]`. Both `DATA` and `DATA_OUT`, or both
`DATA_OE` and `DATA_oe`, are ambiguous. Duplicate resolved interface names are
errors. Metadata records both default and resolved names.

Pin rectangles come from the actual named PINS geometry in the generated
padring DEF. They must not be positioned again from I/O-cell placement or LEF
macro dimensions. LEF terminal definitions identify which padring geometry is
project-facing and which routing layer belongs to the terminal. All qualifying
rectangles remain separate and stay on their original routing layers. Their
span parallel to the DIEAREA boundary is preserved except where it must be
clipped to the local DIEAREA; their span normal to the boundary is replaced by
the inward stub described below.

All innermost rectangles for a selected terminal must share the same inward
boundary coordinate: X for west/east pads and Y for north/south pads. That
coordinate must equal the corresponding user-block DIEAREA boundary. A missing,
non-unique, or mismatched boundary is an error. The project DEF omits every
portion of the terminal outside the user DIEAREA. After creating the 1.0 micron
inward stub, intersect the rectangle with the complete local DIEAREA in both X
and Y. This clips an edge pad's orthogonal extent when it crosses an adjacent
block boundary; for example, an N06 Metal2 rectangle extending left of an EV
or CV block begins at local X zero. Emit each clipped rectangle only when its
intersection has positive width and height; discard an individual rectangle
whose intersection is empty. The inward stub is:

* west-side pads: boundary X to boundary X + 1 micron;
* east-side pads: boundary X - 1 micron to boundary X;
* north-side pads: boundary Y - 1 micron to boundary Y;
* south-side pads: boundary Y to boundary Y + 1 micron.

The extension is converted to inherited DEF database units. For example, each
W13 DVDD project rectangle begins at local X 0 and ends at local X 1.0 micron,
while retaining its original Y interval.

Extended top-level coordinates are translated to project-local coordinates:

```text
user_x = top_x - block_origin_x
user_y = top_y - block_origin_y
```

The mapping output preserves, for each generated rectangle:

* user pin name and I/O-cell terminal;
* padring instance;
* canonical physical pad slot;
* routing layer and inherited DEF properties;
* original top-level rectangle;
* extended top-level rectangle;
* clipped and translated user rectangle.

Generation fails if a mapped padring instance or required named pin is absent,
the routing layer is unknown, the project-facing boundary is ambiguous, a
micron input is not exactly representable in inherited DBU, or clipping leaves
no positive-area rectangle for the selected terminal inside the local DIEAREA.
A rectangle that crosses a DIEAREA boundary is clipped, and an individual
rectangle wholly outside it is omitted; neither condition is itself an error
when another rectangle for that terminal remains.

#### **24.1 Canonical user-block slot allocations**

The repository-root `blocks.data` tab-separated table is the default
authoritative source for DEF block variants. Both `Makefile.fullchip` and
`Makefile.padframe` provide a `BLOCK_DATA` override,
propagated at process startup through the
`CHIPATHON_BLOCK_DATA` environment variable so every importing module uses the
same selected table. `BLOCK_DATA` is the sole public Make interface; the
environment variable is an internal transport and incoming values shall not
override the Makefile default. Load `Blocks`, `Pin order`, `Placement`,
`width`, `height`, `Area`, and `block` at process startup, without hardcoded
geometry fallbacks. Package the same table for installed commands.
Padframe configuration and project DEF generation must use the same shared
loader and slot allocations; no separate hardcoded padframe slot table is allowed.

Pin ranges are inclusive, concatenated left to right, and may descend.
`Pin order` determines the available slots. `Pin count` is required and must
equal the number of expanded slots; mismatches and duplicate slots are errors.
`utilization` is descriptive.
Origins, dimensions, and blockage coordinates are exact decimal microns.
`Area`, including thousands separators, is the authoritative selection metric.
The `block` column contains local rectangles `x1,y1-x2,y2` separated by `&`;
a blank value means no blockages. Each rectangle creates placement and
routing blockages on all routing layers. Do not retain the former hardcoded
Metal2 corner blockages absent from the table. Invalid tables fail explicitly.

Generated DEF blockage rectangles use standards-compliant syntax with no `+`
before `RECT`:

```def
- PLACEMENT RECT ( x1 y1 ) ( x2 y2 ) ;
- LAYER Metal2 RECT ( x1 y1 ) ( x2 y2 ) ;
```

The `+` prefix is reserved for blockage options such as `SPACING`,
`DESIGNRULEWIDTH`, `PUSHDOWN`, `SOFT`, or `PARTIAL`; it must not prefix the
`RECT` geometry token.

The following allocation constraints are part of variant eligibility:

* for EV and CV, the first allocated participant I/O must have `io_type` power
  or ground;
* for EH and CH, the last allocated participant I/O must have `io_type` power
  or ground.

“First” and “last” refer to participant pins in their allocation order, not to
unused analog placeholder cells. Automatic configuration selection excludes a
variant whose endpoint constraint is not satisfied. Explicitly requesting such
a variant is an error.

Configuration selection considers project width, height, required pin count,
and the endpoint power/ground constraints above. Generate every qualifying
non-dominated minimum-area configuration.
Do not emit a larger-area configuration when a smaller-area configuration
fits (for example, do not generate ACV when A fits). Preserve distinct
equal-area placements such as EV and EH when both qualify. Project dimensions
must fit the usable geometry described by the selected variant, and required
pins must not exceed its pin count.

The implemented CLI command is `generate-project-def`. It accepts
`--project-width` and `--project-height` in microns, plus the padring DEF,
mapping metadata, and I/O LEFs. Without `--variant`, it writes one DEF and one
interface-mapping YAML for every minimum-area fitting variant into
`--output-dir`. With `--variant CODE`, it writes only that requested variant
after verifying that it fits. The default GF180 routing-blockage layer list is
Metal1 through Metal5 and can be overridden by repeating `--routing-layer`.

The normal Makefile flow derives project width and height from the project's
GDS rather than requiring manual dimensions. The GDS must have exactly one top
cell. In `measure_project_gds.py`, PR_bndry is optional diagnostic metadata:
missing, nonrectangular, multiple, or nonpositive boundaries must not abort
physical-content measurement. Print a diagnostic and set `prboundary_dbu` and
`prboundary_microns` to null when unavailable. Valid boundaries remain recorded.
The `pr_boundary` layer is not used to derive physical-content dimensions.
However, when a valid PR-boundary width and height exactly match exactly one
variant in `blocks.data`, select that variant directly before minimum-area or
digital area-fallback selection. Pin capacity and endpoint rules still apply;
reject an exact match that violates either rule. If there is no unique exact
size match, use the physical-content selection policy below.

Classify project type using only cells that contain direct physical geometry on
the PDK-mapped poly, diffusion, or MIM-cap layers. Ignore cells with no geometry
on those device layers, including via-only cells and metal-only routing cells.
A project is digital when all relevant device-layer cells are macros from the
configured standard-cell LEFs, analog when none are standard cells, and mixed
signal when both standard-cell and non-standard device geometry are present.
Standard-cell membership and tap/fill classification come from those LEFs, not
from guessed cell-name prefixes. Calculate physical size independently of the
project-type result. Always include the transformed GDS geometry of every
recognized standard-cell instance, across all GDS layers, except for the
excluded standard-cell classes and families below. Exclude fillers,
spacers, well taps, endcaps, antenna cells, tie-high/tie-low cells, buffers,
clock buffers, tri-state buffers, and delay-buffer cells from this boundary.
Also always include transformed non-standard GDS geometry on the PDK-mapped
poly, diffusion, and mim_cap layers. The computed boundary is the union of
these two geometry sets regardless of whether classification reports digital,
analog, mixed signal, or unknown. Geometry in any cell whose name contains `secondary_esd`
(case-insensitive), including its hierarchy, is excluded from this analog
measurement. The semantic layers must be resolved through the configured PDK
KLayout layer-properties file; do not substitute `pr_boundary` or hard-code
another layer as a fallback.

For each digital candidate, first accept when measured width and height both
fit the variant dimensions. If either dimension exceeds its limit, accept only
when measured bounding-box area (`width_microns * height_microns`) is strictly
less than 90% of the variant's usable `Area` from `blocks.data`. Exactly 90%
does not qualify for the fallback. Pin capacity and endpoint rules always apply;
select every qualifying variant with minimum usable area. Analog, mixed-signal,
unknown, and unclassified inputs retain dimension checks only. Automatic
selection and explicit variant validation use the same policy.

After selecting minimum-area variants, if D is selected, additionally generate
the smallest strictly larger usable-area fitting E-family variants. If a
B-family variant is selected, likewise add the smallest strictly larger fitting
C-family variants. Include all ties without duplicates. Alternatives must
satisfy the same size, pin-capacity, and endpoint criteria; if none fit, retain
the corner selection alone. Automatic builds emit DEFs and interface maps for
these additional variants too. Explicit `--variant` remains a single selection.
When the minimum-area selection includes BVE or BHE, also generate A if A
passes the same size, pin-capacity, and endpoint checks. Add it once, in
addition to any fitting C-family alternatives.

The single-project Make flow accepts `project-def-<PROJECT>/<VARIANT>` to
request only that variant without changing the unqualified automatic selection
target. In particular, `project-def-A68/A` generates only A for A68. A forced
Make variant ignores physical-size eligibility but must still have enough
participant pin sites. `project-def-<PROJECT> VARIANT=<VARIANT>` is the variable
form of the same operation.

Use the measured physical bounding-box width and height, converted to microns
using the GDS layout DBU, together with the participant pin count from
info.yaml to select every minimum-area fitting variant before its
variant-specific padring and project DEF are generated. Fail if the required
standard-cell library or layer mapping is unavailable, or if the selected
geometry has no positive-area bounding box. An unknown type does not invalidate
an otherwise valid physical-size measurement. The PR-boundary layer remains
available for placement/containment validation and has the unique exact-size
precedence described above; otherwise it does not determine the
minimum-fitting variant.

Independently of this sizing measurement, require exactly one rectangular
PR-boundary shape and no other shapes directly in the project top cell on the
configured PR-boundary layer/datatype (default `0/0`). Record its geometry for
full-chip placement validation; do not use it to determine the project DEF
dimensions.

The GDS filename must be selected from the expanded `LAYOUT_FILE` in
`<DATA_ROOT>/<team-code>/<project.lvs_config>`; selecting the first file in a
directory is prohibited. Info, LVS configuration, GDS, and netlists preserve
their repository-relative paths beneath `<DATA_ROOT>/<team-code>`. The PDK
layer-properties file and standard-cell LEFs used for the measurement must
come from the configured `TECH_PDK`.

Mapped slots must be an ordered subsequence of the variant's authoritative pin
order. All listed slots, including E11, E12, W11, and W12, are ordinary
participant-mappable positions and count toward the variant's full capacity.

### **25\. Transforming projects to other quadrants**

Final integration may place the project in another legal quadrant.

This should be implemented as a known geometric transformation of the canonical block.

Potential transformations include:

translation
rotation

and reflection only if the physical/library rules explicitly allow it.

A transformation must consistently apply to:

* project GDS;
* project DEF geometry;
* interface locations;
* pad-slot mapping.

Do not independently recompute pin ordering after placement.

Instead, derive each legal block placement from the canonical ordered slot map.

### **26\. Package bonding**

The die contains 88 pad positions while the target package has 64 pins.

Two bonding configurations are planned using diagonally opposite portions of the die.

The concepts discussed are:

top-left \+ bottom-right
bottom-left \+ top-right

Package pin numbers must be kept separate from physical die pad numbers.

Do not overload names such as L13 to mean a package pin.

Maintain separate data such as:

die\_slot: W13
package\_pin: 27

when package mapping is added.


## Part II — Full-chip integration and LVS requirements

### 1. Scope

The full-chip integration flow combines previously generated project artifacts into one complete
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

### 2. Base-chip definition and coordinate system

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

### 3. Integration YAML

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

### 4. Project artifact discovery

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

### 5. Project eligibility validation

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

### 6. Quadrant transformations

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

### 7. Physical I/O-slot derivation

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

#### 7.1 Per-pad orientation after quadrant transformation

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

### 8. Chip-wide padring generation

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

### 9. Project spacing and overlap validation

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

### 10. Project GDS isolation and cell naming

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

### 11. Integrated GDS and DBU conversion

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

### 12. Integrated top-level DEF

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

### 13. Structural Verilog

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
terminal `Y` to the project's bare `<pad>` port. For bus signals, insert
`__CORE` before the trailing index: `A54_cmd_data__CORE[7]`, never
`A54_cmd_data[7]__CORE`. Group these internal bits into a vector declaration
(e.g. `wire [7:0] A54_cmd_data__CORE;`) and use the same names in integrated
DEF nets, padring connections and project bus connections. Direct power, ground, and
analog pad connections remain intentionally common.

The structural Verilog hierarchy and integrated GDS hierarchy must contain the
same chip, padring, and project instances.

### 14. Pin CSV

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

### 15. Placement and transformation manifest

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

### 16. Validation report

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

### 17. Command-line and Makefile interface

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

### 18. Initial implementation boundaries

The first implementation includes the outputs and checks defined above. It does
not include:

- automatic relocation to repair overlap or spacing failures;
- arbitrary rotations beyond the four defined quadrant transforms;
- per-project path overrides inside integration YAML;
- flattening participant GDS hierarchies;
- synthesized black-box declarations for user modules; or
- support for a project appearing multiple times in one chip.

These require explicit future specification changes.

### 19. Integrated device-level LVS

#### 19.1 Scope and authoritative LVS implementation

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

#### 19.2 Inputs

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

#### 19.3 Unified project download stage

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

#### 19.4 Rewritten project configurations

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

When generating a derived project configuration, expand every nonempty entry
in `EXTRACT_FLATGLOB`, `EXTRACT_CREATE_SUBCUT`, `EXTRACT_ABSTRACT`,
`LVS_FLATTEN`, and `LVS_NOFLATTEN` that does not begin with `*`. Emit the
original entry first so the same derived configuration remains usable for
standalone project testing, followed by a second entry with the integrated
project-cell prefix `<TEAM>__`. Add the prefix even when the original already
begins with that text, because layout integration applies the namespace prefix
unconditionally. Entries beginning with `*` remain single, unchanged global
patterns. Thus `macro*` for project `A01` emits both `macro*` and
`A01__macro*`; `A01__macro*` emits `A01__macro*` and
`A01__A01__macro*`; and `*macro*` remains unchanged.

Before applying that namespace transformation, recursively flatten every
configuration named by the project's `INCLUDE_CONFIGS` into the derived
project configuration. Process keys and includes in source order. Concatenate
list settings in that order, including leading-wildcard entries; for scalar,
boolean, numeric, and object settings, a later value replaces an earlier one.
Resolve list values using the scalar context active at the point they are
processed so repeated shared includes can select different cells. Detect
include cycles. Omit `INCLUDE_CONFIGS` from the derived project configuration
after flattening because it is then self-contained. Apply the original-plus-
`<TEAM>__` expansion above to the flattened project-cell pattern lists. Never
copy project settings into the integrated chip-level LVS configuration; that
file includes only the generated self-contained project configurations.

Derived project configurations preserve every nonempty original setting,
including recognized and unrecognized scalar, list, boolean, numeric, and
object-valued settings. Empty settings may be omitted. Any `UPRJ_ROOT`
reference in a preserved setting is rewritten to the corresponding
project-local `<TEAM>_ROOT`; only source-list paths are subject to local-file
existence validation.

In a derived project configuration, normalize `LAYOUT_FILE` values beginning
with `./` (and bare repository-relative values) to an explicit
`$<TEAM>_ROOT/...` path. Resolve project scalar variables before applying this
normalization. For example, project `B29` converts `./TopFinal.gds` to
`$B29_ROOT/TopFinal.gds`. The downloaded configuration remains unchanged.

#### 19.5 Integrated top-level configuration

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
when present. Preserve every terminal exactly as written, including the third
terminal and its case; never substitute `VDD` for `VSS`. Preserve all other
parameters. Do not modify downloaded data. Write a generated
source copy below `LVS_BUILD_ROOT/sources/<TEAM>`, make the derived project
configuration reference that copy, and record source/generated hashes and the
replacement count in the chip LVS manifest. Print one progress message for each
updated subcircuit, including its source and generated file paths.

Also normalize old-format `cap_nmos_03v3_b` instances in every SPICE
subcircuit. Match the `cap_nmos_03v3_b` model and a leading `C` instance
name, then prefix its name with `X` regardless of which parameters are present.
Rename `W` to `c_width` and `L` to `c_length` when present; preserve already
correct parameter names. Preserve both terminals and every other parameter.
Use the same generated-copy, manifest, and progress-message behavior as the
secondary-ESD normalization.

Apply the same capacitor conversion to old-format `cap_mim_2f0fF` instances:
match its model and leading `C`, prefix its name with `X`, and rename legacy
`W`/`L` parameters to `c_width`/`c_length` independently when present. Already
correct parameters or absent dimensions must not prevent conversion. Preserve all other parameters,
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

#### 19.6 Renamed project-top wrappers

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
Every wrapper-generation error must begin with the affected project team code
before identifying the source module or subcircuit and the specific problem.

#### 19.7 Cross-project source-name validation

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

#### 19.8 LVS environment setup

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

#### 19.9 Execution, outputs, and safety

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
`blocks.data` TSV as specified in Part I section 24.1. Base-chip YAML
geometry remains explicit and must include all variants from the table.

## Part III — Cross-cutting validation, build, and audit requirements

### **28\. Validation requirements**

The converter should reject:

* missing pins;
* malformed YAML;
* unsupported io\_type;
* duplicate user pin names;
* malformed optional secondary\_esd values on analog pins;
* secondary\_esd on non-analog pins;
* more project pins than available block slots;
* duplicate generated padring instance names;
* collisions after pin-name sanitization;
* missing physical slots in the padring template;
* unexpected legacy PAD instances in a production template;
* a missing break before the first or after the last allocated project I/O cell;
* a power/ground group containing anything other than exactly one power and one ground pad;
* a missing break before a second power or second ground pad in a group;
* missing required cell mappings.

It should also verify that every physical project slot is accounted for as one of:

* user I/O;
* participant power;
* participant ground;
* unused analog placeholder.

### **29\. Important implementation principle**

There should be a single source of truth for physical geometry.

The production YosysHQ padring template should define:

* pad positions;
* sides;
* ordering;
* corner cells;
* filler cells;
* power/ground positions;
* orientation;
* FLIP;
* area;
* grid.

Python configuration should define only higher-level semantic relationships such as:

A block uses slots:
W13, W14, ..., N11

Do not duplicate all physical padring geometry in another YAML file.

### **30\. Items still to finalize**

The following requirements remain intentionally unresolved:

1\. secondary-ESD cell layout, abstract, connectivity, and placement policy for analog pads;

2\. package-bond mappings from 88 die pads to the two 64-pin package configurations.

### **31\. Project-ID padframe build and generated artifacts**

The repository provides chipathon2026-system/Makefile.padframe. From the
repository root, a project padframe is built by project ID:

make \-f chipathon2026-system/Makefile.padframe A01

The default input is:

data/A01/info.yaml

DATA\_ROOT and all build/tool/PDK paths must remain overrideable Make variables.
DEF\_DBU defaults to 0.005 microns and must remain overrideable. The generated
DEF therefore uses UNITS DISTANCE MICRONS 200. KLayout assembles from that DEF
at 0.005 microns per DBU, then copies the completed hierarchy into a fresh
final layout with 0.001 microns per DBU for GDS export.
When assembling a combined chip from project GDS files, each source GDS must be
read into its own `pya.Layout` so its declared source DBU is preserved. The
assembly chip layout is created from the integrated DEF at 0.005 microns per
database unit (`UNITS DISTANCE MICRONS 200`). Copy each source hierarchy into
its DEF-created destination project cell with KLayout `copy_tree`, allowing
KLayout to convert between source and destination DBUs. Do not read project GDS
files directly into the destination layout, assume a common source DBU,
manually rescale integer geometry, or create a duplicate project placement in
addition to the DEF component.
Before copying a project source tree, recursively expand every cell-instance
array reachable from its top into individual instances with identical complex
transforms and properties. Verify that expansion preserves the project bounding
box. Apply this only inside isolated project layouts; never expand padring,
chip-level, dummy-fill, or shape repetitions.
After assembly, copy the complete top hierarchy into a separate layout whose
DBU is 0.001 microns. KLayout must perform this conversion through `copy_tree`;
verify unchanged physical bounds and export the 0.001-micron layout.
Run the vendored LuighiV GF180 fill scripts at pinned commit
`a263527893d34f0ea6b533508fbc878df54561ef` as the mandatory post-integration
stage. Preserve `<chip>_unfilled.gds` and write the filled public `<chip>.gds`
with dummy COMP, Poly2, and Metal1-Metal5 fill using `no_scribe_line=true`.
Validate the filled top name, unique hierarchy names, absence of KLayout
context cells, and 0.001-micron DBU before setting up top-level LVS.
Keep fill outside a dedicated `<chip>_lvs` layout cell. Before fill, remove all
text directly owned by the padring top and flatten its sole instance one level
into `<chip>_lvs`, retaining the I/O-cell hierarchy. That cell contains the
flattened padring contents and projects. Delete the orphaned
`<chip>_padring` cell definition immediately after flattening so it cannot be
exported as an additional GDS top cell. `<chip>_lvs` contains no generated fill
hierarchy. The public `<chip>` cell
wraps `<chip>_lvs` and owns the fill instances. Top-level LVS uses
`TOP_LAYOUT=<chip>_lvs`, `TOP_SOURCE=<chip>`, and the filled `<chip>.gds`,
preventing Magic from processing fill while preserving a single tapeout GDS.
Generate and load an abstract LEF that explicitly defines the integrated
padring top and every team-prefixed project top macro before reading the
integrated DEF. Macro sizes come from the chip DIEAREA and selected block
variants, with `SYMMETRY X Y R90`. Do not rely on KLayout's version-dependent
behavior for undefined DEF component macros. The abstract LEF creates no mask
geometry; all physical geometry still comes from the separately imported GDS
hierarchies.
Write each integrated project DEF component at the lower-left corner of its
fully transformed block bounding box. Once the abstract LEF supplies the macro
width and height, KLayout performs the orientation-dependent `FN`, `S`, and
`FS` translation internally. Do not also encode the right/top reflection
anchor in the DEF coordinate, which would double the size-dependent offset.
Write this generated LEF beside the integrated DEF and use only its basename in
the GDS-assembly manifest. KLayout resolves the basename against the DEF
directory. Use absolute paths for external process LEFs; do not use an
output-root-relative component-LEF path, which KLayout would prefix twice.
When the integrated GDS adds top-level project-pin text from the authoritative
pin CSV, suppress or remove text created by the DEF reader on that label layer
first. The final top cell must contain exactly one label per CSV row at the CSV
pad-center coordinate, not both a DEF-derived label and a CSV-derived label.
PAD\_MARKER\_LAYER and PAD\_MARKER\_DATATYPE must also be overrideable Make
variables. Their GF180 defaults are 37 and 0 respectively; other processes may
identify the physical pad-center marker on a different GDS layer/datatype pair.
When the repository-local padring executable is selected, the Makefile must
rebuild it with CMake whenever its C++ source or header files change. This
prevents newly added command-line options from being passed to a stale binary.
The project-ID target performs these stages in order:

1\. generate-padring;

2\. run-padring;

3\. KLayout GDS assembly using Workshop\_CASS/def2stream.py.

The default project output directory is build/padframes/A01 and contains:

```text
A01_padring.cfg
A01_pad_map.yaml
A01_pad_map.json
A01_padring.def
A01_padring.svg
A01_padring.v
A01_padring.gds
A01_pads.csv
```

The generated padring top-cell name and structural Verilog module name are
`<team-code>_padring`. For example, project A01 generates `A01_padring` in the
CFG, DEF, GDS, and Verilog. The Makefile passes the same derived design name to
KLayout; `DESIGN_NAME` remains overrideable when required.

The Verilog output is a structural padring module whose I/O-cell instances use
canonical physical-slot names. It exposes the project-facing cell terminals as
module ports named `<canonical-pad>_<cell-terminal>`. Break, filler, corner,
and unused placeholder cells do not create module ports.

The structural padring Verilog also exposes every physical pad using its bare
canonical slot name, such as `W01`, `W11`, or `W12`. A digital I/O cell's `PAD`
terminal connects to that canonical port. Analog pad connectivity is aliased to
the canonical port with a continuous `assign` statement where a separate
canonical-prefixed project-facing terminal is also exposed. Canonical DVSS pad
ports are likewise shorted with continuous assignments rather than Verilog
`tran` primitives.

The padring DEF must expose the same bare canonical physical-pad ports. Every
canonical slot, including unused placeholders, has an `INOUT` pin rectangle on
Metal5 at the transformed physical pad location. The common GF180 Metal5 `PAD`
rectangle defines this pad-location geometry for cell variants whose LEF does
not separately name the physical pad metal.

A canonical DVDD or DVSS pad pin additionally includes all transformed Metal2
rectangles from that cell's corresponding `DVDD` or `DVSS` LEF terminal. These
Metal2 shapes face the user area and allow top-level routing to the project.
DVDD canonical pins use `USE POWER`; DVSS canonical pins use `USE GROUND`.
Their Metal5 and Metal2 shapes belong to the same canonical DEF pin/net.

The structural Verilog must instantiate every component emitted in the
padring DEF, not only the 88 canonical I/O cells. GF180 filler and corner cells
contain devices and therefore cannot be omitted from LVS. Each `fill5` and
corner instance connects its available supply terminals to the corresponding
local break-delimited rail. Each `brk5` instance connects its available `VSS` terminal but
does not reconnect the broken VDD/DVDD rails. Generated DEF and Verilog
component counts must match.

Generated filler instance names encode their physical gap and a one-based
suffix. The gap before the first pad on a side is index 00; the gap after pad
01 is index 01, and so on. Default fillers use `FILL_<side><gap>_<n>` and break
fillers use `BRK_<side><gap>_<n>`, for example `FILL_E00_1` and `BRK_E10_1`.
The same instance names appear in DEF and structural Verilog.

There are no default global-ground pads at E11, E12, W11, or W12. Each
break-delimited group derives its power and ground ownership from the single
participant power pad and single participant ground pad assigned within that
group. I/O and filler cells in the group connect their supply terminals to
those canonical power and ground pad nets. Every DVDD pad inherently breaks the
VDD/DVDD rails, so two DVDD pads cannot electrically belong to the same
segment. `BREAK ;` supplies the separately required `brk5` physical isolation;
it also resets the generator's power and ground counters, but is not the
mechanism that separates DVDD-pad power domains. A powered
segment uses the bare canonical name of its DVDD pad as its supply port and
net. Any I/O or filler region that has no DVDD source uses an explicitly
declared pair of distinct floating nets named `FLOAT_VDD_<n>` and
`FLOAT_DVDD_<n>`. A region containing a DVDD pad connects both rails to that
canonical pad net; without a DVDD pad the VDD and DVDD rails must not be
shorted in structural Verilog. A break-delimited region containing a DVSS pad
uses its canonical pad name for that local VSS island and DVSS connection. A
region without a DVSS pad uses distinct `FLOAT_VSS_<n>` and
`FLOAT_DVSS_<n>` names. Because the physical VSS rail is chip-wide and remains
shorted through the layout, structural Verilog selects the first mapped DVSS
pad in project mapping order as the primary VSS net and emits continuous
assignments from every subsequent canonical VSS island and every
`FLOAT_VSS_<n>` island to that primary net. The DVSS pad locations retain
their separate canonical text names in DEF/GDS. `FLOAT_DVSS_<n>` is not joined
by these VSS alias assignments. Floating positive-supply regions must not
reuse a physical pad name or silently connect to another power segment.

Each `FLOAT_DVSS_<n>` is also an `inout` port of the padring Verilog module and
a padring DEF pin. Its DEF pin uses actual transformed DVSS-terminal rectangle
geometry from one I/O cell in that floating region. Prefer all available
Metal2 DVSS rectangles. If that cell has no Metal2 DVSS geometry, as with
`gf180mcu_fd_io__asig_5p0`, use one of its Metal5 DVSS rectangles. Padring layout
conversion emits matching `FLOAT_DVSS_<n>` text on the corresponding text
layer so substrate-plane extraction exposes the terminal. The integrated
top-level structural Verilog declares one floating wire per such port and
connects it directly to the padring instance; it does not connect that wire to
another top-level net.

The integrated top-level structural Verilog groups contiguous team-prefixed
pad signals with trailing numeric selects into vector ports. For example,
`A09_qspi_csn[0]` and `A09_qspi_csn[1]` produce one module-list entry
`A09_qspi_csn` and `inout [1:0] A09_qspi_csn;`. Padring connections retain
their individual bit selects, and indexed internal wires and project-instance
ports are grouped consistently. Existing signal types remain unchanged. A
scalar/bus collision or non-contiguous set of indices is an error.

Layout text layers contain text objects only. Do not create square, box, or
polygon marker geometry on a text-purpose layer. Pin rectangles remain on the
corresponding routing-metal layer.

The pad CSV format is:

canonical_pin_name,project_pin_name,type,x,y

canonical_pin_name is the canonical slot such as W01. For an allocated
participant pad, project_pin_name is the original project pin name prefixed by
the team code, for example A01_RST. It is empty for pads not allocated to that
project. type is the I/O macro name. x and y are micron
coordinates at the center of the single square on the configured GDS marker
layer/datatype pair (37/0 by default for GF180), within that I/O macro after
applying the DEF instance placement and orientation. The CSV coordinates must be derived from the source I/O GDS
geometry, not from the LEF macro bounding box. Break, filler, and corner instances are
excluded. The configured marker layer/datatype must be searched recursively through the complete I/O
macro hierarchy. The search must virtually flatten and merge the recursive
geometry in macro-local coordinates before selecting the square and applying
the top-level DEF transform. DEF orientation transforms must include the
normalization translation implied by the macro's declared LEF SIZE; applying
only a rotation/reflection matrix is incorrect for every orientation except N.
Missing LEF SIZE data or ambiguous square marker geometry is a deterministic
error.

***Key rule:** Physical slot order must always be represented explicitly. Do not derive it from words such as clockwise, counter-clockwise, left-to-right, or package orientation when an ordered list can be provided instead.*

### **32\. GDS project audit**

The installed `chipathon-audit` command audits successfully downloaded project
layouts from any working directory. Its KLayout inspection helper must be
included in the installed package, without dependence on a source checkout.
The repository's `chipathon2026-system/scripts/gds_project_audit.py` entry
point remains supported. This section is the sole
authoritative specification for that audit; no separate audit specification is
maintained.

#### **32.1 Inputs and project selection**

The audit reads the GDS download report and emits one CSV row for each project
record containing a successful `GDS saved:` entry. Summary and failed-download
records are skipped. From each successful record it obtains the team code,
local `info.yaml`, exact `TOP_LAYOUT`, and local GDS path. Relative paths are
resolved from the report working directory. The named `TOP_LAYOUT` must exist;
the first KLayout top cell is never an implicit substitute.

The saved GDS must be a usable binary, not a Git LFS pointer. The downloader
recognizes LFS pointers, retrieves the object through the Git LFS batch API,
applies returned download headers, and verifies both declared byte count and
SHA-256 before emitting `GDS saved:`. A valid existing binary may be reused,
but an existing pointer must be replaced. Missing files, unresolved pointers,
failed transfers, or identity mismatches are project download failures.

Each `info.yaml` pin requires a unique name and one canonical I/O type:
`power`, `ground`, `analog`, `input_cmos`, `input_schmitt`, `bidirectional`, or
`bidirectional_24ma`. Analog `secondary_esd` metadata is optional and does not
change audit categorization or counts.

#### **32.2 Geometry measurements**

`width` and `height` are the dimensions in microns of exactly one rectangular
shape placed directly in `TOP_LAYOUT` on the configurable PR-boundary layer,
default `0/0`. Missing, multiple, nonrectangular, or hierarchical-only boundary
geometry is an error.

`computed_width` and `computed_height` are the transformed physical-content
bounding-box dimensions. Missing top-level PR_bndry on layer 0/datatype 0
is a nonfatal diagnostic: print a team-qualified error, leave PR-boundary
dimensions blank, and continue physical-content measurement and pin auditing.
This diagnostic alone does not fail `--strict`; independent content or pin
errors retain their normal failure behavior.

`computed_width` and `computed_height` are the transformed physical-content
bounding-box dimensions used for project-block selection. Standard-cell
membership is defined exclusively by exact, case-sensitive GDS cell-name
membership in the `MACRO` declarations of the configured standard-cell LEFs;
cell-name prefixes are never guessed. By default the configured LEFs are every
`*.lef` under
`<TECH_PDK>/libs.ref/gf180mcu_fd_sc_mcu7t5v0/lef`, replaceable by repeated
`--std-cell-lef` options.

A cell influences project type only when it contains direct non-text geometry
on a mapped poly, diffusion, or MIM-cap layer. Via cells and other cells with
only metal/cut geometry are ignored. Relevant cells are divided by exact LEF
macro membership: only standard cells means `Digital`, only non-standard cells
means `Analog`, and both means `Mixed signal`.

A standard-cell macro is excluded from the computed boundary when its LEF `CLASS` contains a whole word
`WELLTAP`, `TAP`, `SPACER`, `FILL`, `ENDCAP`, `ANTENNACELL`, `TIEHIGH`, or
`TIELOW`, case-insensitively. Because GF180 buffer and delay cells use only
`CLASS CORE`, also exclude exact GF180 macro families whose final name segment
matches `buf_<drive>`, `bufz_<drive>`, `clkbuf_<drive>`, or
`dly<variant>_<drive>`. These name-family exclusions apply only after the cell
has been established as a standard-cell macro by the configured LEF. A project
Computed geometry does not depend on this type classification. It is always
the union of: (1) transformed geometry on all GDS layers from matched macro
cells remaining after these exclusions, including recognized standard cells
that contain no semantic device-layer geometry; and (2) transformed geometry
on the semantic poly, diffusion, and MIM-cap layers from non-standard cells.
Cells whose names contain
`secondary_esd`, case-insensitively, and their complete hierarchy are excluded.
There is no hard-coded semantic-layer fallback. Unreadable LEFs or layer
properties or missing semantic mappings leave the computed dimensions empty
and add a deterministic audit error without discarding valid PR-boundary
dimensions. If selection yields no physical shapes (including when all shapes
are excluded), return computed width and height of 0,0 and an origin-zero
computed bounding box without a content-measurement error. Preserve the normal
project classification and independent PR-boundary diagnostics. A nonempty
selection with a nonpositive-area bounding box retains its measurement error.

For GF180, the layer-properties semantic mapping recognizes `Poly2` as poly,
`COMP` as diffusion, and `FuseTop` as MIM-cap geometry. In the GF180 `.lyp`
these labels may appear as the prefix of `<source>` values such as
`Poly2 30/0@1`, `COMP 22/0@1`, and `FuseTop 75/0@1` while `<name>` is empty;
the parser must accept both that representation and the conventional form with
the semantic label in `<name>` and only `layer/datatype@view` in `<source>`.

#### **32.3 Ordered power/ground grouping**

The ordered `info.yaml` pin list is partitioned into groups. The first pin
starts the first group. A second `power` encountered in a group starts a new
group at that power pin; independently, a second `ground` starts a new group at
that ground pin. Signal pins remain in the current group. Every completed and
final group must contain exactly one power and exactly one ground. Incomplete
groups add an audit error but do not prevent the remaining text and geometry
checks.

#### **32.4 Top-level text and interface matching**

Only text placed directly in `TOP_LAYOUT` participates. Unique spelling and
occurrence count are retained. Base names match case exactly; terminal
suffixes match without regard to case, with the layout spelling used by DEF
and Verilog. Text containing `.` is ignored before
unmatched processing.

Power, ground, and analog each require exactly one direct text name equal to
the configured pin name. Input CMOS and Schmitt pads require the configured
base name as their data port. Bidirectional pads recognize names derived by
inserting `_IN` and `_OUT` before any trailing bus index; at least one of those
two data names or the bare base name is required. The bare name aliases only
`_OUT`; all matching names follow the resolution and ambiguity rules above.

Optional digital control names are recognized but never required. A control
suffix is inserted before a trailing `[<decimal-index>]`. Recognized controls
include the terminals applicable to the selected GF180 I/O macro, including
`IE`, `OE`, `PU`, `PD`, `PDRV0`, `PDRV1`, `SL`, and `CS`. Scalar and indexed
forms accept either suffix case while preserving exact base-name case. An index after the suffix, a nondecimal
index, an inapplicable terminal, or a name belonging to another configured pad
is not recognized.

A configured one-to-one pin missing its required text, or a digital pad failing
its required data-port check, is prefixed with `*` in its compact category
field and produces a detailed error. Optional missing controls do not produce
errors. `unmatched` contains each remaining unique direct top-level text once
after recognized data and optional controls have been removed.

#### **32.5 CSV and failures**

The exact CSV columns are:

```text
Team,Top_cell,gds_file,width,height,computed_width,computed_height,type,ws_def_ready,gf_def_ready,drc_ready,lvs_ready,power,ground,analog,input_cmos,input_schmitt,bidirectional,bidirectional_24ma,unmatched,errors
```

`type` is exactly `Analog`, `Digital`, or `Mixed signal` according to the
device-layer classification above. If no device-layer geometry determines a
type, use `?`; this does not clear valid computed dimensions obtained by the
type-independent measurement rule. Record other classification failures in
`errors`.

The four readiness fields are read from `project.ws_def_ready`,
`project.gf_def_ready`, `project.drc_ready`, and `project.lvs_ready` in
`info.yaml`. Emit `Y` only for a YAML Boolean `true`, `N` only for a YAML
Boolean `false`, and `?` when `project` is missing or not a mapping, when the
key is missing, or when its value has any other YAML type or spelling.

`gds_file` displays the filename while the full path remains internal. Every
pad-type and unmatched field has `<count>:<space-separated-names>` form and is
`0:` when empty. Repeated layout text counts once for matching/unmatched but
retains its occurrence count for diagnostics. The audit prints overall totals
for every pad type.

Per-project problems are accumulated in `errors` and do not prevent other
successfully downloaded projects from being audited. These include missing
inputs, malformed or duplicate pins, unknown types, invalid grouping, missing
top cell or PR boundary, interface mismatches, and computed-size failures.
`--strict` returns nonzero if any successfully downloaded project has an audit
error.

## Part III — Reviewed update workflow

`chipathon-workflow` orchestrates explicit `prepare`, `stage`, and `build`
operations. Configuration paths resolve relative to the workflow YAML; run
records reside outside the separate download and staging trees. Their roots
are independently overridable workflow YAML variables: `data_root` defaults
to `data`, and `staging_root` defaults to `integration-data`. These directory
names are defaults, not required names. Relative roots resolve against the
workflow YAML directory; absolute roots are accepted. Download and audit
commands receive the resolved `{data_root}`; integration and validation use
the resolved `{staging_root}` and the configurations generated from it.
Neither root may be equal to or nested inside the other. No separate verified
tree is required.

Preparation downloads candidates and audits them, then records SHA-256 file
changes against staging. The user selects changed relative paths in the run's
`selection.json`; deletions require explicit selection too. Staging rejects
changed candidate or baseline hashes, preserves the previous staging tree,
and applies only selected files. The run records accepted input hashes.

Each workflow `chips` entry contains only `config`, a path to an integration
YAML relative to the workflow YAML (or absolute). Chip names and project
membership come exclusively from those integration YAMLs through the existing
integration parser. Duplicate workflow-level name/project declarations are
rejected. Referenced integration and base-chip YAML hashes participate in the
run configuration identity so edits invalidate resume.

Build uses staged inputs and the referenced chip YAMLs to run affected
integrations first, then updated individual project DRC and LVS, then affected
top-level DRC and LVS. Integrations generate the project LVS configurations
consumed by validation. Commands are configured as argument arrays, without
implicit shell evaluation. Checks must return nonzero for validation failure
(including DRC violations). Failure stops dependent stages. Successful commands
may be resumed with unchanged configuration and staging hashes. Every command
has a retained log, arguments, and exit status. Project and top-level checks
are distinct required stages; stale extraction must not be explicitly reused.

The downloader additionally supports opt-in `--incremental`, an exception to
the default complete-directory recreation behavior. It resolves each repository's
current default-branch commit and reuses previously downloaded files only when
repository identity, commit ID, and recorded file hashes agree. A changed or
locally modified project is downloaded again, retaining prior project data under
`<data_root>/.history`. Repository dates remain diagnostic; commit IDs determine reuse.
Default download behavior remains unchanged.

Every incremental download invocation rewrites the complete `download.report`
(or the explicitly selected `--report` path), including reused projects,
refreshed projects, and current failures. Project records follow the current
repository-list order, not cache order or changed-project order. Within each
record the existing report field order, file hashes, and source warnings are
preserved. Successful and failed totals cover the complete current repository
list, including reused projects.

Installed integration and LVS commands default tool paths relative to the
repository containing their package source: `<repo>/build/padring` for padring
and `<repo>/build/tools/extra_be_checks` for LVS tools. They remain overridable
with `--padring` and `--lvs-root`. Integration obtains missing LVS tools through
the existing repository acquisition mechanism. Editable installation retains
this association with the source repository regardless of the invoking directory.
Workflow command templates additionally expose `{repo_root}` for explicit
repository-relative resource paths.

Workflow command arguments expand `$VAR` and `${VAR}` environment references
before workflow placeholder substitution. Unset or empty referenced variables
fail before executing any commands. Expansion preserves argument boundaries
and performs no shell evaluation. Expanded commands participate in the run
configuration identity; changing referenced environment values invalidates
resume. The example uses `PDK_ROOT` and `PDK` for all PDK arguments.

Workflow YAML accepts a top-level `base_chip` path to override the base-chip
reference in every listed chip configuration. Relative paths resolve against
the workflow YAML directory; absolute paths are accepted. The same override
must be used during chip discovery and integration. Command templates expose
the effective absolute `{base_chip}` path for each chip; the integration
command passes it as `--base-chip`. The effective base-chip contents participate
in the run identity. When omitted, each chip YAML's base-chip reference applies.

Workflow YAML exposes `repo_list` and `block_data` file parameters. Relative
paths resolve against the workflow YAML directory; absolute paths are accepted.
Commands receive `{repo_list}` and `{block_data}` as absolute paths. Discovery
uses the selected block table; integration receives the same table through
`CHIPATHON_BLOCK_DATA`. Explicit repository-list and effective block-table
contents participate in run identity. Defaults are `repo.list` beside the
workflow YAML and the package's configured block table, respectively.

Workflow commands stream combined standard output and standard error to the
terminal while retaining the same output in each command's log. Logs are
flushed as output arrives. Each command's actual exit status determines
success or failure; output streaming must not mask validation failures.

Overall download output emits at most one source-quality warning per source
file, using the first diagnostic and appending ` ...` when multiple diagnostics
exist. Every diagnostic remains in the manifest and owner-facing download
report. Each attempted project download writes its full progress and warning
output to `<data_root>/.download_logs/<TEAM>.log`; reused projects retain their
existing logs. Operational download logs are excluded from staging candidates.

Staging is interactive when `selection.json` is absent or has an empty `files`
array; `--interactive` forces review of a populated selection. File review, selection and copying cover only projects referenced by the
workflow's chip YAMLs and their associated export documents. Exclude unrelated
projects and documents from candidates and changes on prepare and every stage
invocation, including selections saved by older runs. Preserve unrelated staged
files without proposing deletions. Download and its audit still cover all
repository-list projects. For each
changed project, show the latest downloaded repository commit date and ID,
plus staged/downloaded differences. Compare complete files, including changes
beyond line 100 or byte 65536. Limit only the displayed diff to 100 lines per
file, with an explicit truncation notice if additional diff output exists.
Do not truncate input data or individual lines. Full files remain available for
review and staging copies the complete approved files.
Offer skip, skip all remaining updates, replace, merge, individual
file selection, and quit. Skip all (`a`) skips the current and all remaining
projects without further diff previews or prompts, retaining earlier approved
selections. Persist the skipped decisions and continue normal staged validation
with current staged files plus any earlier approved changes; it is not quit. Replace approves all reviewed project changes,
including deletions. Merge approves candidate copies, preserves staged-only
files, and defaults to retaining existing `lvs_config.json` or the downloaded
manifest's configured LVS path. Allow additional files to be preserved.
Individual file selection requires explicit approval for each copy/deletion.
Show proposed operations and require confirmation per project. Save choices
and expanded approved paths to `selection.json` automatically. Complete all
review before mutating staging; quitting or selecting nothing leaves staging
unchanged. Existing baseline/candidate hash guards and staging backup apply.

After applying staging selections, run a separate staging audit before any
integration. Generate `<run_root>/staging.report` from the actual staged
`info.yaml` and LVS configurations, resolving layout paths and `TOP_LAYOUT`
from those configurations rather than the candidate download report. Include
staged projects even when they were not selected for update. Invalid staged
metadata must remain diagnostic, not be silently skipped. The configured
`staging_audit` command receives `{staging_report}` and writes a separate
`staging-audit.csv` and per-command log. The example uses `--strict`.
For older workflow configurations without `staging_audit`, derive it from the
download audit command by substituting the staging report and output CSV.
Staging audit failures retain the staged files and backup, block integration,
and are retried by `stage` or `build`; successful audits resume only with
unchanged staged hashes.

Root-level `download.report`, `download_manifest.json`, and the `.history/`
and `.download_logs/` trees are operational files, not participant candidates.
Exclude them from both sides of change selection. Staging ignores such entries
in older prepared change records, and candidate review guards do not compare
those operational download files. Existing staged operational files remain
untouched by participant staging.

Each repeated `stage` invocation refreshes candidate and staging hashes and
recomputes current participant-file differences. Earlier staging completion
does not bypass review. Repeated staging always prompts for current choices;
previous selections are not automatically reapplied. Preserve each attempt's
selection as `selection-N.json`, and preserve each applied attempt's backup
separately (`staging-before`, then `staging-before-N`). Hash checks immediately
before copying protect against changes during review. Changing staged inputs
invalidates prior staging audits, integrations and project/top-level checks;
archive their step records and logs and rerun them against the new hashes.
If no differences remain, report that and reuse a successful staging audit
only when staged inputs are unchanged. This supersedes the earlier audit-only
behavior for repeated stage invocations.

Workflow chip lists may reference only a subset of downloaded or staged
projects. Build ignores selected project/directory names not referenced by
those chips, including deleted backup directories, and reports them as skipped
rather than failing. Unreferenced export documents are likewise skipped. Only
referenced affected projects/chips trigger integration and DRC/LVS. Record
skipped selections and affected chips in run state; if none are affected,
report that no integration/check work is required.

The workflow integration command sequence must generate canonical project
DEF/interface artifacts before assembling each affected chip. Invoke
`chipathon-build-project-defs` for the chip configuration using the same staged
data, effective base chip, block table, PDK, and padframes directory consumed
by `chipathon-fullchip`. Generate all projects referenced by that chip, not
only projects selected in the current staging attempt. Generation failure
stops chip assembly. The example includes both commands in `commands.integrate`.

Canonical project DEF generation runs after staging applies approved files
and before the staging audit. Configure it under `commands.project_defs`;
invoke it for affected chips using staged inputs and the effective chip/base
configuration. Retain generated artifacts even when the subsequent audit
fails, so participants can use the interface to correct pin/text mismatches.
Integration remains gated on audit success. Generation is resumable and its
results are invalidated when staged hashes change. This supersedes generation
only during build; older integrate sequences containing the project-DEF
command are also recognized for pre-audit generation.

For integration-driven canonical DEF generation, request exactly the
project/block-variant pairs listed in the integration YAML, such as
`A43/ACV`. `chipathon-build-project-defs` invokes the corresponding
`project-def-<team>/<variant>` Make targets instead of unqualified team
targets that generate all fitting variants. Forward `CHIPATHON_BLOCK_DATA`
to Make's `BLOCK_DATA` setting so generation uses the same selected table.
Standalone unqualified project DEF targets retain their existing behavior.

Integration-driven project DEF builds are conditional per team/variant. Reuse
requires a matching input fingerprint and an existing, unchanged DEF/interface
pair. Fingerprint the project GDS contents, selected block geometry/table,
staged info/LVS configuration, base-chip definition, template, generator code,
PDK LEF/layer-property inputs, tool identity and generation options. Missing,
changed or untracked outputs rebuild. Record input and output SHA-256 hashes
in the variant directory only after successful generation. Workflow invokes
this freshness check before auditing even when its earlier DEF command passed.

Whenever integration or an LVS command sets up `extra_be_checks`, validate its
origin and required branch, then run `git pull --ff-only origin wafer.space-run1`
before using it. Missing checkouts are cloned first. Pull failure is a command
failure; do not silently use stale tools or reset local modifications. Record
the revision after the pull. Project and top-level workflow LVS checks use
the same setup behavior.

Non-validation integration updates `extra_be_checks` immediately after loading
the chip configuration, before project discovery and GDS assembly, so a later
integration failure does not prevent the pull. Print the absolute checkout
path, required branch and resulting revision during setup.

Workflow build also updates LVS tools before considering cached command
results when its integration command uses `chipathon-fullchip`. Honor its
`--lvs-root` override or the repository-derived default. Record tool revisions
and invalidate cached integration/check results when those revisions change.
Thus a resumed build still pulls without rerunning unchanged completed work.

Workflow DRC layout paths use the same runtime variable resolution as LVS:
resolve generated configuration references, then environment references such
as `$HOME` and `${HOME}` using the invoking environment plus generated LVS
environment overrides. Reject unresolved variables and missing layout files;
pass the resulting absolute path to KLayout without shell evaluation.

Workflow build supports positive integer `jobs` (default 4), overridable by
`--jobs`. Run affected chip integrations concurrently, then project checks
concurrently per chip/project, then top-level checks concurrently per chip.
Within each project or chip, DRC precedes LVS. Wait for each phase to finish
before the next; failures cancel pending tasks and block subsequent phases.
Serialize run-state writes and concurrent updates to the same LVS checkout.
Integration tasks sharing a declared LVS output directory must serialize;
the example assigns each chip its own LVS output directory to permit overlap.

Staged project validation consists of parallel per-project pipelines. Generate
needed DEFs first, then audit each staged project independently; start its DRC
only after that project's audit passes. Another project's failure does not
cancel these pipelines. Wait for all results, and block integration if any
staged project fails. Project LVS remains after integration; project DRC is no
longer repeated there. DRC reads staged metadata/GDS directly, without an
integration-generated LVS manifest. The existing integrated-manifest check
mode remains supported for LVS and top-level checks.

During staged validation, show one reusable live row per active worker,
up to `jobs` rows, with project name and current `auditing` or `drc checking`
status. Clear a worker's row when its project completes, and reuse the row for
its next project. Once all tasks finish, clear the live rows and print final
rows grouped by chip, with one sorted row per referenced project in each chip
showing its final status, such as `audit error`, `drc error`, or `passed`.
Update live rows in place on interactive terminals; emit status transitions
without escape codes on redirected outputs. Detailed subprocess output goes to per-project logs instead of
interleaving with the live table. Each project has a separate audit report/CSV;
combine audit CSV rows into `staging-audit.csv` after validation.

Persist per-project audit and DRC pass/fail results (`drc: null` when not run),
fingerprints, and status in run state and `projects/<team>/status.json`. Reuse
unchanged results, including failures, across staging/build invocations in
that run. Changes to project input contents, validation commands/code, PDK
inputs or tool identity invalidate the corresponding cached checks. Missing
or modified saved check artifacts also invalidate reuse. `--force-checks`
reruns checks explicitly. Fingerprints and logs remain per project, so updating
one project does not require rechecking unchanged projects. This supersedes
the earlier single staging audit and post-integration project DRC ordering.

Project DRC excludes `density.rb`, `dummy_comp.rb`, `dummy_metal.rb` and
`dummy_poly2.rb`. Use the GF180 deck's tag selection `all,-cup,-density,-dummy`,
where `dummy` selects all three dummy rule families, including every metal
level. Preserve the existing cup exclusion. Top-level DRC retains `all,-cup`
and therefore includes density and dummy checks. Explicit `--decks` remains
available to override these defaults. Do not modify installed PDK rule files.

Preparation may succeed with partial downloads. A nonzero download result is
recoverable only when that invocation wrote a fresh partial manifest and
report for the configured data root and recorded project failures. Preserve
the failed command's actual exit code and diagnostics in run state, continue
the download audit for available successful projects, and allow staging.
A stale manifest/report or a global failure without fresh partial results
remains fatal. Honor an explicit download `--report` destination.

Exclude failed projects, their `<TEAM>_failed` partial directories and their
export documents from candidate selection. Missing or incomplete downloads
must not create deletion proposals for those projects' existing staged files.
Stage/build validation uses the actual staged files, allowing retained good
versions to be audited, checked and integrated. A project without usable staged
inputs still fails its own validation or integration requirements normally.

Live progress allocates at most `min(jobs, project_count)` worker rows, not
a row for every queued project. Clear the entire row before each update and
before writing final results, preventing leftover characters. Never switch
rendering based on the number of projects or terminal height.
`--progress auto|tty|plain` (or YAML `progress`) selects rendering; auto uses
in-place rendering on TTYs and plain transitions for redirected output. No
TERM capability condition is required. Plain output suppresses identical
status transitions. Final staged validation results are grouped by chip in workflow configuration
order, with a chip-name header followed by project names and their final
statuses sorted by project name and indented two spaces beneath the header. A project referenced by multiple chips appears
under each chip, while validation still runs once per project.

Staged project DRC uses the GDS path returned by integration's shared
`resolve_project_data` resolver. Bare `LAYOUT_FILE` paths and `./` paths are
relative to `<staging_root>/<TEAM>`, just like `$UPRJ_ROOT/` or `${UPRJ_ROOT}/`
paths, never relative to the workflow process working directory. Configured
variables are resolved before repository-path normalization. Do not modify
the participant LVS configuration to achieve this normalization.

Project DRC cache validity depends exclusively on the selected GDS contents
(SHA-256), or an explicit `--force-checks` request. Changes to metadata,
`TOP_LAYOUT`, repository contents, validation code, commands, PDK/rules or tool
versions must not rerun DRC when GDS bytes are unchanged. Renaming or moving
the selected file without changing its bytes also does not invalidate DRC.
Missing or modified marker databases do not automatically rerun DRC; use force
to regenerate them. This supersedes the earlier broader DRC fingerprint and
artifact-invalidation rules; audit invalidation remains independent.

Retain DRC pass/fail separately from audit state, including when a later audit
fails. Persist shared per-project DRC records under the staging directory's
sibling `.chipathon-drc-cache/<staging-root-hash>/` so new run directories can
reuse results for the same staging root. Reused marker database paths continue
to point to the original run's artifact. An initial check is required when no
GDS-keyed result exists; existing older cache records may need one such check.

When choosing a project DRC result, prefer any valid matching-GDS record from
run state, the project's status file, or the shared cache. A stale shared-cache
record must not override a matching run-local result. Cached results transition
directly to final status without showing `drc checking`. Record the DRC
decision (run/reuse/not run), reason, current/cached GDS hashes, cache source,
resolved GDS path and force flag in project status and `drc-decision.json`,
including before launching a new DRC process.

Canonical DEF freshness tracks only relevant DEF-generation modules, not
unrelated integration, workflow, audit, DRC or LVS Python modules. Track the
selected variant's effective geometry, slots and blockages rather than hashing
entire base-chip YAML and block-table files. Equivalent selected geometry in
different chip configurations must reuse the same team/variant artifact.
Normalize legacy broad stamps by ignoring dependencies removed from the current
fingerprint, without forcing regeneration solely for that normalization.
Print specific reasons for each rebuild, including changed relevant inputs,
selected geometry/options, and missing or modified outputs.

Project status distinguishes a completed DRC with violations (`drc fail`)
from an inability to execute or complete the check (`drc error`). The DRC helper
writes `drc-status.json` with outcome `passed`, `violations`, or
`execution_error`. Persist the outcome in project status and the GDS-keyed
cache. Audit remains pass/fail; DRC uses pass/fail/error as defined below. Reused cached
failures retain this distinction; older cached failures may infer violations
from their marker database without rerunning DRC. Clear active worker lines
for either final failure status. Missing layout, tool/deck/process failure,
or missing/invalid reports are execution errors.

Final project `status.json` DRC values are `pass` (completed without violations),
`fail` (completed with violations), or `error` (not run, unable to complete, or
missing marker database). Display `drc fail` for violations and `drc error` for
execution/missing-report errors. Audit-blocked checks record `drc: error` with
`drc_outcome: not_run`. Running/pending checks may temporarily have null status.

Reconcile cached records without rerunning DRC: if a recorded or expected
`.lyrdb` is absent, change any stale pass/fail result to `error` and persist
the correction in run state, project status and the shared DRC cache. GDS/force
rules still control execution; report absence alone does not launch DRC.
Store the absolute input `gds_file` in project status, the shared cache and
the standalone helper's `drc-status.json`. Existing decision records also
retain the resolved input path.

Pre-audit canonical DEF freshness checks cover every project/variant listed
in every chip YAML referenced by the workflow, in configuration order. Do not
filter this coverage by staging selections or affected-chip detection. The
per-pair fingerprint still decides whether generation is necessary; checking
all configured chips does not mean rebuilding up-to-date DEFs. This applies
both during staging and during build's pre-audit checks.

After download, generate standalone per-project LVS configurations under
`<run_root>/download-project-configs/<TEAM>/lvs_config.json`, with a manifest
recording original files, GDS paths, hashes and per-project generation errors.
Resolve includes, normalize project-relative layout/source paths, preserve
original top names and standalone extraction settings, and apply established
legacy SPICE transformations only to separately generated source copies.
Participant metadata/configuration/source files remain untouched. These
configurations require no integrated chip artifacts. Recreate standalone
configs from the actual staged files under `staged-project-configs` before
staged validation so preserved local settings are respected. Integrated
namespace/wrapper/top-level configuration remains an integration-time stage.

Download audits cover all projects in the complete current download report,
including unchanged projects reused by incremental downloads, independently of
workflow chip membership. Write the audit CSV to `<data_root>/audit.csv`.
`{download_audit_report}` resolves to the complete download report (including
an explicit download `--report` destination), and `{download_audit_csv}` resolves
to `<data_root>/audit.csv`. Legacy `{run_root}/audit.csv` audit output arguments
are redirected there. The CSV is operational metadata and is excluded from
participant staging selections. Preparation downloads every repository in the
repository list; incremental downloads refresh changed projects and retain
unchanged projects, then rewrite the complete `<data_root>/download.report`
(or explicit `--report` destination) in repository-list order.

Staged audits cover only projects referenced by the workflow's chip YAMLs.
Do not audit unrelated staged directories. DEF generation remains restricted
to the exact project/variant pairs in all configured chip YAMLs. Download may
still acquire all repo-list projects and prepare their standalone configs.

After a project's staging audit passes, the same project worker runs DRC then
standalone LVS using its modified
`staged-project-configs/<TEAM>/lvs_config.json`. Do not wait for integration or
use integrated wrapper/namespaced configurations for this standalone check.
Run LVS even when DRC reports violations or an execution error; audit failure
blocks both. Parallelism remains bounded by `jobs` project workers.

Expose `lvs checking` in active worker rows and persist per-project `lvs`
pass/fail, configuration path, fingerprints, errors and logs. Final status may
include both DRC and LVS failures. Reuse LVS results only when project files,
modified configuration, checker/tool inputs and saved logs are unchanged, or
rerun with `--force-checks`. Provide `chipathon-workflow-check lvs --config`
for standalone configurations, with independent extraction/output directories.
Project LVS is no longer repeated after integration; build retains integrated
top-level DRC/LVS. This supersedes the earlier post-integration project LVS
ordering.

Skipping all updates on a new run does not skip staged validation. If a staging
tree exists, snapshot it and run referenced project DEF freshness checks and
audit/DRC/LVS pipelines even when no files were selected. Reuse eligible cached
results normally. Explicitly quitting review still cancels validation. Check
that staging did not change during interactive review before accepting the
snapshot. Missing staging trees cannot be validated.

Standalone project LVS executes, in order:
`set_lvs_env.py -c <modified-project-config>`,
`run_full_lvs <modified-project-config>`, and
`check_extraction <project-work-root>/ext`.
Let `run_full_lvs` perform its native extraction; do not invoke `run_extract`
separately, pass `--noextract`, or repair/rewrite extracted project netlists.
After successful environment setup, collect extraction diagnostics even when
`run_full_lvs` returns failure. Preserve its nonzero exit status; otherwise
use the extraction check's status. Full-chip LVS keeps its existing extraction,
repair and comparison sequence. This supersedes the standalone forced-extraction
and netlist-repair behavior described earlier.

Project DRC execution remains keyed only by layout contents, or explicit force.
Project LVS execution is keyed by the selected original and modified LVS
configurations, referenced source files (including SPICE includes and prepared
source copies), and layout contents. Unrelated project metadata/files,
repository or checker-code changes, tool revisions, command changes and missing
logs do not themselves trigger LVS. Normalize run-directory references in
modified configurations so equivalent inputs in a new run can reuse LVS.
Persist results under the staging sibling `.chipathon-lvs-cache`, scoped by
staging-root hash and project. Preserve original log paths when reusing a
result. `--force-checks` reruns both checks. This supersedes the earlier broad
LVS fingerprint and saved-log-invalidation rules.


Staged validation gates integration/build only on audit errors. Project DRC
violations, DRC execution errors and standalone LVS failures remain recorded,
cached and displayed, but do not fail staging or prevent build from assembling
chips. Run both checks after a successful audit as before, including LVS after
DRC failure. Reused failures have the same nonblocking behavior. Audit failures
still block integration and skip that project's DRC/LVS. This supersedes earlier
requirements that any staged check failure blocks integration. Assembly and
top-level check failures retain their existing failure behavior.


Concurrent build tasks retain subprocess stdout and stderr in separate
per-command, per-chip logs under the run directory; do not stream their output
to the shared display. Show reusable live worker rows, bounded by jobs and the
number of chip tasks, with chip identity and integrating, DRC or LVS checking
status. Use the same auto/tty/plain rendering and row clearing as staging.
After build task phases finish or fail, clear the live rows and print a build
summary grouped by chip in workflow configuration order. Each chip header
includes top-level DRC and LVS status (pass, fail, error or not run), followed
by its projects sorted by name, indented two spaces, with their staged check
statuses. Include cached results; do not label skipped checks as passing.
Keep existing phase ordering, caching and failure propagation.


Active project and chip worker rows include elapsed runtime in HH:MM format,
measured with a monotonic clock from the worker's first active status for that
project/chip task. Preserve elapsed time across status changes within the task;
reset it when a worker starts a different project/chip. Refresh active rows
every 60 seconds even when subprocesses produce no output. TTY output updates
in place; plain output emits updated elapsed lines without escape sequences
and suppresses identical lines. Stop refreshing completed workers and shut down
the refresh timer before clearing rows and printing final summaries.


Build freshness is tracked per chip in run state (`chip_checks`) and
`<run_root>/chips/<chip>/status.json`, independently of staging selections.
Check every configured chip. Missing chip status requires assembly and
chip-level DRC/LVS, even if no project updates were selected. Fingerprint the
selected GDS contents for every referenced project, staged project inputs,
chip/base-chip definitions, selected block table, build commands and recorded
tool revisions. Any project GDS update makes its chips outdated and invalidates
their assembly and top-level checks. Unchanged successful chip results are
reused; incomplete or failed phases resume without repeating successful phases.
Persist integration, DRC and LVS outcomes separately with inputs and command
records. An integration failure blocks checks only for that chip; finish
assembly of other chips and check those that integrated successfully before
reporting overall build failure. This supersedes selection-only affected-chip
detection and integration failures blocking checks on unrelated chips.


Build uses bounded per-chip pipelines: integration, then top-level DRC, then
top-level LVS. Each chip starts its checks immediately after its own integration
succeeds, without waiting for other chip integrations. At most `jobs` chip
pipelines run concurrently. Failure blocks subsequent steps only in that chip's
pipeline; other pipelines finish. Pipelines sharing a declared LVS output
directory serialize for their complete duration to prevent assembly overwriting
artifacts while checks read them. Preserve per-command caching, logs, chip status,
live worker rows and final summaries. Chip elapsed runtime continues across the
entire pipeline. This supersedes the global barrier between integration and
top-level checks.

The final build failure message lists each task error on its own indented line
under `ERROR: Build tasks failed:`, retaining the associated log path.


Successful chip pipelines are shared across run directories under the staging
sibling `.chipathon-chip-cache/<staging-root-hash>/<chip>/<fingerprint>.json`.
Retain integration/DRC/LVS status, inputs, command records, source run and hashes
of retained artifacts/logs. Prefer matching run-local results, then matching
shared results. Reuse a successful shared result only while its saved outputs
and logs exist and match; preserve original artifact/log paths rather than
claiming they were generated in the new run. Missing/modified retained outputs
require rebuilding. Failed or incomplete pipelines resume within their original
run; another run starts a fresh pipeline. `--force-checks` bypasses chip check
reuse; when a cross-run result supplies integration, regenerate integration in
the current run before forced checks so commands find their current-run inputs.

GDS identity for project DRC/LVS and chip freshness/artifact validation ignores
only the BGNLIB and BGNSTR date/time payloads and zero padding after ENDLIB.
Use a versioned SHA-256 over the remaining record stream without rewriting GDS.
Names, text, properties, hierarchy, units, layers, geometry and record ordering
remain significant. This is conservative timestamp-insensitive identity, not
geometric canonicalization. Non-GDS or malformed streams fall back to byte hashes;
do not silently discard unknown data. Normalize GDS entries in chip project-file
fingerprints as well, so raw file hashes do not override timestamp-insensitive
identity. Byte hashes remain in download records, review guards and provenance.
This supersedes byte-only GDS freshness for these checks. Existing byte-keyed
GDS cache records may require one initial check to establish the new identity.


A chip DRC failure may continue to top-level LVS when its completed marker
counts equal the sum of completed project DRC marker counts for that chip,
compared per category (including Uncategorized), not merely by total count.
Count each `.lyrdb` item using its category text; count projects once per chip.
Use retained project report paths, including reused cache artifacts. Missing or
invalid reports, project DRC not run/execution errors, chip execution errors,
and unequal category counts block LVS. Persist counts, report paths and the
comparison decision in chip state and `chips/<chip>/drc-comparison.json`.
The exception permits LVS execution only: preserve the chip DRC failure and
overall failure result. This supersedes unconditional DRC-pass gating of chip
LVS; normal passing DRC continues to LVS as before.

## Relocatable LVS dependency archives

Provide `chipathon-package-lvs CONFIG -o ARCHIVE` and the source-tree wrapper
`scripts/package_lvs.py`. Resolve paths using the invoking environment, optional
integration LVS manifest `environment` (`--manifest`), and repeatable
`--env NAME=VALUE` overrides, in that precedence order. Follow INCLUDE_CONFIGS
recursively in JSON order using cf-precheck scalar overwrite semantics, resolving
file references with the scalar settings active at their point of use.
Resolve relative paths against the referring file's directory. Package all
nonempty file-valued configuration fields (`LAYOUT_FILE`, `*_FILE`, `*_FILES`,
MAGICRC, NETGEN_SETUP and LVS_SETUP), expanding globs, plus recursive SPICE
`.include`/`.inc`/external `.lib`, Verilog/SystemVerilog literal includes and
readmemh/readmemb data files, and static Tcl source dependencies. Skip SPICE
library section declarations and commented Verilog includes. Recursive source
includes retain their language even when child filenames have unusual suffixes.
Unresolved variables, missing files, unmatched globs, include/variable cycles,
incompatible reuse contexts and unsupported dynamic Tcl source paths are errors.
Do not evaluate shell expressions or execute participant sources/configurations.

Create a tar archive (gzip for .gz/.tgz) containing regular-file dependency
copies under `files/`, using paths relative to the invoking HOME (including
an explicit `--env HOME=...` override). Dependencies outside HOME go under
`external/` with safe relative names; never generate `..` archive members. Dereference referenced symlinks. Include a root relocated
`lvs_config.json`, executable Bash `setup_env.sh`, `manifest.json`, and usage text.
The setup script discovers its own extracted root, exports LVS_ARCHIVE_ROOT and
LVS_ARCHIVE_CONFIG, redefines referenced leading path variables under that root,
preserves required scalar environment settings, and assigns writable work/log/
signoff directories inside the archive root. Do not export unrelated environment
variables. Relocated JSON file/root settings point under LVS_ARCHIVE_ROOT;
relocated source includes use paths relative to their referring archived file.
Keep reference copies of rewritten configurations/sources under `originals/`,
with the original HOME prefix replaced by `$HOME` in textual content. Remove
that prefix from generated text, manifest references and setup scripts as well.
Never modify participant/input files or binary layout contents. The manifest
records archive-relative source paths, pre-redaction original checksums, archive
paths, relative root mappings and HOME-redacted dependency references. Package only
referenced files, not entire PDK/tool directories. Validate dependencies before
publishing the archive atomically, preserving an existing output on failure.

`chipathon-workflow prepare --force` refreshes an existing run directory,
including when workflow/configuration identity changed. Reject `--force` for
stage/build. Before resetting prepare, archive prior top-level state, selections,
reports and command logs plus per-project/per-chip status records under a unique
`prepare-before-N` directory. Preserve staging contents, staging backups and
review-attempt history. Clear command completion records so download and audit
actually rerun; refresh candidates/baseline and reset the current selection.
Retain eligible project/chip check caches, but require stage again before build
can proceed. Apply normal downloader options, confirmation and review/hash guards;
force does not authorize staging changes or suppress download confirmation.
A normal repeated prepare refreshes the run using the same archival and
review-reset behavior: rerun download checks and audits, refresh candidates
and baseline, preserve staging and eligible check caches, and require stage
again. `--force` remains available to accept changed workflow configuration.

Keep `<data_root>/audit.csv` as the latest owner-facing download audit and copy
newly written audit output to `<run_root>/audit.csv`, including when the audit
returns nonzero after writing its CSV. Do not copy a stale shared CSV when an
audit fails without producing fresh output. Separate runs retain their snapshots;
a forced prepare archives its old snapshot before replacing it. Full command
output remains in the run's audit logs.

Workflow prepare and stage operations additionally acquire an exclusive OS lock
keyed by the resolved download data-root path, independently of the per-run
lock. Store persistent lock files under the data root's sibling
`.chipathon-data-locks/<resolved-root-hash>.lock`, outside directories that the
downloader may recreate. Prepare holds the lock through download, audit and
candidate/baseline/report snapshots. Stage holds it through candidate reads,
interactive review, hash checks and copying/rollback, releasing it before staged
validation begins. Build does not read download candidates and does not acquire
this data lock. Different resolved data roots remain independent.

A competing prepare/stage fails immediately with the data root, lock-file path
and available owner metadata (PID, host, action and run directory). Acquire the
shared lock before any preparation refresh/state changes; `prepare --force`
does not bypass contention. Release on normal return, cancellation and errors;
use an OS-held lock so process termination releases ownership as well. Do not
unlink shared lock files, preventing different processes from locking different
inodes for the same root. Persistent unlocked lock files are not stale owners.
These locks coordinate workflow operations; direct downloader commands and
manual edits remain subject to existing review/hash guards.

Staging snapshots and hash guards are scoped to the current workflow's chip
YAMLs. Include every file in each referenced project directory and associated
export documents whose filenames begin `<TEAM>_`. Keep these hash maps in the
run's state.json; do not copy staged inputs into the run directory. Read only
referenced project trees when snapshotting staging, so unrelated changes or
symlinks do not interfere. Apply the same scope to prepare baselines, stage
review/copy guards, staged validation and build's before/after guards. Exclude
operational files and unrelated project/export paths.

Normalize saved baseline, candidate and staged hash maps from older runs to
this scope before comparing, without requiring a new prepare solely to remove
unrelated entries. Continue detecting additions, deletions or modifications
inside the scope, including during commands. Changes to unrelated staged files
must not invalidate validation or block build. This supersedes whole-staging
snapshot comparisons. Scoped guards are not isolation: overlapping projects
remain subject to change detection, shared dependencies outside the scoped
trees require separate tracking, and tool/output directory coordination is
unchanged.

Full-chip GDS assembly imports logos from the repository's
`art/CHIPATHON_2026_LOGOS.gds` (overridable with `--logos-gds`). Place unrotated,
unmirrored instances directly beneath `<chip>_lvs` before writing unfilled GDS
and running fill calculations:
IEEE_LOGO at (25,25), ORI_LOGO at (25,2810), SSCS_LOGO at (2810,25), and
ID_26NN at (2810,2810), all coordinates in microns, applied to cell origins.
NN is the final two digits of the integration YAML filename stem; for example
SSCS_2026_01.yaml selects ID_2601. Require the filename suffix and all selected
cells; missing cells fail rather than substituting another ID. Import the
selected cells' complete supporting hierarchy, namespacing supporting cells to
avoid collisions, and preserve physical dimensions across DBU conversion.
The logo geometry and its supporting cells must be reachable from the LVS
cell so fill calculations see them. Do not duplicate the logos directly under
the public top. Filled/unfilled final-GDS validation verifies direct LVS-cell
instances and placement. Include the logo specification in GDS assembly metadata
and its library hash in integration provenance and workflow chip freshness.
Invalidate previously cached assemblies with the older logo hierarchy when introducing this change.

Also instantiate the logo library's CHIPATHON_EXTRA cell directly beneath
`<chip>_lvs` at origin (30,250) microns before fill, with supporting hierarchy
preserved. Full-chip padring Verilog declares `wire VSS;`, assigns VSS to the
same primary ground node used by its existing ground-island assignments, and
instantiates exactly `CHIPATHON_EXTRA dummy_1 (.VSS(VSS));`. Use the existing
primary-ground selection rather than hardcoding a pad or floating net. This
extra instance is enabled for full-chip padring generation only; standalone
project padframe netlists do not acquire a device absent from their layouts.
The matching SPICE subcircuit is supplied by the integrator's LVS_ROOT technology
configuration; do not synthesize or modify that definition. Include this
physical/logical addition in chip-cache invalidation and placement validation.


The standalone `scripts/measure_project_gds.py` sizing helper follows the same
empty-selection rule as the audit inspector: no selected physical geometry
returns width/height 0,0 and an origin-zero physical bounding box, preserving
independent PR-boundary reporting and normal type classification. Apply this
for both direct `input_gds` and `input_manifest` invocation. A nonempty selection
with a nonpositive-area bounding box still reports its existing sizing error.


Post-integration Metal1 through Metal5 fill must honor the respective block
layers: 34/5, 36/5, 42/5, 46/5 and 81/5. Read blockers recursively from the
assembled hierarchy, including transformed project/logo cells beneath
`<chip>_lvs`, and subtract each block region from its own metal fill candidates.
Generated datatype-4 dummy geometry must not intersect its datatype-5 blockers;
still generate fill in otherwise eligible unblocked regions. A metal blocker
affects only its own metal level and does not add a new spacing halo.
Keep blockers and source geometry unchanged. Invalidate cached assemblies/checks
when introducing this fill behavior. Accept the optional fill thread-count
runtime setting as an integer even when supplied as a KLayout string variable.

## Pixelated raster artwork generation

`art/create_gds_logo.py` creates fixed-size physical pixel rectangles and merges
them with a boolean union. Default rectangle size is 0.5 × 0.5 microns, with a
configurable `--pixel-size` and coordinate `--grid` (default 0.5 micron). Pixel
size is positive, at least one grid step, and an integer grid multiple; the grid
is representable on the 0.001-micron output database unit. Optional spacing is
nonnegative and an integer grid multiple, applied between rectangles without
shrinking them. Fit whole pixels within the target envelope, preserving source
aspect ratio to pixel resolution, center on the grid, and resample the thresholded
mask using nearest-neighbor interpolation. Emit one rectangle per foreground
pixel, then merge without polygon smoothing/simplification or post-merge rescaling.
Retain holes and stepped boundaries. Reject empty output and envelopes too small
for a pixel. Preserve image thresholding, alpha compositing, inversion, optional
cropping, output layer/cell naming and the clamped fill-blocker options. Raster
blur is opt-in (default zero). Retain --simplify as an ignored compatibility
option, emitting a notice for nonzero values. Existing GDS artwork is not changed
unless the generator is explicitly run to regenerate it.

Also normalize legacy capacitor instances named with a leading C and model tag
`$[mim_1p0fF]` or `$[mim_2p0fF]` (case-insensitive). Prefix the instance name with X, replace the
model tag with `cap_mim_2f0_m4m5_noshield`, and map w/l parameters to
c_width/c_length, emitting width before length. Preserve terminal names/case,
parameter values/expressions and other parameters. Remove an optional stray
terminal backtick from this legacy syntax. Apply across subcircuits, leave
comments and unrelated models unchanged, and avoid reconverting X instances.
Record conversion counts/subcircuits and report progress separately for mim_1p0fF and mim_2p0fF alongside
existing legacy conversions. As with those conversions, modify generated source
copies only and make the derived LVS configurations reference them.

Integrated GDS cell names use the conservative supported character set of
ASCII letters, digits, underscore, dollar and equals; the first character is a
letter, underscore or dollar. Preserve permitted `$` and `=` characters. Replace
other characters (including periods, parentheses, commas, spaces and non-ASCII
characters) with underscores; prepend an underscore if required for the first
character. Do not infer a maximum name length without fabrication requirements.
Apply sanitization during project/padring subcell namespacing, to logo supporting
cells, and to other exported subcells before GDS write. Preserve already-safe
names. Resolve collisions deterministically with an original-name-derived hash
suffix, reserving existing safe names first, independently of source cell order.
Rename by cell identity so all hierarchy references remain connected and geometry
is unchanged. Record project source-to-final names and any additional final-layout
renames in the cell-name map. Keep public, LVS and integrated project top names
consistent with generated DEF/Verilog; reject unsafe protected top names rather
than silently making those artifacts inconsistent. Validate names/uniqueness
in both unfilled and filled streams. Invalidate prior chip caches for this change.

Project DRC and standalone LVS execute concurrently after that project's audit
passes. Chip-level DRC and LVS execute concurrently after that chip's integration
passes. Do not gate chip LVS launch on chip DRC outcomes or project-marker count
comparisons; retain those comparisons as diagnostics. Wait for both results,
including after either check fails, and preserve independent logs, fingerprints,
caches and existing final pass/fail semantics. Audit failure still blocks both
project checks; integration failure still blocks both chip checks. This
supersedes sequential DRC-before-LVS ordering and the chip DRC/LVS launch gate.

One owning project/chip worker coordinates both child checks and retains one
live row. Show `drc & lvs checking` while both uncached checks are active, then
`drc checking` or `lvs checking` after the other finishes. If only one check
needs execution, show only that check. Cached results never appear active.
Use `elapsed time HH:MM`, preserving the existing monotonic task timer and minute
refresh across transitions, then clear the row for final status. The jobs limit
still bounds project/chip workers; each may run up to two check subprocesses.
Serialize shared result/state writes, keep per-check output directories separate,
and do not allocate extra display rows for child check threads.

Audit validates every project's TOP_SOURCE interface from configured SPICE
and/or Verilog sources against the complete canonical project DEF net-name set.
Use actual generated project DEF PINS/NET names when --project-def-root is given;
otherwise derive the same interface using the shared project-DEF terminal naming,
pad-cell terminal policy and GDS case-resolution rules. Include all selected pad
controls, power/ground and analog signals. Require exact, case-sensitive equality:
report missing DEF nets, extra source ports and duplicate source ports. Order
is immaterial. Expand Verilog packed vectors into indexed bit names, supporting
constant/parameter arithmetic ranges, ANSI and traditional port declarations.
Use the configured TOP_SOURCE, not an assumed TOP_LAYOUT or first module.
Resolve existing LVS config includes, variables, source file globs and recursive
SPICE/Verilog source includes. SPICE continuation ports are supported; subcircuit
parameters are not ports. Missing top/source files, unresolved paths or unreadable/
unsupported interfaces are audit errors, not silently skipped checks.

Staged per-project audits pass the generated DEF root when available (including
configured project-DEF output roots). All generated variants for a project must
agree on interface net names. Audit cache fingerprints include this checker and
its shared naming/parsing dependencies plus the generated DEF contents. Keep
participant source/config files untouched. Store failures in the audit CSV and
final error list and return nonzero for source-interface failures even without
--strict, so stage/build cannot proceed past a mismatched audit.

Audit additionally checks containment of all layout geometry within the valid
single rectangular PR_bndry directly in TOP_LAYOUT (layer 0/datatype 0).
Recursively inspect every layer and all referenced cells, applying hierarchy
transforms and array placements. Do not apply the physical-content sizing
exclusions to this check: standard-cell fillers, secondary ESD, metals and other
non-device layers must also fit. Boundary-touching geometry is permitted;
geometry outside is an audit failure, reported per shape occurrence with
layer/datatype and local and transformed shape bounding boxes. GDS text containment uses transformed insertion points, since
rendered glyph outlines are not physical stream geometry. Preserve boundary
markers and source geometry. Keep existing missing/invalid PR-boundary diagnostics
separate; when no valid boundary exists, report containment as not checked rather
than claiming success. Retain valid content-size measurements independently.
Containment failures appear in the audit CSV/final error list and return nonzero
even without --strict, blocking staged validation/integration.

When required layout-text matching fails, add each remaining unmatched layout
text, with its exact spelling, to the project's detailed errors alongside the
missing expected names. Include these diagnostics in the errors CSV column,
command log and final team-prefixed error list, even with --quiet-text. Keep
recognized optional controls and intentionally ignored text excluded. Repeated
unmatched text appears once. This adds context to a matching failure; unmatched
text alone retains its existing nonfatal reporting behavior.

Ignore empty, invalid-bbox or zero-area boolean remainder regions in PR-boundary
containment diagnostics. Such regions are not outside physical geometry and
must never produce reversed bounding-box errors; text origins and zero-width
paths retain their separate checks.

Staged source-port audits select exactly the project/variant DEFs referenced
by the current workflow chip YAMLs, passing repeatable --project-def arguments.
Do not compare stale or unselected variants found in the output tree. Include
only selected DEF contents in that audit fingerprint. --project-def-root remains
an explicit standalone directory-wide option; --project-def takes precedence.
If selected variants genuinely disagree, identify the DEF filenames and their
missing/extra net names in the diagnostic.

During audit, silently skip missing source netlist files, missing recursively
referenced source includes and source globs with no matches. TOP_SOURCE need
only appear in one available configured source or included file; do not require
it in every source/library. Continue exact interface comparison for discovered
top definitions and fail if no available file defines TOP_SOURCE. Missing LVS
configurations/layout files, unresolved variables and unreadable existing source
files retain their errors. This supersedes audit source-file existence errors
and unmatched-source-glob failures; LVS execution still enforces its own inputs.


### Overlapping bidirectional base names

If configured base names differ only by an appended `_OUT` suffix (suffix
case ignored, base case and bus index exact), prohibit the explicit `_OUT`
output spelling for both signals. Their bidirectional output interfaces must
use the bare configured names, even without matching layout text. For example,
`rxd` and `rxd_out` use those names in DEF and Verilog, never `rxd_OUT` or
`rxd_out_OUT`. A text exactly equal to a configured base remains legal as that
base; other explicit output spellings for these signals fail generation and
audit with the offending names. Apply this rule to every member of a chain.


### Project source interface stubs

Whenever a project DEF is generated, write `<def-stem>_stub.v` and
`<def-stem>_stub.spice` beside it. These empty interfaces use the DEF DESIGN
name and its resolved PINS names, preserving case and layout aliases. Verilog
uses the project-side DEF directions and groups contiguous trailing indexed
terminals into packed `[highest:lowest]` ports, including nonzero ranges and
single-bit buses. Reject sparse buses, scalar/bus collisions, and mixed
directions within a bus rather than inventing terminals. Escape Verilog
identifiers when required. Verilog ports are sorted alphabetically by resolved scalar or bus base name
using case-sensitive lexical order. SPICE follows that same port order,
expanding each bus from highest to lowest index. Pack multiple scalar or indexed DEF
terminals onto each `.subckt` continuation line, wrapping at 80 UTF-8 bytes
including the `+ ` prefix (excluding the newline). Never split a terminal name;
a name too long to fit may occupy its own longer line. Finish with `.ends`.
Provide `generate-interface-stubs <project.def>` for existing DEF files.


Containment failures report each offending shape occurrence with its owning
cell name, shape type, layer/datatype, local bounding box, transformed top-level
bounding box, and accumulated instance transform. Coordinates are in microns.
For text, include its string and both local and transformed insertion points.
Keep per-shape details in displayed audit diagnostics and captured audit logs.
The CSV errors field contains only one `geometry outside PR_bndry` summary
per project with a pointer to the audit log, regardless of the number of
offending shapes. Preserve other error categories in the CSV.


### SRAM source model compatibility conversion

For SPICE sources from `gf180mcu_fd_ip_sram` (identified by library path or
SRAM subcircuit names), map `nfet_06v0` to `nfet_05v0` and `pfet_06v0` to
`pfet_05v0`, including `gf180mcu_fd_pr__`-prefixed models, ignoring model case.
Preserve comments and source originals. Apply alongside existing source
normalizations and write changed copies below the LVS build `sources`
directory. Generated project LVS configs reference these copies using
`$LVS_BUILD_ROOT`; include original/generated hashes and conversion counts
in source transformation metadata. Resolve PDK/LVS variables and SRAM source
globs to convert all matching files, including sources in included configs.
Shared external SRAM libraries remain library definitions rather than
cross-project participant definition conflicts.

The SRAM compatibility conversion applies equally to standalone/staged project
LVS configs and integrated chip configs. Standalone generated configs use
absolute paths to their own converted `sources/libraries` copies; retain
unrelated PDK/LVS references. Track both original and generated SRAM hashes
in the standalone manifest so staged LVS result fingerprints include them.


Combining per-project audit CSV reports into `staging-audit.csv` must preserve
complete diagnostic fields, including fields larger than Python CSV's default
131072-character limit. Raise the reader limit to the platform-supported
maximum; do not truncate diagnostics to fit that default.


Prepare audit failures are advisory: run every configured prepare audit, retain
its nonzero return code and log in run state, preserve this invocation's CSV
snapshot when written, and print a warning. Save candidates, baseline, changes,
and selection normally and complete prepare successfully despite audit failure.
Invalid audit command configuration or failure to launch remains an error.
Staging audit failures still block staged validation and build.


Retrying prepare after an incomplete attempt also clears prior command
completion records, so download checks and audits run again rather than
reusing successful commands from the previous attempt.


### Parallel prepare audits

Prepare runs the standard `chipathon-audit` command with up to workflow `jobs`
project workers (`--jobs` overrides the workflow configuration). An explicit
audit-command `--jobs` takes precedence. Audit every successful download-report
record, including unchanged projects, with isolated per-project stdout/stderr
capture. Preserve CSV rows, per-project diagnostics, configured pad totals,
final errors, and combined log ordering in download-report order independent
of completion order. Combine temporary project logs into the existing audit
command log and clean temporary files after completion.

Show live per-project `auditing`/`passed`/`audit error` worker rows using the
same display and elapsed-time refresh as stage/build. Use a separate progress
channel; progress and terminal escape sequences must not enter the combined
audit log or CSV. Clear live rows before displaying the combined audit output.
Keep prepare audit failures advisory and retain their status/logs. Direct
`chipathon-audit --jobs N` also supports ordered parallel audits; default to
one worker when invoked without the option outside workflow.


Repository revision/default-branch Git queries retry recognized transient
transport failures up to three total attempts with one- and two-second delays.
Do not retry recognized missing repository/ref or authentication/permission
failures. Preserve Git stderr (stdout fallback), repository/ref context, exit
status and attempt count in final errors; warnings report transient attempts.
Continue to resolve revisions from fetched Git metadata without an API fallback.


The resistor source normalization also accepts model `ppolyf_u_1k`, ignoring
case, alongside `ppolyf_u`. Prefix R-instance names with X, retain the model
and all three terminals unchanged, and convert legacy W/L parameter keys to
r_width/r_length. Already normalized parameter keys/values remain unchanged.
Apply through the existing generated-source copying and LVS config rewriting
flow; preserve originals and make repeated conversion idempotent.


### Accepting configuration changes without new downloads

`stage --accept-config-change` explicitly accepts changed chip/workflow
configuration in an already prepared run using existing download and staging
data. Never invoke download or prepare in this mode. Archive prior run state
and selection under `config-before-N`, record old/new configuration hashes,
invalidate staged command results, and require normal staging review and
validation under the new chip YAML scope before build. Dropped projects are
excluded from current guards, DEF generation, audits, and integration, but
their stored files are retained. Preserve project/chip check caches whose
normal fingerprints remain valid. Reject this flag on prepare/build and
reject use without an existing prepared candidate set. Changed configurations
without this explicit flag continue to fail the configuration identity guard.


When the configured project LVS output directory exists, cache reuse
additionally requires `work/ext/<TOP_LAYOUT>.layout.spice` to exist and be
nonempty. Missing/empty netlists within that directory invalidate both run-local
and shared LVS cache reuse for that project. If the entire LVS output directory
is absent, skip this artifact check and reuse results when the normal staged
input fingerprint matches. An absent directory never overrides changed inputs
or an explicit force-check request. Leave other projects
and valid DRC/audit caches eligible for reuse. Track extracted netlists among
LVS artifacts. For standalone project LVS, after successful environment
preflight, missing/empty layout SPICE requires deleting stale `layout.cells`,
invoking `run_extract`, verifying a nonempty layout SPICE was produced, then
`run_full_lvs --noextract` and `check_extraction`. Extraction failure stops
before comparison and retains its nonzero exit status. Preserve the existing
native project flow when the extracted netlist already exists; do not repair
project netlists.


On an actual project LVS invocation, remove stale `layout.cells` before
hierarchy checking/extraction. Stage records the GDS fingerprint used for each
LVS result; a changed (or unknown) extracted-layout fingerprint invalidates the
local layout SPICE and hierarchy list before invoking LVS. Source-only changes
with a known unchanged layout do not invalidate layout SPICE for this reason.
For direct project LVS calls, a GDS newer than the extracted SPICE also
invalidates that SPICE. Missing SPICE then forces extraction and comparison
through the existing project extraction flow. Unchanged cached LVS results
remain reusable under the established output-directory rules.


Prepare candidate snapshots and stage download rechecks traverse only project
trees referenced by that run's current chip YAMLs and their associated export
documents. Do not traverse all shared downloads and filter afterward: unrelated
trees, symlinks, and shared audit/report/history files must not interfere with
a run's scoped content guards. Another chip's prepare must not invalidate
unchanged project candidates or staged inputs in a disjoint run. These guards
compare file contents, not shared download/audit timestamps.


Final stage and build project result lines append separate DRC/LVS source-run
directories from the result caches actually used, including failed results.
For example: `  A38 [passed] drc runs/20261224-12, lvs runs/20261220-1`.
Shorten paths whose immediate parent is `runs` to `runs/<run-name>`; preserve
other directory paths. Fresh results name the current run and reused results
retain their original source run independently for DRC and LVS. Do not attach
old provenance to checks that were not run or whose results were not used.
Legacy entries without source-run metadata omit the unavailable suffix.
Active worker rows retain their existing status/elapsed-time format.


### Shared preparation import

A completed normal prepare writes an immutable `prepare.json` export snapshot
and records its SHA-256 completion marker in run state. Capture the resolved
download data root, successful downloaded project coverage from the manifest
(fall back to the workflow's projects when no manifest exists), content hashes
for those projects and associated exports, repository revisions/dates, audit
step statuses, and hashes of current audit logs and any fresh run-local audit
CSV. This export may cover more projects than the source workflow's own
candidate guards; those guards remain scoped to its chip YAMLs. Stage/build
must not rewrite the completed prepare export. A refresh/incomplete prepare
invalidates its completion marker until a new snapshot is committed.

`prepare --import-prepare <source-run>` initializes a destination workflow from
that snapshot without download commands, global audits, or preparation-time
source config generation/tool updates. Acquire normal destination run and
shared data locks. Require distinct source/destination runs, a completed
snapshot with a matching state completion marker, the same resolved data root,
and successful source coverage for every destination project. Verify only
destination-scoped current downloaded files against snapshot hashes, including
additions/deletions, and reject changed or currently unavailable projects.
Unrelated downloaded projects may have changed. Verify referenced source audit
artifacts before accepting import. Reject incompatible imports before refreshing
existing destination state. Source run files and project data remain untouched.

Initialize destination candidates from its scoped snapshot, compute a fresh
baseline against its own staging directory, derive changes, reset selection,
and require normal stage review/validation before build. Never import source
stage/build approvals or command completion records. Copy the source snapshot
and audit artifacts under `imported-prepare`, exposing any copied audit CSV at
`<destination-run>/audit.csv`, and record source run, snapshot hash and audit
statuses as provenance. Audit failures in the completed source prepare remain
advisory. Repeated imports use the normal prepare archival behavior, preserving
previous imported artifacts under `prepare-before-N/imported-prepare`.
Permit this option only with prepare. Older source runs without the completed
export must run prepare once with the updated tools before they can be imported.


Generated project DEF pins use one explicit `+ PORT` per pin rectangle,
each with its existing layer/geometry and `+ FIXED ( 0 0 ) N` placement.
Retain one logical PINS entry, net name, direction and use per terminal. This
lets KLayout's DEF importer produce one label at each rectangle rather than
one label for the entire multi-rectangle pin. Preserve absolute pin geometry,
logical interface metadata, and Verilog/SPICE stub port counts.


### Zero-area GDS geometry audit

Include `scripts/find_zero_area.py` in every project GDS audit. Reuse its
zero-area detection against the layout already loaded by the KLayout helper,
without a second GDS read or separate KLayout process. Inspect every cell and
layer (including unreferenced cells) once per owning shape; detect boxes,
polygons, and paths whose area is zero, excluding text. Logs identify each
shape's layer/datatype, owning cell, type and local coordinates in microns
(and path width/points). Keep the script's standalone file-checking CLI.

Zero-area geometry is an audit error even without `--strict`; prepare remains
advisory and staging audit failures block validation/build. Keep one concise
zero-area summary per project in CSV errors while preserving all detailed
diagnostics in audit logs. Changing the checker invalidates cached audit
results, independently of DRC/LVS caches. Existing physical-size measurements
and PR_bndry containment checks remain separate.


Generated Verilog module port lists and multiport named instance connections
use one port/connection per line, indented with commas between entries and
closing `);` on its own line. Apply to full-chip top, padring I/O/support
instances, project instances, and generated LVS wrappers. Preserve existing
port ordering, names, bus grouping, directions and connectivity. Compact
single-port extra-device instances remain acceptable.


Normalize R-prefixed `rm1`, `rm2`, `rm3`, and `rm4` source instances to
X-prefixed subcircuit instances, ignoring model case. Support two terminals
and an optional third terminal; preserve every terminal and model spelling.
Use the existing resistor W/L to r_width/r_length parameter-key normalization,
preserving values and already normalized parameters. Do not convert other rm
models or reconvert X instances. Retain the three-terminal requirement for
ppolyf_u/ppolyf_u_1k. Track rm conversion counts/subcircuits separately, and
apply through the existing generated-source copying/config rewriting flow.
