# Raster artwork generator

Operational guidance for `create_gds_logo.py`. The repository's sole normative
requirements are in [integration_spec.md](../integration_spec.md).

The generator uses Pillow and gdstk to convert PNG/TIFF artwork into fixed-size
pixel rectangles, then unions them into GDS polygons. Defaults are 0.5 × 0.5 µm
pixels on a 0.5 µm grid, Metal5 (81/0), inside a 100 × 100 µm envelope. Polygon
edges remain pixelated; there is no RDP simplification or angled edge smoothing.

```sh
python3 -m pip install gdstk Pillow
python3 art/create_gds_logo.py image.png LOGO.gds --cell IEEE_LOGO
```

## Processing

1. Composite transparency onto white and threshold to a binary foreground mask.
   Dark pixels are foreground unless `--invert` is used. Optional raster blur
   is disabled by default.
2. Crop foreground bounds unless `--no-crop` is supplied.
3. Fit a whole number of fixed-size pixels inside the target envelope, retaining
   the source aspect ratio to the nearest pixel. Resample with nearest-neighbor
   interpolation. Features below this physical resolution can disappear.
4. Center the pixel lattice on the manufacturing grid, flipping image Y into
   layout Y. Centering may differ by up to half a grid step from the exact center.
5. Draw one rectangle per foreground pixel. `--spacing` is a gap between these
   fixed-size rectangles, not an inset that reduces their width.
6. Boolean-union the rectangles without simplifying, smoothing or rescaling the
   polygon boundaries. Holes and stepped contours are retained.
7. Optionally create a grid-aligned fill blocker, expanded around the artwork
   and clamped inside the target envelope. Write one GDS cell at 1 nm precision.

Coordinates are nonnegative within the target envelope. The cell origin is
its envelope's lower-left corner; the artwork is centered inside it.

## Options

| Option | Default | Meaning |
| --- | --- | --- |
| `--pixel-size` | `0.5` | Rectangle side length in µm; positive grid multiple |
| `--grid` | `0.5` | Coordinate grid in µm; positive multiple of 0.001 µm |
| `--max-width`, `--max-height` | `100` | Target envelope dimensions in µm |
| `--spacing` | `0` | Inter-pixel gap in µm; nonnegative grid multiple |
| `--layer`, `--datatype` | `81`, `0` | Artwork GDS layer/datatype |
| `--threshold` | `64` | Luminance cutoff, 0–255 |
| `--blur` | `0` | Optional input-mask blur radius in pixels |
| `--invert` | off | Select light foreground instead of dark foreground |
| `--no-crop` | off | Preserve source-image margins |
| `--cell` | output filename stem | GDS cell name |
| `--fill-block-layer`, `--fill-block-datatype` | `81`, `5` | Fill-blocker layer/datatype |
| `--fill-block-margin` | `5` | Nonnegative blocker expansion in µm |
| `--no-fill-block` | off | Omit the blocker |
| `--simplify` | `0` | Deprecated; accepted but ignored, with a notice if nonzero |

The target envelope must fit at least one pixel. Invalid grids, negative gaps,
empty input masks and foreground lost during resampling produce errors.

```sh
# Default minimum pixels, pixelated contour, merged adjacent rectangles:
python3 art/create_gds_logo.py logo.png LOGO.gds --pixel-size 0.5

# Larger tiles with gaps; each tile remains 1 × 1 µm:
python3 art/create_gds_logo.py logo.png TILED.gds --pixel-size 1 --spacing 0.5
```

Existing library GDS files are not regenerated automatically by editing this
script. Run the generator for the source artwork you want to update.
