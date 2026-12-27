from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
from typing import Any, Iterable

import yaml

from .signal_names import bare_output_bases, prohibited_output_texts, layout_matches, split_bus

from .block_data import BLOCK_DATA_PATH, BLOCK_VARIANTS, BlockVariant, load_block_variants
from .constants import CELL_PROJECT_TERMINALS, GROUND_CELL, POWER_CELL, SPEC_BLOB_SHA
from .defparse import DefComponent, DefPin, DefRect, load_def
from .errors import ConfigError
from .lef import LefMacro, LefPin, LefRect, parse_lef_files
from .padring_cfg import safe_identifier


GF180_ROUTING_LAYERS = ("Metal1", "Metal2", "Metal3", "Metal4", "Metal5")
BUS_SUFFIX_RE = re.compile(r"(?P<suffix>(?:\[-?\d+\])+)$")




@dataclass(frozen=True)
class ProjectRect:
    layer: str
    top: DefRect
    extended: DefRect
    local: DefRect


def _transform_point(x: float, y: float, w: float, h: float, orient: str) -> tuple[float, float]:
    transforms = {
        "N": (x, y), "S": (w - x, h - y), "W": (h - y, x), "E": (y, w - x),
        "FN": (w - x, y), "FS": (x, h - y), "FE": (h - y, w - x), "FW": (y, x),
    }
    try:
        return transforms[orient]
    except KeyError as exc:
        raise ConfigError(f"unsupported DEF orientation {orient!r}") from exc


def _absolute_rect(rect: LefRect, macro: LefMacro, comp: DefComponent, units: int) -> DefRect:
    coords = []
    for x, y in ((rect.x1, rect.y1), (rect.x1, rect.y2), (rect.x2, rect.y1), (rect.x2, rect.y2)):
        tx, ty = _transform_point(x - macro.origin_x, y - macro.origin_y, macro.width, macro.height, comp.orientation)
        coords.append((comp.x + round(tx * units), comp.y + round(ty * units)))
    xs, ys = [point[0] for point in coords], [point[1] for point in coords]
    return DefRect(rect.layer, min(xs), min(ys), max(xs), max(ys))


def _decimal(value: Decimal | str | int | float, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ConfigError(f"{name} must be a decimal micron value") from exc
    if not result.is_finite():
        raise ConfigError(f"{name} must be a finite decimal micron value")
    return result


def micron_to_dbu(value: Decimal | str | int | float, units: int, name: str) -> int:
    scaled = _decimal(value, name) * units
    if scaled != scaled.to_integral_value():
        raise ConfigError(f"{name}={value} microns is not exactly representable with DEF units {units}")
    return int(scaled)


def block_size_fits(
    variant: BlockVariant, width: Decimal, height: Decimal, block_type: str,
) -> bool:
    if width <= variant.width and height <= variant.height:
        return True
    return block_type == "digital" and width * height < Decimal("0.9") * variant.area


def select_block_variants(
    *, project_width: Decimal | str | int | float,
    project_height: Decimal | str | int | float,
    pin_count: int,
    io_types: Iterable[str],
    block_type: str = "unknown",
    prboundary_width: Decimal | str | int | float | None = None,
    prboundary_height: Decimal | str | int | float | None = None,
) -> tuple[BlockVariant, ...]:
    width, height = _decimal(project_width, "project width"), _decimal(project_height, "project height")
    if width <= 0 or height <= 0 or pin_count < 0:
        raise ConfigError("project width and height must be positive and pin count must be non-negative")
    ordered_io_types = tuple(io_types)
    if len(ordered_io_types) != pin_count:
        raise ConfigError("ordered io_type count must match participant pin count")
    if (prboundary_width is None) != (prboundary_height is None):
        raise ConfigError("PR-boundary width and height must be provided together")
    if prboundary_width is not None and prboundary_height is not None:
        boundary_width = _decimal(prboundary_width, "PR-boundary width")
        boundary_height = _decimal(prboundary_height, "PR-boundary height")
        exact = [
            variant for variant in BLOCK_VARIANTS.values()
            if variant.width == boundary_width and variant.height == boundary_height
        ]
        if len(exact) == 1:
            variant = exact[0]
            if pin_count > len(variant.slots):
                raise ConfigError(
                    f"PR boundary exactly matches block {variant.code}, but it has only "
                    f"{len(variant.slots)} user I/O slots for {pin_count} pins"
                )
            if not _variant_endpoint_eligible(variant, ordered_io_types):
                raise ConfigError(
                    f"PR boundary exactly matches block {variant.code}, but its endpoint "
                    "power/ground requirement is not satisfied"
                )
            return (variant,)
    fitting = [
        variant for variant in BLOCK_VARIANTS.values()
        if block_size_fits(variant, width, height, block_type)
        and pin_count <= len(variant.slots)
        and _variant_endpoint_eligible(variant, ordered_io_types)
    ]
    if not fitting:
        raise ConfigError(f"no block variant fits {width} x {height} microns and {pin_count} pins")
    minimum_area = min(variant.area for variant in fitting)
    selected = [variant for variant in fitting if variant.area == minimum_area]
    if any(variant.code in {"BVE", "BHE"} for variant in selected):
        selected.extend(variant for variant in fitting if variant.code == "A" and variant not in selected)
    for corner in tuple(selected):
        family = "E" if corner.code == "D" else "C" if corner.code.startswith("B") else None
        if family is None:
            continue
        alternatives = [
            variant for variant in fitting
            if variant.code.startswith(family) and variant.area > corner.area
        ]
        if alternatives:
            next_area = min(variant.area for variant in alternatives)
            selected.extend(
                variant for variant in alternatives
                if variant.area == next_area and variant not in selected
            )
    return tuple(selected)


def _variant_endpoint_eligible(variant: BlockVariant, io_types: tuple[str, ...]) -> bool:
    supply_types = {"power", "ground"}
    if variant.code in {"EV", "CV"}:
        return bool(io_types) and io_types[0] in supply_types
    if variant.code in {"EH", "CH"}:
        return bool(io_types) and io_types[-1] in supply_types
    return True


def load_mapping(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read mapping {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("pads"), list):
        raise ConfigError("mapping YAML must contain a pads list")
    return data


def mapped_pads(mapping: dict[str, Any]) -> list[dict[str, Any]]:
    pads = [pad for pad in mapping["pads"] if isinstance(pad, dict) and not pad.get("generated")]
    try:
        indexed = [(int(pad["pin_index"]), pad) for pad in pads]
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError("every mapped participant pad must have an integer pin_index") from exc
    indexes = [item[0] for item in indexed]
    if len(indexes) != len(set(indexes)):
        raise ConfigError("mapping contains duplicate participant pin_index values")
    return [item[1] for item in sorted(indexed)]


def _lef_terminal(macros: dict[str, LefMacro], cell: str, terminal: str) -> LefPin:
    macro = macros.get(cell)
    if macro is None:
        raise ConfigError(f"LEF macro {cell!r} not found")
    pin = macro.pins.get(terminal)
    if pin is None or not pin.rects:
        raise ConfigError(f"LEF macro {cell} pin {terminal} has no RECT geometry")
    return pin


def _select_source_rects(source: DefPin, lef_pin: LefPin, *, metal2_only: bool = False) -> tuple[DefRect, ...]:
    layers = {rect.layer for rect in lef_pin.rects}
    if metal2_only:
        layers = {"Metal2"}
    rects = tuple(rect for rect in source.rects if rect.layer in layers)
    if not rects:
        wanted = "Metal2" if metal2_only else ", ".join(sorted(layers))
        raise ConfigError(f"padring DEF pin {source.name!r} has no required geometry on {wanted}")
    return rects


def _extend_and_translate(
    rects: Iterable[DefRect], *, slot: str, origin: tuple[int, int],
    size: tuple[int, int], extension: int,
) -> tuple[ProjectRect, ...]:
    rects = tuple(rects)
    side = slot[0]
    boundaries = {
        "W": {rect.x2 for rect in rects}, "E": {rect.x1 for rect in rects},
        "N": {rect.y1 for rect in rects}, "S": {rect.y2 for rect in rects},
    }[side]
    if len(boundaries) != 1:
        raise ConfigError(
            f"project-facing geometry for {slot} is ambiguous: expected one shared {side}-side boundary, found {sorted(boundaries)}"
        )
    boundary = next(iter(boundaries))
    expected_boundary = {
        "W": origin[0], "E": origin[0] + size[0],
        "N": origin[1] + size[1], "S": origin[1],
    }[side]
    if boundary != expected_boundary:
        raise ConfigError(
            f"project-facing boundary for {slot} is {boundary}, expected block boundary {expected_boundary}"
        )
    output = []
    ox, oy = origin
    width, height = size
    for rect in rects:
        values = [rect.x1, rect.y1, rect.x2, rect.y2]
        if side == "W":
            values[0], values[2] = boundary, boundary + extension
        elif side == "E":
            values[0], values[2] = boundary - extension, boundary
        elif side == "N":
            values[1], values[3] = boundary - extension, boundary
        else:
            values[1], values[3] = boundary, boundary + extension
        extended = DefRect(rect.layer, *values)
        translated = DefRect(
            rect.layer, values[0] - ox, values[1] - oy,
            values[2] - ox, values[3] - oy,
        )
        local = DefRect(
            rect.layer,
            max(0, translated.x1), max(0, translated.y1),
            min(width, translated.x2), min(height, translated.y2),
        )
        if local.x1 >= local.x2 or local.y1 >= local.y2:
            continue
        output.append(ProjectRect(rect.layer, rect, extended, local))
    if not output:
        raise ConfigError(
            f"clipping geometry for {slot} to user block (0,0)-({width},{height}) "
            "leaves no positive-area rectangles for the terminal"
        )
    return tuple(output)


def _invert_direction(direction: str | None) -> str:
    value = (direction or "INOUT").upper()
    return {"INPUT": "OUTPUT", "OUTPUT": "INPUT"}.get(value, value)


def _project_pin_name(user_name: str, qualifier: str | None = None) -> str:
    match = BUS_SUFFIX_RE.search(user_name)
    if match is None:
        if "[" in user_name or "]" in user_name:
            raise ConfigError(f"malformed or non-trailing bus syntax in project pin {user_name!r}")
        base, suffix = user_name, ""
    else:
        base, suffix = user_name[:match.start()], match.group("suffix")
        if not base or "[" in base or "]" in base:
            raise ConfigError(f"malformed or non-trailing bus syntax in project pin {user_name!r}")
    # Project terminals must retain their layout names, including differential
    # signs such as Vin+ and Vin-. Sanitizing these collapses distinct pins.
    if not base or re.search(r'[\s();"\\]', base):
        raise ConfigError(f"unsupported characters in project pin {user_name!r}")
    base_name = base
    return f"{base_name}_{qualifier}{suffix}" if qualifier else f"{base_name}{suffix}"


def _project_terminal_name(io_type: str, user_name: str, terminal: str) -> str:
    if io_type in {"input_cmos", "input_schmitt"} and terminal == "Y":
        return _project_pin_name(user_name)
    if io_type in {"bidirectional", "bidirectional_24ma"}:
        if terminal == "Y":
            return _project_pin_name(user_name, "IN")
        if terminal == "A":
            return _project_pin_name(user_name, "OUT")
    return _project_pin_name(user_name, terminal)


def resolve_layout_text_case(default_names: Iterable[str], layout_texts: Iterable[str],
                             *, base_names=None, output_aliases=()) -> dict[str, str]:
    """Resolve exact base spelling and suffix case, including bidirectional OUT aliases."""
    defaults, texts = tuple(default_names), tuple(layout_texts)
    if any(not isinstance(value, str) for value in texts):
        raise ConfigError('project GDS top-cell text values must be strings')
    if len(defaults) != len(set(defaults)):
        raise ConfigError('duplicate generated project pins')
    output_aliases = set(output_aliases)
    bases = set(base_names.values()) if base_names is not None else set()
    bare_outputs = bare_output_bases(bases)
    prohibited = prohibited_output_texts(
        bases, texts, [base_names[name] for name in output_aliases] if base_names is not None else [])
    if prohibited:
        raise ConfigError('prohibited _OUT layout names for overlapping base signals: '
                          + ', '.join(sorted(prohibited)) + '; use bare base names')
    resolved = {}
    for name in defaults:
        stem, index = split_bus(name)
        if base_names is not None:
            base = base_names[name]
        else:
            # Compatibility for direct callers; generation supplies explicit bases.
            match = re.fullmatch(r'(.*)_(PU|PD|IE|OE|CS|SL|PDRV0|PDRV1|IN|OUT)', stem, re.I)
            base = match.group(1) + index if match else name
        base_stem, _ = split_bus(base)
        qualifier = None if name == base else stem[len(base_stem) + 1:]
        if name in output_aliases and base in bare_outputs:
            resolved[name] = base
            continue
        matches = layout_matches(base, qualifier, texts, bare_alias=name in output_aliases)
        if len(matches) > 1:
            raise ConfigError(f'conflicting top-cell layout text spellings for project pin {name!r}: '
                              + ', '.join(repr(value) for value in sorted(matches)))
        resolved[name] = next(iter(matches)) if matches else name
    if len(resolved.values()) != len(set(resolved.values())):
        raise ConfigError('layout matching produces duplicate generated project pins')
    return resolved


def _rect_list(rect: DefRect) -> list[int]:
    return [rect.x1, rect.y1, rect.x2, rect.y2]


def generate_project_def(
    *, mapping_path: Path, padring_def: Path, lef_paths: list[Path],
    variant_code: str, design_name: str = "chipathon_project_interface",
    routing_layers: tuple[str, ...] = GF180_ROUTING_LAYERS,
    layout_texts: Iterable[str] = (),
) -> tuple[str, dict[str, Any]]:
    try:
        variant = BLOCK_VARIANTS[variant_code.upper()]
    except KeyError as exc:
        raise ConfigError(f"unknown block variant {variant_code!r}") from exc
    mapping = load_mapping(mapping_path)
    pads = mapped_pads(mapping)
    io_types = tuple(str(pad.get("io_type")) for pad in pads)
    if not _variant_endpoint_eligible(variant, io_types):
        endpoint = "first" if variant.code in {"EV", "CV"} else "last"
        raise ConfigError(
            f"variant {variant.code} requires its {endpoint} participant I/O to be power or ground"
        )
    if not routing_layers or any(not layer.strip() for layer in routing_layers):
        raise ConfigError("at least one non-empty routing blockage layer is required")
    if len(routing_layers) != len(set(routing_layers)):
        raise ConfigError("routing blockage layer names must be unique")
    capacity = len(variant.slots)
    if len(pads) > capacity:
        raise ConfigError(f"variant {variant.code} has {capacity} participant pin sites but mapping contains {len(pads)} pins")

    design = load_def(padring_def)
    macros = parse_lef_files(lef_paths)
    origin = tuple(micron_to_dbu(v, design.units, f"{variant.code} origin") for v in variant.origin)
    size = (
        micron_to_dbu(variant.width, design.units, f"{variant.code} width"),
        micron_to_dbu(variant.height, design.units, f"{variant.code} height"),
    )
    extension = micron_to_dbu(Decimal("1.0"), design.units, "pin extension")

    pin_defs: list[dict[str, Any]] = []
    names: set[str] = set()
    previous_slot_index = -1
    for index, pad in enumerate(pads):
        cell, instance, user_name, slot = (pad.get(key) for key in ("cell", "instance", "pin_name", "slot"))
        if not all(isinstance(value, str) for value in (cell, instance, user_name, slot)):
            raise ConfigError(f"invalid mapping entry: {pad!r}")
        if instance != slot or slot not in variant.slots:
            raise ConfigError(
                f"mapping pin {index} uses {slot!r}/{instance!r}, which is not a canonical slot in variant {variant.code}"
            )
        slot_index = variant.slots.index(slot)
        if slot_index <= previous_slot_index:
            raise ConfigError(f"mapping slots do not follow the authoritative {variant.code} pin order")
        previous_slot_index = slot_index
        component = design.components.get(instance)
        if component is None:
            raise ConfigError(f"padring DEF is missing mapped component instance {instance!r}")
        if component.macro != cell:
            raise ConfigError(f"padring DEF component {instance!r} uses {component.macro!r}, expected {cell!r}")

        io_type = pad.get("io_type")
        if io_type == "analog":
            terminals = (("ASIG5V", _project_pin_name(user_name), f"{slot}_ASIG5V", True),)
        elif io_type == "power" or cell == POWER_CELL:
            terminals = (("DVDD", _project_pin_name(user_name), slot, True),)
        elif io_type == "ground" or cell == GROUND_CELL:
            terminals = (("DVSS", _project_pin_name(user_name), slot, True),)
        else:
            cell_terminals = CELL_PROJECT_TERMINALS.get(cell)
            if cell_terminals is None:
                raise ConfigError(f"no project-facing terminal policy for cell {cell!r}")
            terminals = tuple(
                (
                    terminal,
                    _project_terminal_name(str(io_type), user_name, terminal),
                    f"{slot}_{terminal}",
                    False,
                )
                for terminal in cell_terminals
            )

        for terminal, raw_name, source_name, metal2_only in terminals:
            lef_pin = _lef_terminal(macros, cell, terminal)
            source = design.pins.get(source_name)
            if source is None:
                raise ConfigError(f"padring DEF is missing required pin geometry {source_name!r}")
            rects = _select_source_rects(source, lef_pin, metal2_only=metal2_only)
            transformed = _extend_and_translate(rects, slot=slot, origin=origin, size=size, extension=extension)
            out_name = raw_name
            if out_name in names:
                raise ConfigError(f"duplicate generated project pin name {out_name!r}")
            names.add(out_name)
            pin_defs.append({
                "name": out_name, "default_name": out_name,
                "user_pin_name": user_name, "terminal": terminal,
                "slot": slot, "instance": instance, "cell": cell,
                "direction": _invert_direction(lef_pin.direction or source.direction),
                "use": lef_pin.use or source.use, "rects": transformed,
            })

    resolved_names = resolve_layout_text_case(
        (pin["default_name"] for pin in pin_defs), layout_texts,
        base_names={pin["default_name"]: pin["user_pin_name"] for pin in pin_defs},
        output_aliases=[pin["default_name"] for pin in pin_defs if pin["terminal"] == "A"]
    )
    for pin in pin_defs:
        pin["name"] = resolved_names[pin["default_name"]]

    lines = [
        "VERSION 5.8 ;", 'DIVIDERCHAR "/" ;', 'BUSBITCHARS "[]" ;',
        f"DESIGN {safe_identifier(design_name)} ;",
        f"UNITS DISTANCE MICRONS {design.units} ;",
        f"DIEAREA ( 0 0 ) ( {size[0]} {size[1]} ) ;",
        f"PINS {len(pin_defs)} ;",
    ]
    for pin in pin_defs:
        lines.append(f"- {pin['name']} + NET {pin['name']} + DIRECTION {pin['direction']} + USE {pin['use']}")
        for item in pin["rects"]:
            rect = item.local
            lines.append("  + PORT")
            lines.append(f"    + LAYER {rect.layer} ( {rect.x1} {rect.y1} ) ( {rect.x2} {rect.y2} )")
            lines.append("    + FIXED ( 0 0 ) N")
        lines.append("  ;")
    lines.append("END PINS")

    blockage_rects = [
        tuple(micron_to_dbu(value, design.units, f"{variant.code} blockage") for value in rect)
        for rect in variant.blockages
    ]
    metal2_blockage_rects = [
        tuple(micron_to_dbu(value, design.units, f"{variant.code} Metal2 blockage") for value in rect)
        for rect in variant.metal2_blockages
    ]
    blockage_count = len(blockage_rects) * (1 + len(routing_layers)) + len(metal2_blockage_rects)
    if blockage_count:
        lines.append(f"BLOCKAGES {blockage_count} ;")
        for x1, y1, x2, y2 in blockage_rects:
            lines.append(f"- PLACEMENT RECT ( {x1} {y1} ) ( {x2} {y2} ) ;")
            for layer in routing_layers:
                lines.append(f"- LAYER {layer} RECT ( {x1} {y1} ) ( {x2} {y2} ) ;")
        for x1, y1, x2, y2 in metal2_blockage_rects:
            lines.append(f"- LAYER Metal2 RECT ( {x1} {y1} ) ( {x2} {y2} ) ;")
        lines.append("END BLOCKAGES")
    lines.extend(["END DESIGN", ""])

    metadata = {
        "spec_blob_sha": SPEC_BLOB_SHA, "source_mapping": str(mapping_path),
        "source_padring_def": str(padring_def), "variant": variant.code,
        "origin_microns": [str(v) for v in variant.origin], "origin_dbu": list(origin),
        "size_microns": [str(variant.width), str(variant.height)], "diearea_dbu": [0, 0, *size],
        "usable_area": variant.area,
        "blockages": [list(rect) for rect in blockage_rects],
        "metal2_blockages": [list(rect) for rect in metal2_blockage_rects],
        "routing_blockage_layers": list(routing_layers),
        "pins": [
            {
                "user_pin_name": pin["user_pin_name"],
                "default_project_pin": pin["default_name"],
                "project_pin": pin["name"],
                "cell_terminal": pin["terminal"], "padring_instance": pin["instance"],
                "physical_pad_slot": pin["slot"], "cell": pin["cell"],
                "direction": pin["direction"], "use": pin["use"],
                "rectangles": [
                    {"routing_layer": item.layer, "top_level": _rect_list(item.top),
                     "extended_top_level": _rect_list(item.extended), "translated_user": _rect_list(item.local)}
                    for item in pin["rects"]
                ],
            }
            for pin in pin_defs
        ],
    }
    return "\n".join(lines), metadata
