# Bihar all-district display reference

This directory contains a **display-only cartographic derivative** of the
Survey of India district-boundary layer from the supplied source archive. It
contains all 38 Bihar district references and is separate from the NIC Bihar
source asset and its operational-topology validation report.

## Coverage

- 38 unique Bihar district LGD codes: 203–240.
- 37 valid source polygon/multipolygon features.
- Samastipur (LGD 221): the supplied source polygon has a ring self-intersection.
  The compressed source asset preserves its simplified ring as linework. The
  read-only API promotes it to a display polygon only after closed-ring,
  simplicity, polygon-validity and unchanged-boundary checks pass.
- The rendered feature remains explicitly display-only; it is not an approved
  operational geofence or a source of booking/serviceability, fare, dispatch,
  driver or geofence-activation decisions.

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
invalid Samastipur source polygon is **not repaired or mutated** in the
reproducible source asset: its simplified ring is retained as a `LineString`.

At request time, the read-only API promotes that line to a display `Polygon`
only when all checks pass: it is a closed ring, it is simple (has no
self-intersection), the constructed polygon is valid and has positive area,
and its boundary is exactly equal to the stored linework. If any check fails,
the API leaves Samastipur as outline-only linework. The current 1,000-metre
simplified ring passes these checks, so the Admin Map fills Samastipur without
moving or inventing boundary coordinates. The original source validity reason
is retained in feature metadata.

The reproducible generator writes one deterministic binary gzip GeoJSON asset. The API reads that asset directly, applies the guarded display promotion, and returns normal GeoJSON without Base64 decoding. The validation report records SHA-256 hashes for
the raw source representations and requires all 38 LGD identities. The Admin
Map validates the 38-feature contract and fits the full Bihar extent only
when live fleet markers have not already claimed the map camera.

## API and use restrictions

The read-only endpoint
`GET /api/v1/location/bihar/district-boundaries` serves GeoJSON to the Admin Mapbox command map from the binary .geojson.gz runtime asset. It is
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

Install the API runtime and optional GIS-generation dependencies with pip install -r backend/requirements.txt -r scripts/requirements-gis.txt, then run:

```bash
python scripts/prepare_soi_bihar_admin_display.py \
  --input-zip /path/to/supplied-soi-bihar-abdb.zip \
  --output backend/data/geofences/bihar/soi_display/bihar_38_districts_display_epsg4326.geojson.gz \
  --write-report backend/data/geofences/bihar/soi_display/validation_report.json
```

The generator pins the uploaded source archive SHA-256, validates all 38 LGD
codes and Bihar state code 10, requires source invalidity to remain limited to
Samastipur (221), reads the source projection, transforms with
always_xy=True, writes one binary gzip runtime file, and never seeds or activates operational areas.
