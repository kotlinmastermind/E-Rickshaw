from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from infra.osm.publish_mbtiles_to_r2 import (
    publish_mbtiles,
    tile_http_metadata,
    tile_object_key,
    xyz_tile_coordinates,
)


class FakeR2Client:
    def __init__(self) -> None:
        self.objects: dict[str, dict[str, object]] = {}

    def put_object(self, **kwargs: object) -> None:
        key = str(kwargs["Key"])
        self.objects[key] = kwargs

    def get_paginator(self, name: str) -> "FakePaginator":
        assert name == "list_objects_v2"
        return FakePaginator(self.objects)

    def delete_objects(self, **kwargs: object) -> dict[str, object]:
        for item in kwargs["Delete"]["Objects"]:  # type: ignore[index]
            self.objects.pop(str(item["Key"]), None)  # type: ignore[index]
        return {"Errors": []}


class FakePaginator:
    def __init__(self, objects: dict[str, dict[str, object]]) -> None:
        self.objects = objects

    def paginate(self, **kwargs: object):
        prefix = str(kwargs["Prefix"])
        yield {
            "Contents": [
                {"Key": key}
                for key in self.objects
                if key.startswith(prefix)
            ]
        }


def make_mbtiles(path: Path, rows: list[tuple[int, int, int, bytes]]) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE metadata (name TEXT PRIMARY KEY, value TEXT)"
        )
        connection.executemany(
            "INSERT INTO metadata(name, value) VALUES (?, ?)",
            [("name", "test"), ("format", "pbf"), ("minzoom", "0"), ("maxzoom", "2")],
        )
        connection.execute(
            """
            CREATE TABLE tiles (
                zoom_level INTEGER,
                tile_column INTEGER,
                tile_row INTEGER,
                tile_data BLOB
            )
            """
        )
        connection.executemany(
            "INSERT INTO tiles(zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)",
            rows,
        )


def test_mbtiles_tms_row_is_converted_to_xyz() -> None:
    assert xyz_tile_coordinates(2, 1, 0) == (2, 1, 3)


@pytest.mark.parametrize(
    ("zoom", "column", "tms_row"),
    [(0, 1, 0), (2, 4, 0), (2, 0, 4), (-1, 0, 0), (31, 0, 0)],
)
def test_invalid_tile_coordinates_are_rejected(
    zoom: int, column: int, tms_row: int
) -> None:
    with pytest.raises(ValueError):
        xyz_tile_coordinates(zoom, column, tms_row)


def test_tile_key_matches_current_app_template() -> None:
    assert tile_object_key("india", 2, 1, 3) == "india/2/1/3"
    with pytest.raises(ValueError):
        tile_object_key("../private", 2, 1, 3)


def test_gzip_tile_metadata_is_set_only_for_gzip_payloads() -> None:
    compressed = tile_http_metadata(b"\x1f\x8bcompressed", "public, max-age=60")
    uncompressed = tile_http_metadata(b"pbf", "public, max-age=60")

    assert compressed["ContentType"] == "application/vnd.mapbox-vector-tile"
    assert compressed["ContentEncoding"] == "gzip"
    assert uncompressed["ContentType"] == "application/vnd.mapbox-vector-tile"
    assert "ContentEncoding" not in uncompressed


def test_dry_run_never_writes_to_r2(tmp_path: Path) -> None:
    mbtiles = tmp_path / "india.mbtiles"
    make_mbtiles(mbtiles, [(2, 1, 0, b"\x1f\x8btest-tile")])
    client = FakeR2Client()

    result = publish_mbtiles(
        mbtiles_path=mbtiles,
        bucket="vaisentra-osm-vector-tiles-qa",
        prefix="india",
        client=client,
        apply=False,
    )

    assert result == {"source_tiles": 1, "uploaded": 0, "pruned": 0}
    assert client.objects == {}


def test_apply_uploads_gzip_pbf_at_xyz_key(tmp_path: Path) -> None:
    mbtiles = tmp_path / "india.mbtiles"
    make_mbtiles(mbtiles, [(2, 1, 0, b"\x1f\x8btest-tile")])
    client = FakeR2Client()

    result = publish_mbtiles(
        mbtiles_path=mbtiles,
        bucket="vaisentra-osm-vector-tiles-qa",
        prefix="india",
        client=client,
        apply=True,
        workers=1,
        batch_size=1,
    )

    assert result == {"source_tiles": 1, "uploaded": 1, "pruned": 0}
    item = client.objects["india/2/1/3"]
    assert item["Body"] == b"\x1f\x8btest-tile"
    assert item["ContentType"] == "application/vnd.mapbox-vector-tile"
    assert item["ContentEncoding"] == "gzip"


def test_prune_removes_only_stale_objects_after_upload(tmp_path: Path) -> None:
    mbtiles = tmp_path / "india.mbtiles"
    make_mbtiles(mbtiles, [(2, 1, 0, b"\x1f\x8bnew-tile")])
    client = FakeR2Client()
    client.objects["india/2/1/3"] = {"Key": "india/2/1/3"}
    client.objects["india/2/1/2"] = {"Key": "india/2/1/2"}
    client.objects["other/1/0/0"] = {"Key": "other/1/0/0"}

    result = publish_mbtiles(
        mbtiles_path=mbtiles,
        bucket="vaisentra-osm-vector-tiles-qa",
        prefix="india",
        client=client,
        apply=True,
        workers=1,
        batch_size=1,
        prune=True,
    )

    assert result == {"source_tiles": 1, "uploaded": 1, "pruned": 1}
    assert "india/2/1/3" in client.objects
    assert "india/2/1/2" not in client.objects
    assert "other/1/0/0" in client.objects


def test_publisher_refuses_private_or_unrelated_buckets(tmp_path: Path) -> None:
    mbtiles = tmp_path / "india.mbtiles"
    make_mbtiles(mbtiles, [(2, 1, 0, b"\x1f\x8btest-tile")])

    with pytest.raises(ValueError, match="dedicated OSM tile buckets"):
        publish_mbtiles(
            mbtiles_path=mbtiles,
            bucket="vaisentra-customer-documents",
            prefix="india",
            client=FakeR2Client(),
            apply=True,
            workers=1,
            batch_size=1,
        )
