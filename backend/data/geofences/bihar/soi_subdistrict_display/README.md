# Bihar 79-subdistrict display reference

This directory contains Survey of India ABDB subdistrict polygons for the four
currently configured Bihar operating-city districts: Patna, Vaishali, Saran and
Samastipur. The GeoJSON is a display-only reference for the Admin Map.

## Coverage and validation

| District | District LGD | Subdistrict features |
|---|---:|---:|
| Saran | 219 | 20 |
| Vaishali | 220 | 16 |
| Samastipur | 221 | 20 |
| Patna | 230 | 23 |
| Total | 4 districts | 79 |

The four selected districts contain exactly 79 unique SUBDIS_LGD records.
All LGD codes remain strings, including leading zeroes.

Validation in the source projected CRS (LCC_WGS84, metres):

- All 79 source geometries are valid Polygon or MultiPolygon features.
- Every geometry is fully contained by its parent district geometry.
- There are zero positive-area overlap pairs within each target district.
- The union of subdistrict polygons exactly matches each parent district
  (symmetric-difference area: 0 m² for all four districts).
- 70 features are Polygon; 9 are MultiPolygon.
- EPSG:4326 reprojection uses longitude/latitude order.
- No simplification, clipping, snapping, ring removal, or geometry repair is
  performed. Interior rings and multipart components are preserved.

The source SUBDIS_TYP field is blank for these 79 Bihar records. This
implementation does not infer or relabel the units as Blocks, Taluks, or
another administrative type. The UI displays source SUB_DIST names and LGD
identifiers only.

## Provenance

- Authority: Survey of India.
- Official archive: State_District_Subdistrict_PAN INDIA.rar.
- Official download:
  https://surveyofindia.gov.in/documents/State_District_Subdistrict_PAN%20INDIA.rar
- Archive size: 202,548,037 bytes.
- Official server Last-Modified: 2026-11-30 08:03:16 UTC.
- SHA-256:
  1712d555e8dfcc6fc976deaecf3754a41b46171d14a2fba1368e197110ee9bf3
- The complete archive downloaded from the official portal has the same SHA-256
  as the user-provided archive.
- Source workspace: ABDB_CORR_2025 /
  UPDATED_STATE_DISTRICT_SUBDIST_2025_WITH_LGD.
- Source projection: custom Lambert Conformal Conic WGS84 (LCC_WGS84).
- Target projection: EPSG:4326.
- Cartographic source scale: 1:1,000,000.

The source provenance and checksum are documented for repeatability, but the
1:1,000,000 product is a planning/cartographic reference. It is not
street-level, cadastral, survey-grade, or a legal determination of jurisdiction.

## API and Admin Map

Public read-only endpoint:
GET /api/v1/location/bihar/subdistrict-boundaries

It serves the GeoJSON from
bihar_79_subdistricts_display_epsg4326.geojson.gz.b64 and returns:

- X-Geo-Reference-Only: true
- X-Operational-Use-Allowed: false

The Admin Map fetches this 79-feature layer only after the map reaches zoom 7,
so it does not add the 1.8 MB GeoJSON payload to the initial Bihar-wide map load.
Lines render at zoom 7 and above, with labels at closer zoom. This overlay does
not replace or populate the 38-district reference layer.

## Operational restrictions

Never use this dataset for:

- booking, pickup/drop eligibility, or point-in-polygon serviceability;
- fare or surge selection, dispatch, driver assignment, or trip distance rules;
- creating, submitting, approving, or activating geofence_zones;
- city/district/subdistrict legal jurisdiction decisions; or
- automatically creating driver service-area assignments.

Operational serviceability remains exclusively database-owned and controlled
by the separate audited SERVICE_AREA lifecycle:
DRAFT -> IN_REVIEW -> APPROVED -> ACTIVE.

No production geofence rows, operating-city mappings, fare rules, or driver
assignments are modified by this display layer.

## Regeneration

Extract District_Boundary.* and Subdistrict_Boundary.* from the pinned RAR
into one directory, then install pyshp>=2.3,<3 (the backend already declares
Shapely and pyproj). Run:

    python scripts/prepare_soi_bihar_subdistrict_admin_display.py \
      --input-dir "/path/to/extracted/State_District_Subdistrict_PAN INDIA" \
      --source-archive "/path/to/State_District_Subdistrict_PAN INDIA.rar" \
      --output backend/data/geofences/bihar/soi_subdistrict_display/bihar_79_subdistricts_display_epsg4326.geojson.gz \
      --write-report backend/data/geofences/bihar/soi_subdistrict_display/validation_report.json

The generator pins the complete source archive SHA-256, verifies the four
parent districts, all 79 expected LGD codes, geometry validity, containment,
overlap and exact parent coverage, and emits deterministic gzip GeoJSON plus
the base64 runtime sidecar. It does not import data into the database.
