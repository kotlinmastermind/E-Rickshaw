# Survey of India Bihar district display reference

This directory contains a **display-only cartographic derivative** of the Survey of India Bihar district-boundary Shapefile layer. It is separate from the NIC Bihar source asset in the parent directory. It does not replace, repair, or supersede the NIC source or its topology validation report.

## Provenance

- Authority: Survey of India
- Uploaded source archive SHA-256: `99503bdcc394bf19a123ab5d6d423a1d6411c8a7b6fc47496aa954eb4703c5d9`
- Source layer: `BIHAR_DISTRICT_BDY`
- Source CRS: custom Lambert Conformal Conic WGS84 (LCC_WGS84), read from the supplied `.prj`
- Output CRS: EPSG:4326, coordinates in longitude/latitude order
- Metadata workspace: `ABDB_CORR_2025 / UPDATED_STATE_DISTRICT_SUBDIST_2025_WITH_LGD`
- Source sync/modified date recorded in metadata: 2025-10-16
- Metadata creation date recorded in metadata: 2025-12-12
- Included LGD district codes: Saran 219, Vaishali 220, Samastipur 221, Patna 230

## Geometry handling

The three valid source district geometries are transformed to EPSG:4326 and simplified by 500 metres in the source projected CRS for 1:1M-scale admin-map rendering. The source Samastipur polygon has a ring self-intersection. It is **not repaired**: its ring is converted to linework and exposed as `LineString` with `render_mode=OUTLINE_ONLY`. The map must not fill this geometry. The original Shapefile archive is not modified.

The reproducible converter writes a deterministic gzip GeoJSON file plus a base64-text `.b64` sidecar. The API reads the sidecar, decodes and decompresses it, and returns normal GeoJSON. The committed validation report records SHA-256 hashes for both representations. The output is not survey-grade or a replacement for detailed cadastral/administrative boundary data. The metadata package does not establish a formal release number or positional-accuracy specification.

## API and use restrictions

The read-only endpoint `GET /api/v1/location/bihar/district-boundaries` serves this GeoJSON to the Admin Mapbox command map from the `.geojson.gz.b64` runtime asset. It is public reference data and is cached for one day.

**Never use this dataset for:**
- serviceability or point-in-polygon booking checks;
- fare selection, dispatch, driver assignment, or trip eligibility;
- creating, submitting, approving, or activating `geofence_zones`;
- determining legal district jurisdiction.

Operational booking and dispatch continue to rely exclusively on reviewed and approved database `SERVICE_AREA` polygons. The NIC source, NIC overlap report, database, and activation workflow are unchanged by this display overlay.

## Regeneration

Install the optional GIS generation dependency `pyshp>=2.3,<3.0` alongside the backend Shapely and pyproj requirements, then run:

```bash
python scripts/prepare_soi_bihar_admin_display.py \
  --input-zip /path/to/official-soi-bihar-abdb.zip \
  --output backend/data/geofences/bihar/soi_display/bihar_four_districts_display_epsg4326.geojson.gz \
  --write-report backend/data/geofences/bihar/soi_display/validation_report.json
```

The script checks the four LGD codes and Bihar state code, reads the supplied source projection, transforms with `always_xy=True`, preserves the Samastipur invalidity as outline-only linework, records source/output hashes, and never seeds or activates operational areas.
