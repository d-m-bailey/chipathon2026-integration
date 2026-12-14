# Technical Specification: `create_gds_logo.py`

## 1. Overview
`create_gds_logo.py` is a Python command-line utility that converts 2-tone or transparent raster artwork (PNG, TIFF, and other Pillow-supported formats) into a smoothed, grid-snapped, single-cell GDSII layout suitable for integrated circuit top-metal logo artwork (defaulting to `gf180mcu` Metal5 on layer `81/0`) along with a clamped dummy-metal fill-blocker rectangle (defaulting to `81/5`).

---

## 2. Requirements & Dependencies
* **Python:** Python 3.10+ (uses `X | Y` union type annotations)
* **Third-Party Packages:**
  * `gdstk` — GDSII library/cell construction, polygon fracturing, boolean `OR` merging, and `.gds` serialization
  * `Pillow` (`PIL`) — Raster image decoding, alpha compositing, luminance thresholding, Gaussian filtering, and bounding-box cropping

---

## 3. Command-Line Interface (CLI)

### Invocation
```bash
./create_gds_logo.py <img_path> <gds_path> [OPTIONS]
```

### Positional Arguments
| Argument | Type | Description |
| :--- | :--- | :--- |
| `img` | `str` | Input raster image path (`.png`, `.tif`, `.tiff`, etc.). |
| `gds` | `str` | Output GDSII file path (`.gds`). |

### Optional Arguments
| Flag | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `--layer` | `int` | `81` | GDS layer number for foreground artwork polygons. |
| `--datatype` | `int` | `0` | GDS datatype number for foreground artwork polygons. |
| `--fill-block-layer` | `int` | `81` | GDS layer number for the dummy-metal fill-blocker rectangle. |
| `--fill-block-datatype` | `int` | `5` | GDS datatype number for the dummy-metal fill-blocker rectangle (`Metal5_blk`). |
| `--fill-block-margin` | `float` | `5.0` | Expansion margin (in `µm`) added around the generated artwork bounding box, clamped strictly inside `[0, max_width] × [0, max_height]`. |
| `--no-fill-block` | `flag` | `False` | Disables generation of the fill-blocker rectangle. |
| `--max-width` | `float` | `100.0` | Target bounding envelope width in `µm`. |
| `--max-height` | `float` | `100.0` | Target bounding envelope height in `µm`. |
| `--spacing` | `float` | `0.0` | Gap (in `µm`) between adjacent pixel tiles (`0.0` merges contiguous pixels). |
| `--grid` | `float` | `0.5` | Manufacturing grid snap increment in `µm`. |
| `--threshold` | `int` | `64` | 8-bit grayscale luminance cutoff (`0–255`) separating foreground from background. |
| `--blur` | `float` | `1.2` | Pre-vectorization Gaussian blur radius in pixels (`0` disables smoothing). |
| `--simplify` | `float` | `0.25` | Ramer-Douglas-Peucker polygon simplification tolerance in `µm` (`0` disables simplification). |
| `--invert` | `flag` | `False` | Treats light pixels (`>= threshold`) as foreground instead of dark pixels (`< threshold`). |
| `--no-crop` | `flag` | `False` | Preserves original image margins instead of auto-cropping empty borders. |
| `--cell` | `str` | `<gds_stem>` | Top GDS cell name (defaults to output filename minus `.gds`, e.g., `IEEE.gds` -> `IEEE`). |

---

## 4. Processing Pipeline & Algorithms

### 4.1 Image Normalization & Alpha Compositing (`load_binary_image`)
1. Opens the input image via `Pillow` and converts it to `RGBA`.
2. Composites transparent pixels onto an opaque white background `(255, 255, 255, 255)` before converting to 8-bit grayscale (`L`), preventing transparent backgrounds from flattening to black foreground.
3. Applies luminance thresholding (`p < threshold` by default, or `p >= threshold` when `--invert` is set) to create a binary mask (`0` = foreground, `255` = background).

### 4.2 Pre-Vectorization Edge Smoothing
* When `--blur > 0`, applies `ImageFilter.GaussianBlur(radius=blur_radius)` to the binary mask and re-thresholds at luminance `128` to eliminate single-pixel stair-step noise prior to polygon extraction.

### 4.3 Auto-Cropping
* Unless `--no-crop` is set, computes the tight bounding box of all foreground (`0`) pixels using `ImageChops.difference` against a solid white reference image and crops the binary mask to `(w, h)` pixels.
* Raises `ValueError` if no foreground pixels remain.

### 4.4 Aspect-Ratio-Preserving Scaling & Centering
* Computes a uniform pixel pitch so the cropped artwork fits inside the target envelope while preserving its aspect ratio:
  * `pitch_um = min(max_width_um / w, max_height_um / h)`
* Validates that `spacing_um < pitch_um`.
* Places the cell origin `(0, 0)` at the bottom-left corner of the `[0, max_width_um] × [0, max_height_um]` envelope and centers the scaled artwork (`art_w_um × art_h_um`) inside it:
  * `art_w_um = w * pitch_um`
  * `art_h_um = h * pitch_um`
  * `offset_x_um = (max_width_um - art_w_um) / 2.0`
  * `offset_y_um = (max_height_um - art_h_um) / 2.0`
* Flips the vertical axis so image row `y = 0` (top) maps to the top (`+Y`) of the GDS cell.

### 4.5 Raster-to-Polygon Vectorization
* **Merged Mode (`--spacing 0`):** Scans each row using horizontal run-length encoding to emit contiguous rectangles, then merges all rectangles into unified polygons with `gdstk.boolean(rects, [], "or", layer=layer, datatype=datatype)`.
* **Tiled Mode (`--spacing > 0`):** Emits individual pixel rectangles inset by `spacing_um / 2` on all four edges, followed by `gdstk.boolean(..., "or")`.

### 4.6 Hole Fracturing, RDP Simplification, & Grid Snapping
1. **Hole Fracturing:** Calls `poly.fracture()` on every merged polygon to split polygons containing interior cutouts into hole-free simple polygons, preventing closed-loop simplification from crossing zero-width keyhole bridge edges.
2. **Closed-Polygon Simplification (`simplify_closed_polygon`):** Splits each simple polygon loop into two open vertex chains (`[0 .. mid]` and `[mid .. n-1, 0]`) and applies Ramer-Douglas-Peucker simplification (`_rdp_open`) with perpendicular distance tolerance `--simplify` (`µm`) to convert stair-stepped runs into straight angled segments.
3. **Grid Snapping & Seam Re-Merge (`simplify_and_snap`):** Snaps every vertex coordinate to `round(val / grid_um) * grid_um`, strips consecutive duplicate vertices, drops degenerate polygons with fewer than 3 vertices, and runs a final `gdstk.boolean(..., "or")` pass to cleanly merge fractured seams.

### 4.7 Clamped Fill-Blocker Generation
* Unless `--no-fill-block` is set, computes `((xmin, ymin), (xmax, ymax))` from `cell.bounding_box()` over the finalized artwork geometry.
* Bloats each side by `--fill-block-margin`, snaps to `--grid`, and clamps strictly within `[0, max_width_um] × [0, max_height_um]`:
  * `fb_x0 = max(0.0, snap_um(xmin - margin, grid_um))`
  * `fb_y0 = max(0.0, snap_um(ymin - margin, grid_um))`
  * `fb_x1 = min(snap_um(max_width_um, grid_um), snap_um(xmax + margin, grid_um))`
  * `fb_y1 = min(snap_um(max_height_um, grid_um), snap_um(ymax + margin, grid_um))`
* Emits the fill-blocker rectangle on `--fill-block-layer` / `--fill-block-datatype` when `fb_x1 > fb_x0` and `fb_y1 > fb_y0`.

### 4.8 GDSII Serialization & Stdout Summary
* Creates a `gdstk.Library(unit=1e-6, precision=1e-9)` containing the single top cell (`cell_name`), writes `gds_path`, and prints a single-line summary reporting output path, cell name, cropped pixel dimensions, scaled dimensions, target envelope dimensions, polygon count, grid size, simplification tolerance, target layer/datatype, and fill-blocker bounding coordinates.

---

## 5. Error Conditions
| Exception | Condition |
| :--- | :--- |
| `ValueError("No foreground pixels found in image.")` | Thresholding produces an all-background image with an empty bounding box. |
| `ValueError("spacing (...) must be smaller than computed pixel pitch (...).")` | `--spacing` is greater than or equal to the scaled pixel pitch `pitch_um`. |
| `ValueError("No geometry generated.")` | All candidate rectangles collapse to zero width or zero height. |

---

## 6. Usage Examples

**Default `gf180mcu` Metal5 logo (`100 × 100 µm` envelope, `(0, 0)` origin, `0.5 µm` grid, `5.0 µm` clamped `81/5` fill blocker):**
```bash
./create_gds_logo.py Ieee_blue_icon.png IEEE.gds
```

**TIFF input with custom envelope, finer grid, and explicit cell name:**
```bash
./create_gds_logo.py logo.tif CUSTOM_LOGO.gds \
  --max-width 120 --max-height 80 \
  --grid 0.05 --simplify 0.15 \
  --cell chipathon_logo
```

**Generate artwork only without a fill-blocker layer:**
```bash
./create_gds_logo.py logo.png LOGO_ONLY.gds --no-fill-block
```
