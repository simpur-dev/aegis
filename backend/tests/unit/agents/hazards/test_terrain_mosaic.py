"""Small georeferenced grids test corner, shared-post, nodata and version invariants."""

import array
import gzip
import hashlib
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from aegis.agents.hazards import offline_assets, terrain_catalog
from aegis.agents.hazards.data_agent.tools import terrain_dem as td
from aegis.services.runs import evidence


@pytest.fixture
def tiles(monkeypatch):
    # At the equator a 1/10 degree step and an 11.1 km radius give a 3 x 3 window.
    monkeypatch.setattr(td, "SRTM_SIZE", 11)
    grids = []
    for y in [-1, 0]:
        for x in [-1, 0]:
            name = td.tile_name(y, x)
            info = td.TileInfo(name, Path(name), td.tile_url(name), "", True, 242)
            # The shared equator/meridian is a real zero, with independent slopes in x/y.
            vals = array.array("h", [(10 * (y + 1) - r) * 20 + (10 * x + c) for r in range(11) for c in range(11)])
            grids.append(td.DemGrid(11, y + 1, x, 0.1, vals, info))
    return grids


def test_global_posts_are_aligned_regardless_of_input_order(tiles):
    sub = td.mosaic(iter(tiles), 0, 0, 11.1)
    assert sub.values == [19, 20, 21, -1, 0, 1, -21, -20, -19]
    assert sub.values == td.mosaic(reversed(tiles), 0, 0, 11.1).values
    assert sub.lat_lon(1, 1) == (0, 0) and sub.valid(0)
    assert sub.mosaic["duplicate_posts"] == 7 and sub.mosaic["valid"] == 9
    assert not sub.clipped and sub.coverage == 1
    assert len(sub.mosaic["tiles"]) == 4 and sub.info.name == "N00E000"


def test_void_on_seam_uses_only_an_actual_neighbour(tiles):
    tiles[-1].values[110] = td.VOID
    tiles[-1].values[100] = td.VOID
    for order in (tiles, reversed(tiles)):
        sub = td.mosaic(order, 0, 0, 11.1)
        assert sub.value(1, 1) == 0 and sub.value(0, 2) == td.VOID
        assert sub.mosaic["valid"] == 8 and sub.mosaic["void"] == 1
        assert sub.mosaic["uncovered"] == 0


def test_partial_window_never_counts_uncovered_as_valid(tiles):
    sub = td.mosaic(tiles[1:], 0, 0, 11.1)
    assert sub.clipped and sub.coverage == 0.75 and sub.mosaic["missing_tiles"] == ["S01W001"]
    assert sub.value(2, 0) == td.VOID and sub.mosaic["uncovered"] == 1 and sub.mosaic["void"] == 0
    with pytest.raises(td.DemError, match="中心"):
        td.mosaic(tiles[:-1], 0, 0, 11.1)


def test_conflicting_or_misaligned_tiles_stop_processing(tiles):
    with pytest.raises(td.DemError, match="重复"):
        td.mosaic(tiles + tiles, 0, 0, 11.1)
    with pytest.raises(td.DemError, match="分辨率"):
        td.mosaic([replace(tiles[0], step_deg=0.2)], 0, 0, 11.1)
    tiles[-1].values[110] = 8
    with pytest.raises(td.DemError, match="接缝冲突"):
        td.mosaic(tiles, 0, 0, 11.1)
    with pytest.raises(td.DemError, match="半径"):
        td.mosaic(tiles, 0, 0, 21)


def test_offline_reader_requires_registration_and_actual_bytes(tmp_path, monkeypatch, tiles):
    monkeypatch.setenv("AEGIS_TERRAIN_CACHE_DIR", str(tmp_path))
    name = "N00E000"
    path = tmp_path / (name + ".hgt.gz")
    path.write_bytes(gzip.compress(bytes(242)))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("create table assets (path text,sha256 text)")
        assert not offline_assets.dem_sources(db, 0.5, 0.5, 8, {})
        db.execute("insert into assets values(?,?)", ("backend/data/terrain/dem_cache/" + path.name, sha))
        sources = offline_assets.dem_sources(db, 0.5, 0.5, 8, {})
    monkeypatch.setattr(td, "fetch_tile", lambda *a: pytest.fail("offline read used network"))
    sub = offline_assets.cached_dem(0.5, 0.5, 8, sources=sources)
    assert sub.mosaic["valid"] == 9
    with pytest.raises(td.DemError, match="摘要"):
        offline_assets.cached_dem(0.5, 0.5, 8, sources={name: {**sources[name], "sha256": "0" * 64}})
    for raw, reason in [(b"bad", "解压"), (gzip.compress(bytes(244)), "尺寸")]:
        path.write_bytes(raw)
        with pytest.raises(td.DemError, match=reason):
            td.load_grid(td.TileInfo(name, path, "", "", True, len(raw)))


def test_overlay_is_optional_but_never_silently_ignored_on_corruption(tmp_path, monkeypatch):
    monkeypatch.setattr(terrain_catalog, "DIRECTORY", tmp_path)
    assert terrain_catalog.active() == ("", {})
    (tmp_path / terrain_catalog.ARTIFACT).write_bytes(b"{}")
    with pytest.raises(ValueError, match="登记版"):
        terrain_catalog.active()
    assert terrain_catalog.manifest_version("base", "") == "base"
    assert terrain_catalog.manifest_version("base", "x") != terrain_catalog.manifest_version("base", "y")
    assert not evidence.input_version("terrain")
