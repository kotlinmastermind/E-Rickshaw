# Bihar all-district display reference

This directory contains a **display-only cartographic derivative** of the
Survey of India district-boundary layer from the supplied source archive. It
contains all 38 Bihar district references and is separate from the NIC Bihar
source asset and its operational-topology validation report.

## Coverage

- 38 unique Bihar district LGD codes: 203–240.
- 37 valid source polygon/multipolygon features.
- Samastipur (LGD 221): the supplied source polygon has a ring self-intersection.
  Its rings are exposed as outline-only linework; the map must not fill it.
- The asset contains no booking/serviceability, fare, dispatch, driver or
  geofence activation logic.

## Provenance

- Authority recorded in the supplied archive metadata: Survey of India.
- Uploaded source archive SHA-256:
  `99503bdcc394bf19a123ab5d6d423a1d6411c8a7b6fc47496aa954eb4703c5d9`
- Source layer: `BIHAR_DISTRICT_BDY`.
- Source CRS: custom Lambert Conformal Conic WGS84 (`LCC_WGS84`), read from
  the supplied `.prj`.
- Output CRS: EPSG:4326, longitude/latitude order.
- Metadata workspace: `ABDB_CORR_2025 / UPDATED_STATE_DISTRICT_SUBDIST_2025_WITH_LGD`.
- Source sync/modified date recorded in metadata: 2025-10-16.
- Metadata creation date recorded in metadata: 2025-12-12.

The archive metadata identifies Survey of India and the workspace above, but
does not establish a formal publication/revision number or positional-accuracy
specification. This map layer is not survey-grade or a replacement for detailed
cadastral/administrative boundary data.

## Geometry handling

Valid district geometries are simplified by 1,000 metres in the source projected
CRS for 1:1M-scale admin-map display and then transformed to EPSG:4326. The
invalid Samastipur source polygon is **not repaired**: all exterior/interior
rings are converted to linework, simplified, and exposed as `LineString` or
`MultiLineString` with `render_mode=OUTLINE_ONLY`. No source shapefile
geometry is mutated.

The reproducible generator writes deterministic gzip GeoJSON plus a base64
text sidecar. The API reads the sidecar, decodes/decompresses it, and returns
normal GeoJSON. The validation report records SHA-256 hashes for both
representations and requires all 38 LGD identities. The Admin Map validates the
38-feature contract and fits the full Bihar extent only when live fleet markers
have not already claimed the map camera.

## API and use restrictions

The read-only endpoint
`GET /api/v1/location/bihar/district-boundaries` serves the GeoJSON to the
Admin Mapbox command map from the `.geojson.gz.b64` runtime asset. It is
public reference data and is cached for one day. The response includes
`X-Geo-Reference-Only: true` and `X-Operational-Use-Allowed: false`.

**Never use this dataset for:**

- serviceability or point-in-polygon booking checks;
- fare selection, dispatch, driver assignment, or trip eligibility;
- creating, submitting, approving, or activating `geofence_zones`;
- determining legal district jurisdiction.

Operational booking and dispatch continue to rely exclusively on reviewed and
approved database `SERVICE_AREA` polygons. The NIC source, NIC overlap report,
database, and activation workflow are unchanged by this display overlay.

## Regeneration

Install the optional GIS generation dependency `pyshp>=2.3,<3.0` alongside
the backend Shapely and pyproj requirements, then run:

```bash
python scripts/prepare_soi_bihar_admin_display.py \
  --input-zip /path/to/supplied-soi-bihar-abdb.zip \
  --output backend/data/geofences/bihar/soi_display/bihar_38_districts_display_epsg4326.geojson.gz \
  --write-report backend/data/geofences/bihar/soi_display/validation_report.json
```

The generator pins the uploaded source archive SHA-256, validates all 38 LGD
codes and Bihar state code 10, requires source invalidity to remain limited to
Samastipur (221), reads the source projection, transforms with
`always_xy=True`, and never seeds or activates operational areas.
