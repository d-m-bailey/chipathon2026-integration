"""KLayout batch helper for full-chip project inspection and GDS assembly."""

import csv
import hashlib
import json
import os
import re

import pya


def required(name):
    value = globals().get(name)
    if value is None or str(value).strip() == "":
        raise RuntimeError("missing required -rd %s=... value" % name)
    return str(value)


def read_json(path):
    with open(path, "r", encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path, value):
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def single_top(layout, source):
    tops = list(layout.top_cells())
    if len(tops) != 1:
        raise RuntimeError("%s must contain exactly one top cell; found %s" % (source, [c.name for c in tops]))
    return tops[0]


def inspect_projects(manifest, output):
    layer_number = int(globals().get("outline_layer", 0))
    datatype_number = int(globals().get("outline_datatype", 0))
    result = {}
    for project in manifest["projects"]:
        layout = pya.Layout()
        layout.read(project["gds_path"])
        top = single_top(layout, project["gds_path"])
        layer_index = layout.find_layer(layer_number, datatype_number)
        if layer_index is None:
            raise RuntimeError("%s has no PR-boundary layer %d/%d" % (project["team"], layer_number, datatype_number))
        rectangles = []
        other = 0
        for shape in top.shapes(layer_index).each():
            if shape.is_box():
                rectangles.append(shape.box)
            elif shape.is_polygon() and shape.polygon.is_box():
                rectangles.append(shape.polygon.bbox())
            else:
                other += 1
        if len(rectangles) != 1 or other:
            raise RuntimeError(
                "%s top cell must contain exactly one PR-boundary rectangle and no other %d/%d shapes"
                % (project["team"], layer_number, datatype_number)
            )
        box = rectangles[0]
        dbu = layout.dbu
        result[project["team"]] = {
            "source_gds": project["gds_path"],
            "top_cell": top.name,
            "layout_dbu_microns": dbu,
            "prboundary_dbu": [box.left, box.bottom, box.right, box.top],
            "prboundary_microns": [
                format(box.left * dbu, ".12g"), format(box.bottom * dbu, ".12g"),
                format(box.right * dbu, ".12g"), format(box.top * dbu, ".12g"),
            ],
        }
    write_json(output, result)


def box_microns(box):
    return [box.left, box.bottom, box.right, box.top]


def boxes_match(left, right, tolerance=1e-9):
    return all(abs(a - b) <= tolerance for a, b in zip(left, right))


def direct_instance_count(parent, child_index):
    return sum(1 for instance in parent.each_inst() if instance.cell_index == child_index)


def read_def_units(path):
    pattern = re.compile(r"^\s*UNITS\s+DISTANCE\s+MICRONS\s+(\d+)\s*;")
    with open(path, "r", encoding="utf-8") as stream:
        matches = [int(match.group(1)) for line in stream for match in [pattern.match(line)] if match]
    if matches != [200]:
        raise RuntimeError("integrated DEF must contain exactly one UNITS DISTANCE MICRONS 200")


def require_unique_cell_names(layout, context):
    names = [cell.name for cell in layout.each_cell()]
    if len(names) != len(set(names)):
        raise RuntimeError("%s introduced a destination cell-name collision" % context)


SAFE_CELL_NAME = re.compile(r'^[A-Za-z_$][A-Za-z0-9_$=]*$')


def sanitize_cell_names(layout, requested=None, protected=()):
    """Rename by cell index so all references follow; reserve already-safe names."""
    cells = list(layout.each_cell())
    originals = {cell.cell_index(): cell.name for cell in cells}
    desired = {index: (requested or {}).get(index, name) for index, name in originals.items()}
    bases = {}
    for index, name in desired.items():
        base = re.sub(r'[^A-Za-z0-9_$=]', '_', name)
        if not base or not re.match(r'[A-Za-z_$]', base[0]):
            base = '_' + base
        bases[index] = originals[index] if originals[index] in protected else base
    fixed = {index for index in originals if originals[index] == bases[index]}
    assigned = {index: bases[index] for index in fixed}
    used = set(assigned.values())
    for index in sorted(set(originals) - fixed, key=lambda item: originals[item]):
        base = bases[index]
        target = base
        counter = 0
        while target in used:
            digest = hashlib.sha256((originals[index] + ':' + str(counter)).encode()).hexdigest()[:12]
            target = base + '__' + digest
            counter += 1
        assigned[index] = target
        used.add(target)
    changed = [index for index in originals if originals[index] != assigned[index]]
    # Avoid KLayout silently inventing names while swapping occupied cell names.
    for index in changed:
        temporary = '__chipathon_rename_%d' % index
        while layout.cell(temporary) is not None:
            temporary += '_'
        layout.cell(index).name = temporary
    for index in changed:
        layout.cell(index).name = assigned[index]
    return [{'source_name': originals[index], 'destination_name': assigned[index]}
            for index in sorted(changed, key=lambda item: originals[item])]


def require_safe_cell_names(layout):
    invalid = sorted(cell.name for cell in layout.each_cell() if not SAFE_CELL_NAME.fullmatch(cell.name))
    if invalid:
        raise RuntimeError('Invalid exported layout cell names: ' + ', '.join(invalid))


def namespace_source_cells(layout, top, prefix):
    originals = {cell.cell_index(): cell.name for cell in layout.each_cell()}
    prefix_text = prefix + '__'
    requested = {index: name if name.casefold().startswith(prefix_text.casefold()) else prefix_text + name
                 for index, name in originals.items() if index != top.cell_index()}
    sanitize_cell_names(layout, requested=requested, protected=(top.name,))
    return [{'source_name': name, 'destination_name': layout.cell(index).name}
            for index, name in originals.items() if index != top.cell_index()]


def resolve_project_cell_arrays(layout, top, context):
    """Expand cell-instance arrays reachable below one isolated project top."""
    before_bbox = box_microns(top.dbbox())
    pending = [top.cell_index()]
    visited = set()
    resolved = []
    while pending:
        cell_index = pending.pop()
        if cell_index in visited:
            continue
        visited.add(cell_index)
        cell = layout.cell(cell_index)
        for instance in list(cell.each_inst()):
            child_index = instance.cell_index
            pending.append(child_index)
            na, nb = int(instance.na), int(instance.nb)
            if na <= 1 and nb <= 1:
                continue
            transforms = list(instance.cell_inst.each_cplx_trans())
            expected = na * nb
            if len(transforms) != expected:
                raise RuntimeError(
                    "%s cell array %s -> %s yielded %d transforms, expected %d"
                    % (
                        context, cell.name, layout.cell(child_index).name,
                        len(transforms), expected,
                    )
                )
            properties = instance.properties()
            child_name = layout.cell(child_index).name
            instance.delete()
            for transform in transforms:
                replacement = cell.insert(
                    pya.CellInstArray(child_index, transform)
                )
                if properties:
                    replacement.set_properties(properties)
            resolved.append({
                "parent_cell": cell.name,
                "child_cell": child_name,
                "columns": na,
                "rows": nb,
                "instances_created": expected,
            })
    after_bbox = box_microns(top.dbbox())
    if not boxes_match(before_bbox, after_bbox):
        raise RuntimeError(
            "%s physical bounding box changed while resolving cell arrays: %s -> %s"
            % (context, before_bbox, after_bbox)
        )
    return {
        "hierarchy_cells_examined": len(visited),
        "arrays_resolved": len(resolved),
        "instances_created": sum(item["instances_created"] for item in resolved),
        "details": resolved,
        "bbox_before_microns": before_bbox,
        "bbox_after_microns": after_bbox,
    }


def add_logos(layout, lvs_top, specification):
    source = pya.Layout()
    source.read(specification['gds_path'])
    placements = specification['placements']
    selected = {item['cell'] for item in placements}
    for name in selected:
        if source.cell(name) is None:
            raise RuntimeError('Logo library is missing required cell %s' % name)
        if layout.cell(name) is not None:
            raise RuntimeError('Logo cell name conflicts with assembled layout: %s' % name)
    # Keep the selected logo names, but namespace their supporting hierarchy.
    for cell in source.each_cell():
        if cell.name not in selected:
            cell.name = '__chipathon_logo__' + cell.name
    sanitize_cell_names(source)
    for item in placements:
        cell = layout.create_cell(item['cell'])
        cell.copy_tree(source.cell(item['cell']))
        lvs_top.insert(pya.CellInstArray(cell.cell_index(), pya.Trans(
            int(round(item['x_um'] / layout.dbu)), int(round(item['y_um'] / layout.dbu)))))


def validate_lvs_logos(layout, chip_name):
    top = layout.cell(chip_name)
    lvs = layout.cell(chip_name + '_lvs')
    children = list(lvs.each_inst())
    ids = [layout.cell(item.cell_index).name for item in children
           if re.fullmatch(r'ID_26\d{2}', layout.cell(item.cell_index).name)]
    if len(ids) != 1:
        raise RuntimeError('LVS cell must contain exactly one chip ID logo')
    for name, x, y in [('IEEE_LOGO', 25, 25), ('ORI_LOGO', 25, 2810),
                       ('SSCS_LOGO', 2810, 25), (ids[0], 2810, 2810),
                       ('CHIPATHON_EXTRA', 30, 250)]:
        matches = [item for item in children if layout.cell(item.cell_index).name == name]
        if len(matches) != 1 or matches[0].trans != pya.Trans(
                int(round(x / layout.dbu)), int(round(y / layout.dbu))):
            raise RuntimeError('Missing or misplaced LVS-cell logo: %s' % name)
        if any(item.cell_index == layout.cell(name).cell_index() for item in top.each_inst()):
            raise RuntimeError('Duplicate logo occurs directly beneath public top: %s' % name)


def read_source_tree(filename, expected_top=None, namespace=None):
    source_layout = pya.Layout()
    source_layout.read(filename)
    source_top = single_top(source_layout, filename)
    if expected_top is not None and source_top.name != expected_top:
        raise RuntimeError(
            "%s top cell is %s, expected %s" % (filename, source_top.name, expected_top)
        )
    source_bbox = box_microns(source_top.dbbox())
    renamed = [] if namespace is None else namespace_source_cells(source_layout, source_top, namespace)
    return source_layout, source_top, source_bbox, renamed


def copy_source_tree(destination, source_top, source_bbox, context):
    if not destination.is_empty():
        raise RuntimeError("DEF-created destination cell %s is not empty" % destination.name)
    destination.copy_tree(source_top)
    copied_bbox = box_microns(destination.dbbox())
    if not boxes_match(source_bbox, copied_bbox):
        raise RuntimeError(
            "%s physical bounding box changed during DBU conversion: %s -> %s"
            % (context, source_bbox, copied_bbox)
        )
    return copied_bbox


def build_gds(manifest, output):
    def_dbu = 0.005
    output_dbu = 0.001
    if abs(float(manifest["dbu_microns"]) - def_dbu) > 1e-12:
        raise RuntimeError("integrated DEF DBU must be 0.005 microns")
    read_def_units(manifest["integrated_def"])

    technology = pya.Technology()
    technology.load(manifest["tech_file"])
    load_options = technology.load_layout_options
    load_options.lefdef_config.dbu = def_dbu
    load_options.lefdef_config.read_lef_with_def = False
    load_options.lefdef_config.lef_files = manifest["lef_files"]
    # This read establishes only the DEF hierarchy, placements and
    # orientations.  All mask geometry comes from the separately imported GDS
    # trees, so do not ask the DEF reader to manufacture GDS layers for
    # implementation constraints, pins, routing or labels.
    if manifest.get("layer_map"):
        load_options.lefdef_config.map_file = manifest["layer_map"]
    load_options.lefdef_config.produce_cell_outlines = False
    load_options.lefdef_config.produce_blockages = False
    load_options.lefdef_config.produce_placement_blockages = False
    load_options.lefdef_config.produce_pins = False
    load_options.lefdef_config.produce_labels = False
    load_options.lefdef_config.produce_routing = False
    load_options.lefdef_config.produce_special_routing = False
    load_options.lefdef_config.produce_fills = False
    load_options.lefdef_config.produce_regions = False
    load_options.lefdef_config.produce_via_geometry = False

    target = pya.Layout()
    target.dbu = def_dbu
    target.read(manifest["integrated_def"], load_options)
    if abs(target.dbu - def_dbu) > 1e-12:
        raise RuntimeError(
            "integrated DEF created destination DBU %.12g, expected 0.005" % target.dbu
        )
    top = target.cell(manifest["chip_name"])
    if top is None or list(target.top_cells()) != [top]:
        raise RuntimeError("integrated DEF must create the sole top cell %s" % manifest["chip_name"])

    ring_destination = target.cell(manifest["padring_top"])
    if ring_destination is None:
        raise RuntimeError("integrated DEF is missing padring component cell %s" % manifest["padring_top"])
    ring_instances = [
        instance for instance in top.each_inst()
        if instance.cell_index == ring_destination.cell_index()
    ]
    if len(ring_instances) != 1:
        raise RuntimeError("integrated DEF must contain exactly one padring instance")
    ring_instance = ring_instances[0]
    ring_layout, ring_source, ring_bbox, ring_renames = read_source_tree(
        manifest["padring_gds"], expected_top=manifest["padring_top"]
    )
    ring_copied_bbox = copy_source_tree(
        ring_destination, ring_source, ring_bbox, "padring"
    )
    require_unique_cell_names(target, "padring import")

    # Magic must see the padring conductors in the LVS top cell. Hierarchical
    # extraction of the shorted DVSS labels otherwise keeps an arbitrary port
    # and creates Netgen proxy ports. Drop only text directly owned by the
    # padring top, then replace its sole top-level instance by its contents.
    removed_padring_text = 0
    for layer_index in target.layer_indices():
        for shape in list(ring_destination.shapes(layer_index).each()):
            if shape.is_text():
                shape.delete()
                removed_padring_text += 1
    ring_instance.flatten(1)
    if direct_instance_count(top, ring_destination.cell_index()) != 0:
        raise RuntimeError("padring instance remains after flattening into integrated top")
    ring_destination_index = ring_destination.cell_index()
    target.delete_cell(ring_destination_index)
    if target.cell(manifest["padring_top"]) is not None:
        raise RuntimeError("orphaned padring cell remains after deletion")

    name_map = []
    dbu_report = {
        "def_assembly_dbu_microns": target.dbu,
        "destination_dbu_microns": output_dbu,
        "padring": {
            "source_dbu_microns": ring_layout.dbu,
            "source_bbox_microns": ring_bbox,
            "copied_bbox_microns": ring_copied_bbox,
            "renamed_cells": ring_renames,
            "removed_top_level_text_count": removed_padring_text,
            "flattened_into_lvs_top": True,
            "orphaned_padring_cell_deleted": True,
        },
        "projects": [],
    }
    for project in manifest["projects"]:
        source_layout, source_top, source_bbox, renamed = read_source_tree(
            project["gds_path"], expected_top=project["source_top"], namespace=project["team"]
        )
        array_resolution = resolve_project_cell_arrays(
            source_layout, source_top, project["team"]
        )
        destination = target.cell(project["integrated_top"])
        if destination is None:
            raise RuntimeError(
                "integrated DEF is missing project component cell %s" % project["integrated_top"]
            )
        if direct_instance_count(top, destination.cell_index()) != 1:
            raise RuntimeError(
                "integrated DEF must contain exactly one instance of %s" % project["integrated_top"]
            )
        copied_bbox = copy_source_tree(
            destination, source_top, source_bbox, project["team"]
        )
        require_unique_cell_names(target, "%s import" % project["team"])
        name_map.append({
            "team": project["team"], "source_top": source_top.name,
            "integrated_top": destination.name, "renamed_cells": renamed,
        })
        dbu_report["projects"].append({
            "team": project["team"], "source_dbu_microns": source_layout.dbu,
            "source_bbox_microns": source_bbox,
            "copied_bbox_microns": copied_bbox,
            "cell_array_resolution": array_resolution,
        })

    label_layer = target.layer(
        pya.LayerInfo(int(manifest["pin_text_layer"]), int(manifest["pin_text_datatype"]))
    )
    # Some KLayout versions still materialize DEF PIN labels despite the
    # reader option. Replace all top-level shapes on the selected text layer;
    # terminal geometry belongs on the corresponding routing-metal layer, not
    # as marker polygons on the text-purpose layer.
    for shape in list(top.shapes(label_layer).each()):
        shape.delete()
    with open(manifest["pin_csv"], newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            top.shapes(label_layer).insert(
                pya.DText(row["project_pin_name"], float(row["x"]), float(row["y"]))
            )

    # Text-purpose layers must contain text only. Remove DEF/import-generated
    # boxes or polygons while retaining labels and all routing-metal shapes.
    for layer_index in target.layer_indices():
        info = target.get_info(layer_index)
        if info.datatype != 10:
            continue
        for cell in target.each_cell():
            for shape in list(cell.shapes(layer_index).each()):
                if not shape.is_text():
                    shape.delete()

    # Assemble at the DEF grid, then copy the complete hierarchy into a fresh
    # tapeout layout. copy_tree performs the 0.005 -> 0.001 micron conversion
    # without changing physical coordinates or dimensions.
    final_layout = pya.Layout()
    final_layout.dbu = output_dbu
    lvs_cell_name = manifest["chip_name"] + "_lvs"
    final_top = final_layout.create_cell(lvs_cell_name)
    assembled_bbox = box_microns(top.dbbox())
    final_top.copy_tree(top)
    final_bbox = box_microns(final_top.dbbox())
    if not boxes_match(assembled_bbox, final_bbox):
        raise RuntimeError(
            "final GDS bounding box changed during DBU conversion: %s -> %s"
            % (assembled_bbox, final_bbox)
        )
    public_top = final_layout.create_cell(manifest["chip_name"])
    public_top.insert(
        pya.CellInstArray(final_top.cell_index(), pya.Trans(0, 0))
    )
    # Populate the hierarchy used by fill calculations before writing unfilled GDS.
    add_logos(final_layout, final_top, manifest["logos"])
    protected = [manifest['chip_name'], lvs_cell_name] + [item['integrated_top'] for item in name_map]
    final_cell_renames = sanitize_cell_names(final_layout, protected=protected)
    require_safe_cell_names(final_layout)
    require_unique_cell_names(final_layout, "final 0.001-micron conversion")

    options = pya.SaveLayoutOptions()
    options.write_context_info = False
    final_layout.write(output, options)

    check = pya.Layout()
    check.read(output)
    if abs(check.dbu - output_dbu) > 1e-12:
        raise RuntimeError("exported GDS DBU %.12g is not 0.001 microns" % check.dbu)
    tops = [cell.name for cell in check.top_cells()]
    if tops != [manifest["chip_name"]]:
        raise RuntimeError("exported GDS top cells are %s, expected only %s" % (tops, manifest["chip_name"]))
    require_safe_cell_names(check)
    names = [cell.name for cell in check.each_cell()]
    if len(names) != len(set(names)):
        raise RuntimeError("exported GDS contains duplicate cell names")
    if any("KLAYOUTCONTEXT" in name for name in names):
        raise RuntimeError("exported GDS contains KLayout context helper cells")
    validate_lvs_logos(check, manifest["chip_name"])
    check_top = check.cell(lvs_cell_name)
    if check.cell(manifest["padring_top"]) is not None:
        raise RuntimeError("exported GDS still contains hierarchical padring cell %s" % manifest["padring_top"])
    check_layer = check.find_layer(int(manifest["pin_text_layer"]), int(manifest["pin_text_datatype"]))
    exported_labels = []
    if check_top is not None and check_layer is not None:
        exported_labels = sorted(
            shape.text.string for shape in check_top.shapes(check_layer).each() if shape.is_text()
        )
    with open(manifest["pin_csv"], newline="", encoding="utf-8") as stream:
        expected_labels = sorted(row["project_pin_name"] for row in csv.DictReader(stream))
    if exported_labels != expected_labels:
        raise RuntimeError("exported GDS project-pin text does not match pin CSV")
    write_json(manifest["cell_name_map"], {
        "destination_dbu_microns": final_layout.dbu,
        "def_assembly_dbu_microns": target.dbu,
        "lvs_layout_cell": lvs_cell_name,
        "dbu_conversion": dbu_report,
        "projects": name_map,
        "exported_cells": names,
        "logos": manifest["logos"],
        "sanitized_cells": final_cell_renames,
    })


def validate_final_gds(filename, chip_name):
    layout = pya.Layout()
    layout.read(filename)
    if abs(layout.dbu - 0.001) > 1e-12:
        raise RuntimeError(
            "filled GDS DBU %.12g is not 0.001 microns" % layout.dbu
        )
    tops = [cell.name for cell in layout.top_cells()]
    if tops != [chip_name]:
        raise RuntimeError(
            "filled GDS top cells are %s, expected only %s" % (tops, chip_name)
        )
    require_safe_cell_names(layout)
    names = [cell.name for cell in layout.each_cell()]
    if len(names) != len(set(names)):
        raise RuntimeError("filled GDS contains duplicate cell names")
    if any("KLAYOUTCONTEXT" in name for name in names):
        raise RuntimeError("filled GDS contains KLayout context helper cells")
    lvs_name = chip_name + "_lvs"
    lvs_cell = layout.cell(lvs_name)
    if lvs_cell is None:
        raise RuntimeError("filled GDS is missing fill-free LVS cell %s" % lvs_name)
    top = layout.cell(chip_name)
    if top is None or direct_instance_count(top, lvs_cell.cell_index()) != 1:
        raise RuntimeError("filled GDS top must contain exactly one %s instance" % lvs_name)
    validate_lvs_logos(layout, chip_name)
    fill_names = {
        "COMP_FILL", "POLY2_FILL", "METAL1_FILL", "METAL2_FILL",
        "METAL3_FILL", "METAL4_FILL", "METAL5_FILL",
    }
    direct_children = {
        layout.cell(instance.cell_index).name for instance in lvs_cell.each_inst()
    }
    unexpected = sorted(fill_names & direct_children)
    if unexpected:
        raise RuntimeError(
            "LVS cell contains dummy-fill hierarchy: %s" % ", ".join(unexpected)
        )


mode_value = required("mode")
if mode_value == "inspect":
    manifest_value = read_json(required("manifest"))
    output_value = required("output")
    inspect_projects(manifest_value, output_value)
elif mode_value == "build":
    manifest_value = read_json(required("manifest"))
    output_value = required("output")
    build_gds(manifest_value, output_value)
elif mode_value == "validate":
    validate_final_gds(required("input"), required("chip_name"))
else:
    raise RuntimeError("mode must be inspect, build, or validate")
