#!/usr/bin/env python3
"""Convert a 2-tone/transparent PNG or TIFF into a smoothed GDSII file auto-scaled and centered at (0, 0),
with a sized Metal5 fill-blocker rectangle clamped within the target envelope."""

import argparse
import math
from pathlib import Path
import gdstk
from PIL import Image, ImageChops, ImageFilter


def snap_um(val: float, grid_um: float) -> float:
    return round(val / grid_um) * grid_um


def _perp_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx == 0.0 and dy == 0.0:
        return math.hypot(pt[0] - a[0], pt[1] - a[1])
    t = ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(pt[0] - (a[0] + t * dx), pt[1] - (a[1] + t * dy))


def _rdp_open(pts: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    if len(pts) < 3:
        return pts
    max_d = -1.0
    idx = 0
    for i in range(1, len(pts) - 1):
        d = _perp_dist(pts[i], pts[0], pts[-1])
        if d > max_d:
            max_d = d
            idx = i
    if max_d > tol:
        left = _rdp_open(pts[: idx + 1], tol)
        right = _rdp_open(pts[idx:], tol)
        return left[:-1] + right
    return [pts[0], pts[-1]]


def simplify_closed_polygon(points: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    pts = [(float(x), float(y)) for x, y in points]
    n = len(pts)
    if n < 6 or tol <= 0:
        return pts
    mid = n // 2
    chain1 = _rdp_open(pts[: mid + 1], tol)
    chain2 = _rdp_open(pts[mid:] + [pts[0]], tol)
    return chain1[:-1] + chain2[:-1]


def simplify_and_snap(
    poly: gdstk.Polygon,
    tol_um: float,
    grid_um: float,
    layer: int,
    datatype: int,
) -> list[gdstk.Polygon]:
    pts = simplify_closed_polygon(poly.points, tol_um)
    snapped_pts: list[tuple[float, float]] = []
    for x, y in pts:
        pt = (snap_um(x, grid_um), snap_um(y, grid_um))
        if not snapped_pts or snapped_pts[-1] != pt:
            snapped_pts.append(pt)
    if len(snapped_pts) > 1 and snapped_pts[0] == snapped_pts[-1]:
        snapped_pts.pop()
    if len(snapped_pts) < 3:
        return []
    return [gdstk.Polygon(snapped_pts, layer=layer, datatype=datatype)]


def load_binary_image(
    img_path: str,
    threshold: int = 64,
    invert: bool = False,
    blur_radius: float = 1.2,
) -> Image.Image:
    raw = Image.open(img_path).convert("RGBA")
    white_bg = Image.new("RGBA", raw.size, (255, 255, 255, 255))
    composited = Image.alpha_composite(white_bg, raw).convert("L")

    if invert:
        mask = composited.point(lambda p: 0 if p >= threshold else 255, mode="L")
    else:
        mask = composited.point(lambda p: 0 if p < threshold else 255, mode="L")

    if blur_radius > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(radius=blur_radius))
        mask = mask.point(lambda p: 0 if p < 128 else 255, mode="L")

    return mask


def png_to_gds(
    img_path: str,
    gds_path: str,
    layer: int = 81,
    datatype: int = 0,
    fill_block_layer: int = 81,
    fill_block_datatype: int = 5,
    fill_block_margin_um: float | None = 5.0,
    max_width_um: float = 100.0,
    max_height_um: float = 100.0,
    spacing_um: float = 0.0,
    grid_um: float = 0.5,
    threshold: int = 64,
    blur_radius: float = 1.2,
    simplify_tol_um: float = 0.25,
    invert: bool = False,
    auto_crop: bool = True,
    cell_name: str | None = None,
) -> None:
    if not cell_name:
        cell_name = Path(gds_path).stem

    bw = load_binary_image(img_path, threshold=threshold, invert=invert, blur_radius=blur_radius)

    if auto_crop:
        bg = Image.new("L", bw.size, 255)
        bbox = ImageChops.difference(bw, bg).getbbox()
        if bbox is None:
            raise ValueError("No foreground pixels found in image.")
        bw = bw.crop(bbox)

    w, h = bw.size
    px = bw.load()

    pitch_um = min(max_width_um / w, max_height_um / h)
    if spacing_um >= pitch_um:
        raise ValueError(
            f"spacing ({spacing_um} um) must be smaller than computed pixel pitch ({pitch_um:.4f} um)."
        )

    art_w_um = w * pitch_um
    art_h_um = h * pitch_um

    offset_x_um = (max_width_um - art_w_um) / 2.0
    offset_y_um = (max_height_um - art_h_um) / 2.0

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = lib.new_cell(cell_name)

    half_gap = spacing_um / 2.0
    rects = []

    for y in range(h):
        y_bot = offset_y_um + (h - 1 - y) * pitch_um + half_gap
        y_top = offset_y_um + (h - y) * pitch_um - half_gap
        if y_top <= y_bot:
            continue

        if spacing_um == 0.0:
            x = 0
            while x < w:
                if px[x, y] == 0:
                    x_start = x
                    while x < w and px[x, y] == 0:
                        x += 1
                    x_left = offset_x_um + x_start * pitch_um
                    x_right = offset_x_um + x * pitch_um
                    if x_right > x_left:
                        rects.append(gdstk.rectangle((x_left, y_bot), (x_right, y_top), layer=layer, datatype=datatype))
                else:
                    x += 1
        else:
            for x in range(w):
                if px[x, y] == 0:
                    x_left = offset_x_um + x * pitch_um + half_gap
                    x_right = offset_x_um + (x + 1) * pitch_um - half_gap
                    if x_right > x_left:
                        rects.append(gdstk.rectangle((x_left, y_bot), (x_right, y_top), layer=layer, datatype=datatype))

    if not rects:
        raise ValueError("No geometry generated.")

    merged = gdstk.boolean(rects, [], "or", layer=layer, datatype=datatype)

    # Fracture polygons with interior holes into hole-free simple polygons before RDP smoothing
    simple_pieces = []
    for poly in merged:
        simple_pieces.extend(poly.fracture())

    snapped_polys = []
    for poly in simple_pieces:
        snapped_polys.extend(simplify_and_snap(poly, simplify_tol_um, grid_um, layer, datatype))

    # Re-merge cleanly after snapping so fractured seams disappear
    final_polys = (
        gdstk.boolean(snapped_polys, [], "or", layer=layer, datatype=datatype)
        if snapped_polys
        else []
    )

    cell.add(*final_polys)

    # Add fill blocker rectangle around the bounding box of Metal5, clamped to [0, max_width] x [0, max_height]
    fb_msg = "none"
    if fill_block_margin_um is not None and final_polys:
        bbox = cell.bounding_box()
        if bbox is not None:
            (xmin, ymin), (xmax, ymax) = bbox
            fb_x0 = max(0.0, snap_um(xmin - fill_block_margin_um, grid_um))
            fb_y0 = max(0.0, snap_um(ymin - fill_block_margin_um, grid_um))
            fb_x1 = min(snap_um(max_width_um, grid_um), snap_um(xmax + fill_block_margin_um, grid_um))
            fb_y1 = min(snap_um(max_height_um, grid_um), snap_um(ymax + fill_block_margin_um, grid_um))
            if fb_x1 > fb_x0 and fb_y1 > fb_y0:
                fb_rect = gdstk.rectangle(
                    (fb_x0, fb_y0),
                    (fb_x1, fb_y1),
                    layer=fill_block_layer,
                    datatype=fill_block_datatype,
                )
                cell.add(fb_rect)
                fb_msg = (
                    f"({fb_x0:.3f}, {fb_y0:.3f})->({fb_x1:.3f}, {fb_y1:.3f}) "
                    f"on {fill_block_layer}/{fill_block_datatype}"
                )

    lib.write_gds(gds_path)
    print(
        f"Saved {gds_path} (cell='{cell_name}'): cropped={w}x{h}px -> {art_w_um:.3f} x {art_h_um:.3f} um centered in "
        f"{max_width_um:.3f} x {max_height_um:.3f} um "
        f"(polygons={len(final_polys)}, grid={grid_um} um, simplify={simplify_tol_um} um) on {layer}/{datatype}; "
        f"fill_block={fb_msg}"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("img", help="Input image path (PNG, TIFF, etc.)")
    p.add_argument("gds", help="Output GDS path")
    p.add_argument("--layer", type=int, default=81)
    p.add_argument("--datatype", type=int, default=0)
    p.add_argument("--fill-block-layer", type=int, default=81, help="Fill blocker layer (default 81)")
    p.add_argument("--fill-block-datatype", type=int, default=5, help="Fill blocker datatype (default 5 for Metal5_blk)")
    p.add_argument(
        "--fill-block-margin",
        type=float,
        default=5.0,
        help="Size/bloating around Metal5 bbox in um, clamped to target box (default 5.0)",
    )
    p.add_argument("--no-fill-block", action="store_true", help="Do not generate fill blocker rectangle")
    p.add_argument("--max-width", type=float, default=100.0, help="Target box width in um")
    p.add_argument("--max-height", type=float, default=100.0, help="Target box height in um")
    p.add_argument("--spacing", type=float, default=0.0, help="Gap between pixel tiles in um (0 = merge)")
    p.add_argument("--grid", type=float, default=0.5, help="Manufacturing grid snap in um")
    p.add_argument("--threshold", type=int, default=64, help="Luminance cutoff 0-255 (default 64)")
    p.add_argument("--blur", type=float, default=1.2, help="Pre-vectorization Gaussian blur radius in px (0 = off)")
    p.add_argument("--simplify", type=float, default=0.25, help="Polygon simplification tolerance in um (0 = off)")
    p.add_argument("--invert", action="store_true", help="Treat light pixels as foreground")
    p.add_argument("--no-crop", action="store_true", help="Do not auto-crop margins")
    p.add_argument("--cell", default=None, help="Top GDS cell name (default: output filename without .gds)")
    args = p.parse_args()

    png_to_gds(
        args.img,
        args.gds,
        layer=args.layer,
        datatype=args.datatype,
        fill_block_layer=args.fill_block_layer,
        fill_block_datatype=args.fill_block_datatype,
        fill_block_margin_um=None if args.no_fill_block else args.fill_block_margin,
        max_width_um=args.max_width,
        max_height_um=args.max_height,
        spacing_um=args.spacing,
        grid_um=args.grid,
        threshold=args.threshold,
        blur_radius=args.blur,
        simplify_tol_um=args.simplify,
        invert=args.invert,
        auto_crop=not args.no_crop,
        cell_name=args.cell,
    )
