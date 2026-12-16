"""Check artwork geometry using the generator's real optional dependencies."""
import importlib.util
from pathlib import Path

import pytest

gdstk = pytest.importorskip('gdstk')
Image = pytest.importorskip('PIL.Image')

spec = importlib.util.spec_from_file_location('create_gds_logo', Path(__file__).parents[2] / 'art/create_gds_logo.py')
art = importlib.util.module_from_spec(spec)
spec.loader.exec_module(art)


def image(path, size, points):
    mask = Image.new('L', size, 255)
    for point in points:
        mask.putpixel(point, 0)
    mask.save(path)


@pytest.mark.parametrize("pixel,grid", [(0.5,0.5), (1.0,0.5), (0.25,0.25)])
def test_pixels_are_minimum_rectangles_then_merged_without_diagonals(tmp_path, monkeypatch, pixel, grid):
    source, output = tmp_path / 'art.png', tmp_path / 'art.gds'
    foreground = [(0, 0), (0, 1), (1, 1), (1, 2), (2, 2)]
    image(source, (3, 3), foreground)
    rectangles = []
    original = gdstk.rectangle
    def rectangle(p0, p1, **kwargs):
        rectangles.append((p0, p1))
        return original(p0, p1, **kwargs)
    monkeypatch.setattr(gdstk, 'rectangle', rectangle)
    art.png_to_gds(str(source), str(output), max_width_um=3*pixel, max_height_um=3*pixel,
                   pixel_size_um=pixel, grid_um=grid,
                   auto_crop=False, fill_block_margin_um=None, simplify_tol_um=10)
    assert len(rectangles) == len(foreground)
    assert all(p1[0] - p0[0] == pixel and p1[1] - p0[1] == pixel for p0, p1 in rectangles)
    polygons = gdstk.read_gds(output).top_level()[0].polygons
    assert len(polygons) < len(rectangles)
    assert sum(poly.area() for poly in polygons) == len(foreground)*pixel**2
    for poly in polygons:
        points = list(poly.points)
        for p0, p1 in zip(points, points[1:] + points[:1]):
            assert p0[0] == p1[0] or p0[1] == p1[1]
            assert all(abs(value / grid - round(value / grid)) < 1e-8 for value in p0)


def test_pixel_union_preserves_holes(tmp_path):
    source, output = tmp_path / 'hole.png', tmp_path / 'hole.gds'
    foreground = [(x, y) for x in range(3) for y in range(3) if (x, y) != (1, 1)]
    image(source, (3, 3), foreground)
    art.png_to_gds(str(source), str(output), max_width_um=1.5, max_height_um=1.5,
                   auto_crop=False, fill_block_margin_um=None)
    actual = gdstk.read_gds(output).top_level()[0].polygons
    expected = [gdstk.rectangle((x * 0.5, (2-y) * 0.5), ((x+1)*0.5, (3-y)*0.5)) for x,y in foreground]
    assert gdstk.boolean(actual, expected, 'xor', precision=0.001) == []


def test_spacing_does_not_shrink_minimum_pixels(tmp_path):
    source, output = tmp_path / 'spaced.png', tmp_path / 'spaced.gds'
    image(source, (2, 1), [(0, 0), (1, 0)])
    art.png_to_gds(str(source), str(output), max_width_um=1.5, max_height_um=0.5,
                   spacing_um=0.5, fill_block_margin_um=None)
    polygons = gdstk.read_gds(output).top_level()[0].polygons
    assert len(polygons) == 2
    assert all(poly.area() == 0.25 for poly in polygons)
    assert sorted(poly.bounding_box()[0][0] for poly in polygons) == [0, 1]


def test_transparency_crop_and_blocker_remain_supported(tmp_path):
    source, output = tmp_path / 'alpha.png', tmp_path / 'alpha.gds'
    mask = Image.new('RGBA', (5, 5), (0, 0, 0, 0))
    mask.putpixel((2, 2), (0, 0, 0, 255))
    mask.save(source)
    art.png_to_gds(str(source), str(output), max_width_um=2, max_height_um=1)
    polygons = gdstk.read_gds(output).top_level()[0].polygons
    metal = [poly for poly in polygons if (poly.layer, poly.datatype) == (81, 0)]
    block = [poly for poly in polygons if (poly.layer, poly.datatype) == (81, 5)]
    assert sum(poly.area() for poly in metal) == 1
    assert len(block) == 1
    assert list(map(tuple, block[0].bounding_box())) == [(0, 0), (2, 1)]


@pytest.mark.parametrize('kwargs', [{'grid_um':0}, {'pixel_size_um':0.75},
    {'pixel_size_um':0.25}, {'spacing_um':0.1}, {'max_width_um':0.1}])
def test_invalid_grid_or_envelope_is_rejected(tmp_path, kwargs):
    source, output = tmp_path / 'input.png', tmp_path / 'output.gds'
    image(source, (1, 1), [(0, 0)])
    with pytest.raises(ValueError):
        art.png_to_gds(str(source), str(output), **kwargs)
    assert not output.exists()
