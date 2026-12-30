#!/usr/bin/env python3
"""Find zero-area non-text shapes (polygons, boxes, paths) in a GDS/OAS file."""

import argparse
import sys
try:
    import klayout.db as db
except ImportError:
    import pya as db  # KLayout batch interpreter


def format_coords(shape: db.Shape, dbu: float) -> str:
    """Return human-readable coordinates in microns for a polygon, box, or path."""
    if shape.is_box():
        b = shape.box
        return (
            f"({b.left * dbu:.4f}, {b.bottom * dbu:.4f}) - "
            f"({b.right * dbu:.4f}, {b.top * dbu:.4f})"
        )
    if shape.is_path():
        pts = [f"({p.x * dbu:.4f}, {p.y * dbu:.4f})" for p in shape.path.each_point()]
        return f"width={shape.path.width * dbu:.4f} pts=[{', '.join(pts)}]"
    if shape.is_polygon():
        poly = shape.polygon
        pts = [f"({p.x * dbu:.4f}, {p.y * dbu:.4f})" for p in poly.each_point_hull()]
        return f"pts=[{', '.join(pts)}]"
    return str(shape.bbox())


def zero_area_diagnostics(layout):
    """Yield one diagnostic per zero-area shape in its owning cell's coordinates."""
    dbu = layout.dbu
    for layer_idx in layout.layer_indexes():
        info = layout.get_info(layer_idx)
        for cell in layout.each_cell():
            for shape in cell.shapes(layer_idx).each():
                if shape.is_text():
                    continue
                if not (shape.is_polygon() or shape.is_box() or shape.is_path()):
                    continue
                if shape.area() == 0:
                    stype = ("BOX" if shape.is_box() else "PATH" if shape.is_path() else "POLYGON")
                    yield (f"Layer {info.layer}/{info.datatype} | Cell: {cell.name} | "
                           f"Type: {stype} | {format_coords(shape, dbu)}")


def find_zero_area_shapes(layout_path: str) -> int:
    layout = db.Layout()
    layout.read(layout_path)
    found = 0
    for diagnostic in zero_area_diagnostics(layout):
        print(diagnostic)
        found += 1
    print(f"\nTotal zero-area non-text shapes found: {found}")
    return found


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Detect zero-area non-text shapes in a layout using KLayout."
    )
    parser.add_argument("layout", help="Input GDS/OAS file path")
    args = parser.parse_args()

    count = find_zero_area_shapes(args.layout)
    sys.exit(1 if count > 0 else 0)


if __name__ == "__main__":
    main()
