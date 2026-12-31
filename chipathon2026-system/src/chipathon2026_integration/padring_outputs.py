from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from .constants import (
    ALL_PHYSICAL_SLOTS,
    CELL_PORTS,
    CELL_PROJECT_TERMINALS,
    GROUND_CELL,
    POWER_CELL,
)
from .defparse import load_def
from .errors import ConfigError
from .lef import parse_lef_files, validate_project_terminals
from .padring_cfg import safe_identifier
from .virtual_def import _absolute_rect, load_mapping


def _supply_topology(cfg_path: Path) -> tuple[dict[str, set[str]], list[set[str]]]:
    break_edges: set[frozenset[str]] = set()
    side_slots: dict[str, list[str]] = {side: [] for side in "NESW"}
    previous: str | None = None
    pending_break = False
    for raw in cfg_path.read_text(encoding="utf-8").splitlines():
        words = raw.split("#", 1)[0].split()
        if words[:1] == ["PAD"] and len(words) >= 4 and re.fullmatch(r"[NESW]\d{2}", words[1]):
            slot, side = words[1], words[2]
            side_slots[side].append(slot)
            if pending_break and previous is not None:
                break_edges.add(frozenset((previous, slot)))
            previous, pending_break = slot, False
        elif words[:1] == ["BREAK"]:
            pending_break = True

    graph: dict[str, set[str]] = {slot: set() for slot in ALL_PHYSICAL_SLOTS}
    physical_edges = []
    for slots in side_slots.values():
        physical_edges.extend(zip(slots, slots[1:]))
    physical_edges.extend((("N01", "W22"), ("N22", "E22"), ("E01", "S22"), ("S01", "W01")))
    for left, right in physical_edges:
        if frozenset((left, right)) not in break_edges:
            graph[left].add(right)
            graph[right].add(left)

    components: list[set[str]] = []
    remaining = set(graph)
    while remaining:
        seed = min(remaining)
        component: set[str] = set()
        stack = [seed]
        while stack:
            slot = stack.pop()
            if slot in component:
                continue
            component.add(slot)
            stack.extend(graph[slot] - component)
        remaining -= component
        components.append(component)
    return graph, components


def _floating_dvss_regions(design: Any, components: list[set[str]]) -> list[tuple[str, str]]:
    regions: list[tuple[str, str]] = []
    for component in components:
        if any(
            slot in design.components and design.components[slot].macro == GROUND_CELL
            for slot in component
        ):
            continue
        regions.append((f"FLOAT_DVSS_{len(regions) + 1}", min(component)))
    return regions


def _canonical_pins(mapping: dict[str, Any], def_path: Path, lef_paths: list[Path]):
    design = load_def(def_path)
    macros = parse_lef_files(lef_paths)
    cells = [p.get("cell") for p in mapping["pads"] if isinstance(p, dict) and not p.get("generated")]
    missing = validate_project_terminals(macros, [c for c in cells if isinstance(c, str)])
    if missing:
        raise ConfigError(f"LEF inputs do not contain required project-facing terminals: {missing}")

    pins = []
    for pad in mapping["pads"]:
        if not isinstance(pad, dict) or pad.get("generated"):
            continue
        slot, cell = pad.get("slot"), pad.get("cell")
        if not isinstance(slot, str) or not isinstance(cell, str):
            raise ConfigError(f"invalid mapping entry: {pad!r}")
        terminals = CELL_PROJECT_TERMINALS.get(cell)
        if terminals is None:
            continue
        comp = design.components.get(slot)
        if comp is None or comp.macro != cell:
            raise ConfigError(f"padring DEF does not contain canonical component {slot!r} using {cell!r}")
        macro = macros[cell]
        for terminal in terminals:
            lef_pin = macro.pins[terminal]
            if not lef_pin.rects:
                raise ConfigError(f"LEF macro {cell} pin {terminal} has no RECT geometry")
            pins.append({
                "name": safe_identifier(f"{slot}_{terminal}"),
                "slot": slot,
                "cell": cell,
                "terminal": terminal,
                "direction": lef_pin.direction or "INOUT",
                "use": lef_pin.use or "SIGNAL",
                "rects": [_absolute_rect(r, macro, comp, design.units) for r in lef_pin.rects],
            })
    return design, pins


def add_canonical_pins_to_def(
    def_path: Path, mapping_path: Path, lef_paths: list[Path], cfg_path: Path,
) -> None:
    mapping = load_mapping(mapping_path)
    design, pins = _canonical_pins(mapping, def_path, lef_paths)
    macros = parse_lef_files(lef_paths)
    pad_rects = None
    for macro in macros.values():
        if "PAD" in macro.pins:
            candidate = [rect for rect in macro.pins["PAD"].rects if rect.layer == "Metal5"]
            if candidate:
                pad_rects = candidate
                break
    if not pad_rects:
        raise ConfigError("LEF inputs contain no Metal5 PAD geometry for canonical physical pins")

    physical_pins = []
    for slot in ALL_PHYSICAL_SLOTS:
        comp = design.components.get(slot)
        if comp is None:
            raise ConfigError(f"padring DEF is missing canonical component {slot!r}")
        macro = macros.get(comp.macro)
        if macro is None:
            raise ConfigError(f"LEF macro {comp.macro!r} not found")
        rects = [_absolute_rect(rect, macro, comp, design.units) for rect in pad_rects]
        use = "SIGNAL"
        if comp.macro == POWER_CELL:
            terminal, use = "DVDD", "POWER"
        elif comp.macro == GROUND_CELL:
            terminal, use = "DVSS", "GROUND"
        else:
            terminal = None
        if terminal is not None:
            metal2 = [rect for rect in macro.pins[terminal].rects if rect.layer == "Metal2"]
            if not metal2:
                raise ConfigError(f"LEF macro {comp.macro} pin {terminal} has no Metal2 geometry")
            rects.extend(_absolute_rect(rect, macro, comp, design.units) for rect in metal2)
        physical_pins.append({
            "name": slot,
            "direction": "INOUT",
            "use": use,
            "rects": rects,
        })
    _graph, components = _supply_topology(cfg_path)
    floating_dvss_pins = []
    for name, slot in _floating_dvss_regions(design, components):
        comp = design.components[slot]
        macro = macros.get(comp.macro)
        if macro is None or "DVSS" not in macro.pins:
            raise ConfigError(f"cannot locate DVSS geometry for floating region at {slot}")
        dvss_rects = macro.pins["DVSS"].rects
        terminal_rects = [rect for rect in dvss_rects if rect.layer == "Metal2"]
        if not terminal_rects:
            # Analog and some other I/O variants expose the substrate-connected
            # DVSS terminal only on Metal5. One rectangle is sufficient for
            # the extraction label and avoids merging unrelated access shapes.
            terminal_rects = [rect for rect in dvss_rects if rect.layer == "Metal5"][:1]
        if not terminal_rects:
            raise ConfigError(
                f"LEF macro {comp.macro} pin DVSS has no Metal2 or Metal5 geometry"
            )
        floating_dvss_pins.append({
            "name": name,
            "direction": "INOUT",
            "use": "GROUND",
            "rects": [
                _absolute_rect(rect, macro, comp, design.units)
                for rect in terminal_rects
            ],
        })
    pins = physical_pins + floating_dvss_pins + pins
    text = def_path.read_text(encoding="utf-8")
    if "END PINS" in text:
        raise ConfigError(f"padring DEF already contains a PINS section: {def_path}")
    lines = [f"PINS {len(pins)} ;"]
    for pin in pins:
        name = pin["name"]
        lines.append(
            f"- {name} + NET {name} + DIRECTION {pin['direction']} + USE {pin['use']}"
        )
        for rect in pin["rects"]:
            lines.append(f"  + LAYER {rect.layer} ( {rect.x1} {rect.y1} ) ( {rect.x2} {rect.y2} )")
        lines.append("  + FIXED ( 0 0 ) N ;")
    lines.append("END PINS")
    marker = "END DESIGN"
    if marker not in text:
        raise ConfigError(f"padring DEF has no END DESIGN statement: {def_path}")
    def_path.write_text(text.replace(marker, "\n".join(lines) + "\n" + marker, 1), encoding="utf-8")


def write_canonical_verilog(
    output_path: Path,
    def_path: Path,
    mapping_path: Path,
    cfg_path: Path,
    lef_paths: list[Path],
    *, add_dummy_nmos: bool = False,
) -> None:
    mapping = load_mapping(mapping_path)
    design, pins = _canonical_pins(mapping, def_path, lef_paths)
    by_slot: dict[str, list[dict[str, Any]]] = {}
    for pin in pins:
        by_slot.setdefault(pin["slot"], []).append(pin)
    graph, components = _supply_topology(cfg_path)

    vdd_net: dict[str, str] = {}
    dvdd_net: dict[str, str] = {}
    vss_net: dict[str, str] = {}
    dvss_net: dict[str, str] = {}
    floating_supply_nets: list[str] = []
    floating_power_index = 0
    floating_ground_index = 0
    for component in components:
        power_slots = sorted(
            slot for slot in component
            if slot in design.components and design.components[slot].macro == POWER_CELL
        )
        if power_slots:
            distances: dict[str, dict[str, int]] = {}
            for power_slot in power_slots:
                distance = {power_slot: 0}
                queue = [power_slot]
                while queue:
                    current = queue.pop(0)
                    for neighbor in graph[current]:
                        if neighbor in component and neighbor not in distance:
                            distance[neighbor] = distance[current] + 1
                            queue.append(neighbor)
                distances[power_slot] = distance
            for slot in component:
                vdd_net[slot] = min(
                    power_slots,
                    key=lambda power_slot: (distances[power_slot][slot], power_slot),
                )
                dvdd_net[slot] = vdd_net[slot]
        else:
            floating_power_index += 1
            vdd = f"FLOAT_VDD_{floating_power_index}"
            dvdd = f"FLOAT_DVDD_{floating_power_index}"
            floating_supply_nets.extend((vdd, dvdd))
            vdd_net.update({slot: vdd for slot in component})
            dvdd_net.update({slot: dvdd for slot in component})

        ground_slots = sorted(
            slot for slot in component
            if slot in design.components and design.components[slot].macro == GROUND_CELL
        )
        if ground_slots:
            ground_distances: dict[str, dict[str, int]] = {}
            for ground_slot in ground_slots:
                distance = {ground_slot: 0}
                queue = [ground_slot]
                while queue:
                    current = queue.pop(0)
                    for neighbor in graph[current]:
                        if neighbor in component and neighbor not in distance:
                            distance[neighbor] = distance[current] + 1
                            queue.append(neighbor)
                ground_distances[ground_slot] = distance
            for slot in component:
                vss_net[slot] = min(
                    ground_slots,
                    key=lambda ground_slot: (
                        ground_distances[ground_slot][slot], ground_slot
                    ),
                )
                dvss_net[slot] = vss_net[slot]
        else:
            floating_ground_index += 1
            vss = f"FLOAT_VSS_{floating_ground_index}"
            dvss = f"FLOAT_DVSS_{floating_ground_index}"
            floating_supply_nets.extend((vss, dvss))
            vss_net.update({slot: vss for slot in component})
            dvss_net.update({slot: dvss for slot in component})

    floating_dvss_ports = [name for name, _slot in _floating_dvss_regions(design, components)]
    physical_ports = list(ALL_PHYSICAL_SLOTS) + floating_dvss_ports
    port_names = physical_ports + [pin["name"] for pin in pins]
    lines = [f"module {safe_identifier(design.name)} ("]
    lines.extend(f"    {name}{',' if i + 1 < len(port_names) else ''}" for i, name in enumerate(port_names))
    lines.append(");")
    for name in physical_ports:
        lines.append(f"  inout {name};")
    for pin in pins:
        direction = str(pin["direction"]).lower()
        lines.append(f"  {direction} {pin['name']};")
    if add_dummy_nmos:
        lines.append("  wire VSS;")
    for net in floating_supply_nets:
        lines.append(f"  wire {net};")
    lines.append("")
    mapped_ground_slots = [
        pad.get("slot")
        for pad in mapping.get("pads", [])
        if isinstance(pad, dict)
        and not pad.get("generated")
        and pad.get("cell") == GROUND_CELL
        and isinstance(pad.get("slot"), str)
    ]
    fallback_ground_slots = [
        slot for slot in ALL_PHYSICAL_SLOTS
        if slot in design.components and design.components[slot].macro == GROUND_CELL
    ]
    ordered_ground_slots = list(dict.fromkeys(mapped_ground_slots + fallback_ground_slots))
    if not ordered_ground_slots:
        raise ConfigError("padring contains no canonical DVSS pad")
    primary_vss = vss_net[ordered_ground_slots[0]]
    vss_islands = list(dict.fromkeys(
        [vss_net[slot] for slot in ordered_ground_slots]
        + [vss_net[slot] for slot in ALL_PHYSICAL_SLOTS]
    ))
    if add_dummy_nmos:
        lines.append(f"  assign VSS = {primary_vss};")
        lines.append("  CHIPATHON_EXTRA dummy_1 (.VSS(VSS));")
    for island in vss_islands:
        if island != primary_vss:
            lines.append(f"  assign {island} = {primary_vss};")
    lines.append("")
    macros = parse_lef_files(lef_paths)
    for slot, comp in design.components.items():
        if re.fullmatch(r"[NESW]\d{2}", slot) is None:
            continue
        slot_pins = by_slot.get(slot, [])
        connection_map = {p["terminal"]: p["name"] for p in slot_pins}
        ports = CELL_PORTS.get(comp.macro, ())
        if "PAD" in ports:
            connection_map["PAD"] = slot
        elif "ASIG5V" in ports:
            if "ASIG5V" in connection_map:
                lines.append(f"  assign {connection_map['ASIG5V']} = {slot};")
            connection_map["ASIG5V"] = slot
        if comp.macro == POWER_CELL:
            connection_map["DVDD"] = slot
        if comp.macro == GROUND_CELL:
            connection_map["DVSS"] = slot
        for terminal in ("VSS", "DVSS"):
            if terminal in ports and terminal not in connection_map:
                connection_map[terminal] = vss_net[slot] if terminal == "VSS" else dvss_net[slot]
        if "VDD" in ports and "VDD" not in connection_map:
            connection_map["VDD"] = vdd_net[slot]
        if "DVDD" in ports and "DVDD" not in connection_map:
            connection_map["DVDD"] = dvdd_net[slot]
        connections = ",\n    ".join(f".{terminal}({net})" for terminal, net in connection_map.items())
        lines.append(f"  {comp.macro} {slot} (\n    {connections}\n  );")

    pad_components = {
        slot: design.components[slot]
        for slot in ALL_PHYSICAL_SLOTS
        if slot in design.components
    }
    for instance, comp in design.components.items():
        if instance in pad_components:
            continue
        macro = macros.get(comp.macro)
        if macro is None:
            raise ConfigError(f"LEF macro {comp.macro!r} not found for component {instance!r}")
        nearest_slot = min(
            pad_components,
            key=lambda slot: (
                (pad_components[slot].x - comp.x) ** 2
                + (pad_components[slot].y - comp.y) ** 2
            ),
        )
        connection_map = {}
        if "VSS" in macro.pins:
            connection_map["VSS"] = vss_net[nearest_slot]
        if "DVSS" in macro.pins:
            connection_map["DVSS"] = dvss_net[nearest_slot]
        if "VDD" in macro.pins:
            connection_map["VDD"] = vdd_net[nearest_slot]
        if "DVDD" in macro.pins:
            connection_map["DVDD"] = dvdd_net[nearest_slot]
        connections = ",\n    ".join(f".{terminal}({net})" for terminal, net in connection_map.items())
        lines.append(f"  {comp.macro} {instance} (\n    {connections}\n  );")
    lines.extend(["endmodule", ""])
    output_path.write_text("\n".join(lines), encoding="utf-8")
