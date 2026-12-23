#!/usr/bin/env python3
"""Publish Planetiler MBTiles to a dedicated Cloudflare R2 bucket.

The source MBTiles database is read-only. Tiles are written as XYZ paths matching
the app's existing /india/{z}/{x}/{y} URL template. Publishing is a dry run
unless --apply is supplied. --prune is optional and runs only after every
requested upload has succeeded.
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable

import boto3
from botocore.config import Config


TILE_CONTENT_TYPE = "application/vnd.mapbox-vector-tile"
DEFAULT_CACHE_CONTROL = "public, max-age=3600, s-maxage=86400"
ALLOWED_TILE_BUCKETS = {
    "vaisentra-osm-vector-tiles",
    "vaisentra-osm-vector-tiles-qa",
}


def xyz_tile_coordinates(zoom: int, column: int, tms_row: int) -> tuple[int, int, int]:
    """Convert an MBTiles TMS row to the XYZ row used by Mapbox clients."""
    if not isinstance(zoom, int) or not 0 <= zoom <= 30:
        raise ValueError(f"Invalid zoom level: {zoom!r}")
    limit = 1 << zoom
    if not isinstance(column, int) or not 0 <= column < limit:
        raise ValueError(f"Invalid tile column {column!r} at zoom {zoom}")
    if not isinstance(tms_row, int) or not 0 <= tms_row < limit:
        raise ValueError(f"Invalid TMS tile row {tms_row!r} at zoom {zoom}")
    return zoom, column, limit - 1 - tms_row


def tile_object_key(prefix: str, zoom: int, column: int, xyz_row: int) -> str:
    clean_prefix = prefix.strip("/")
    if not clean_prefix or any(part in {"", ".", ".."} for part in clean_prefix.split("/")):
        raise ValueError("Tile prefix must be a non-empty safe object-key path")
    return f"{clean_prefix}/{zoom}/{column}/{xyz_row}"


def tile_http_metadata(tile_data: bytes, cache_control: str) -> dict[str, str]:
    metadata = {
        "ContentType": TILE_CONTENT_TYPE,
        "CacheControl": cache_control,
    }
    if tile_data.startswith(b"\x1f\x8b"):
        metadata["ContentEncoding"] = "gzip"
    return metadata


def read_mbtiles_metadata(connection: sqlite3.Connection) -> dict[str, str]:
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    if "tiles" not in tables:
        raise ValueError("MBTiles database does not contain the required tiles table")
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(tiles)")
    }
    required = {"zoom_level", "tile_column", "tile_row", "tile_data"}
    if not required.issubset(columns):
        raise ValueError("MBTiles tiles table is missing required columns")
    if "metadata" not in tables:
        raise ValueError("MBTiles database does not contain the metadata table")
    return {
        str(name): str(value)
        for name, value in connection.execute("SELECT name, value FROM metadata")
    }


def open_mbtiles(path: Path) -> tuple[sqlite3.Connection, dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"MBTiles file does not exist: {path}")
    uri = f"{path.resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        metadata = read_mbtiles_metadata(connection)
        tile_format = metadata.get("format", "").lower()
        if tile_format != "pbf":
            raise ValueError(
                f"Expected an OpenMapTiles PBF archive (metadata format=pbf), got {tile_format or 'missing'}"
            )
        return connection, metadata
    except Exception:
        connection.close()
        raise


def create_r2_client() -> Any:
    account_id = os.getenv("R2_ACCOUNT_ID", "").strip()
    access_key = os.getenv("R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    if not re.fullmatch(r"[a-fA-F0-9]{32}", account_id):
        raise ValueError("R2_ACCOUNT_ID must be the 32-character Cloudflare account ID")
    if not access_key or not secret_key:
        raise ValueError("R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY must be set")
    return boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 5, "mode": "standard"},
            connect_timeout=10,
            read_timeout=60,
        ),
    )


def _chunks(items: Iterable[str], size: int) -> Iterable[list[str]]:
    batch: list[str] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def publish_mbtiles(
    *,
    mbtiles_path: Path,
    bucket: str,
    prefix: str,
    client: Any,
    apply: bool,
    workers: int = 8,
    batch_size: int = 256,
    limit: int | None = None,
    prune: bool = False,
    cache_control: str = DEFAULT_CACHE_CONTROL,
) -> dict[str, int]:
    if bucket not in ALLOWED_TILE_BUCKETS:
        raise ValueError(
            "Refusing to publish outside the dedicated OSM tile buckets: "
            + ", ".join(sorted(ALLOWED_TILE_BUCKETS))
        )
    tile_object_key(prefix, 0, 0, 0)
    if apply and client is None:
        raise ValueError("An R2 client is required when --apply is enabled")
    if workers < 1 or workers > 64:
        raise ValueError("workers must be between 1 and 64")
    if batch_size < workers or batch_size > 4096:
        raise ValueError("batch_size must be between workers and 4096")
    if limit is not None and limit < 1:
        raise ValueError("limit must be a positive integer")
    if prune and limit is not None:
        raise ValueError("--prune cannot be combined with --limit")

    connection, metadata = open_mbtiles(mbtiles_path)
    wanted_connection: sqlite3.Connection | None = None
    uploaded = 0
    pruned = 0
    try:
        total_tiles = int(connection.execute("SELECT COUNT(*) FROM tiles").fetchone()[0])
        selected_tiles = min(total_tiles, limit) if limit is not None else total_tiles
        print(
            f"MBTiles: format={metadata.get('format')}, "
            f"minzoom={metadata.get('minzoom', 'unknown')}, "
            f"maxzoom={metadata.get('maxzoom', 'unknown')}, "
            f"tiles={total_tiles:,}; selected={selected_tiles:,}"
        )
        if not apply:
            print("DRY RUN: no R2 objects will be written or deleted. Pass --apply to publish.")
            return {"source_tiles": total_tiles, "uploaded": 0, "pruned": 0}

        if prune:
            temp_file = tempfile.NamedTemporaryFile(prefix="osm-r2-wanted-", suffix=".sqlite3", delete=False)
            temp_path = Path(temp_file.name)
            temp_file.close()
            wanted_connection = sqlite3.connect(temp_path)
            wanted_connection.execute(
                "CREATE TABLE wanted (object_key TEXT PRIMARY KEY) WITHOUT ROWID"
            )

        sql = (
            "SELECT zoom_level, tile_column, tile_row, tile_data "
            "FROM tiles ORDER BY zoom_level, tile_column, tile_row"
        )
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        cursor = connection.execute(sql)

        def upload_one(key: str, data: bytes) -> None:
            client.put_object(
                Bucket=bucket,
                Key=key,
                Body=data,
                **tile_http_metadata(data, cache_control),
            )

        with ThreadPoolExecutor(max_workers=workers) as executor:
            while True:
                rows = cursor.fetchmany(batch_size)
                if not rows:
                    break
                futures = []
                wanted_keys = []
                for zoom, column, tms_row, tile_data in rows:
                    z, x, y = xyz_tile_coordinates(
                        int(zoom), int(column), int(tms_row)
                    )
                    key = tile_object_key(prefix, z, x, y)
                    wanted_keys.append(key)
                    futures.append(executor.submit(upload_one, key, bytes(tile_data)))
                if wanted_connection is not None:
                    wanted_connection.executemany(
                        "INSERT OR IGNORE INTO wanted(object_key) VALUES (?)",
                        ((key,) for key in wanted_keys),
                    )
                    wanted_connection.commit()
                for future in as_completed(futures):
                    future.result()
                    uploaded += 1
                print(f"Uploaded {uploaded:,}/{selected_tiles:,} tiles", flush=True)

        if wanted_connection is not None:
            paginator = client.get_paginator("list_objects_v2")
            delete_batch: list[dict[str, str]] = []
            for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix.strip('/')}/"):
                for obj in page.get("Contents", []):
                    key = str(obj.get("Key", ""))
                    exists = wanted_connection.execute(
                        "SELECT 1 FROM wanted WHERE object_key = ?", (key,)
                    ).fetchone()
                    if exists is None:
                        delete_batch.append({"Key": key})
                    if len(delete_batch) == 1000:
                        response = client.delete_objects(
                            Bucket=bucket,
                            Delete={"Objects": delete_batch, "Quiet": True},
                        )
                        errors = response.get("Errors", [])
                        if errors:
                            raise RuntimeError(f"R2 returned {len(errors)} stale-object deletion errors")
                        pruned += len(delete_batch)
                        delete_batch = []
            if delete_batch:
                response = client.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": delete_batch, "Quiet": True},
                )
                errors = response.get("Errors", [])
                if errors:
                    raise RuntimeError(f"R2 returned {len(errors)} stale-object deletion errors")
                pruned += len(delete_batch)

        return {"source_tiles": total_tiles, "uploaded": uploaded, "pruned": pruned}
    finally:
        connection.close()
        if wanted_connection is not None:
            wanted_connection.close()
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mbtiles", type=Path, default=Path(__file__).with_name("tiles") / "india.mbtiles")
    parser.add_argument("--bucket", default=os.getenv("R2_BUCKET", ""))
    parser.add_argument("--prefix", default="india", help="R2 object-key prefix (default: india)")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--limit", type=int, help="Upload only the first N tiles (smoke test only)")
    parser.add_argument("--cache-control", default=DEFAULT_CACHE_CONTROL)
    parser.add_argument("--apply", action="store_true", help="Actually write objects to R2; otherwise this is a dry run")
    parser.add_argument("--prune", action="store_true", help="After a complete upload, delete stale objects under this prefix")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.bucket:
        print("ERROR: pass --bucket or set R2_BUCKET", file=sys.stderr)
        return 2
    try:
        client = create_r2_client() if args.apply else None
        result = publish_mbtiles(
            mbtiles_path=args.mbtiles,
            bucket=args.bucket,
            prefix=args.prefix,
            client=client,
            apply=args.apply,
            workers=args.workers,
            batch_size=args.batch_size,
            limit=args.limit,
            prune=args.prune,
            cache_control=args.cache_control,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(
        f"Finished: source_tiles={result['source_tiles']:,}, "
        f"uploaded={result['uploaded']:,}, pruned={result['pruned']:,}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
