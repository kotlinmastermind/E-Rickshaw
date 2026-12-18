# Bihar all-district subdistrict display reference

This directory contains **all 534 Bihar subdistrict boundary features across all 38 districts** from the checksum-pinned Survey of India ABDB subdistrict layer. It is a read-only cartographic reference for the Vaisentra Admin Map only.

## Coverage

| District | District LGD | Subdistrict features |
|---|---:|---:|
| Pashchim Champaran | 203 | 18 |
| Purba Champaran | 204 | 27 |
| Sheohar | 205 | 5 |
| Sitamarhi | 206 | 17 |
| Madhubani | 207 | 21 |
| Supaul | 208 | 11 |
| Araria | 209 | 9 |
| Kishanganj | 210 | 7 |
| Purnia | 211 | 14 |
| Katihar | 212 | 16 |
| Madhepura | 213 | 13 |
| Saharsa | 214 | 10 |
| Darbhanga | 215 | 18 |
| Muzaffarpur | 216 | 16 |
| Gopalganj | 217 | 14 |
| Siwan | 218 | 19 |
| Saran | 219 | 20 |
| Vaishali | 220 | 16 |
| Samastipur | 221 | 20 |
| Begusarai | 222 | 18 |
| Khagaria | 223 | 7 |
| Bhagalpur | 224 | 16 |
| Banka | 225 | 11 |
| Munger | 226 | 9 |
| Lakhisarai | 227 | 7 |
| Sheikhpura | 228 | 6 |
| Nalanda | 229 | 20 |
| Patna | 230 | 23 |
| Bhojpur | 231 | 14 |
| Buxar | 232 | 11 |
| Kaimur (Bhabua) | 233 | 11 |
| Rohtas | 234 | 19 |
| Aurangabad | 235 | 11 |
| Gaya | 236 | 24 |
| Nawada | 237 | 14 |
| Jamui | 238 | 10 |
| Jehanabad | 239 | 7 |
| Arwal | 240 | 5 |
| **Total** | **38 districts** | **534** |

All Bihar source records with state LGD `10` are included. Subdistrict LGD values are retained as five-character strings, including leading zeroes. The source has 534 records distributed across 38 parent districts.

## Geometry validation

Validation was performed against the matching Survey of India parent District_Boundary and Subdistrict_Boundary layers in the source projected CRS (LCC_WGS84, metres), before reprojection:

- All 534 source geometries are valid Polygon or MultiPolygon features.
- All 534 features are fully covered by their matching parent district geometry.
- There are zero positive-area overlaps between subdistrict polygons in every district.
- For each of the 38 districts, the union of its subdistricts exactly matches the parent district (symmetric-difference area: 0 m²).
- 479 features are Polygon and 55 are MultiPolygon; holes and multipart components are retained.
- All 534 source `SUBDIS_TYP` values are blank. No feature is inferred or relabelled as a Block, Taluk, or another administrative type.
- Only coordinate reprojection to EPSG:4326 is applied. No geometry repair, simplification, clipping, snapping, or ring removal is performed.

The committed 1:1,000,000 ABDB dataset is a planning/cartographic reference. It is not street-level, cadastral, survey-grade, or a legal determination of administrative jurisdiction.

## Provenance

- Authority: Survey of India.
- Official archive: `State_District_Subdistrict_PAN INDIA.rar`.
- Official download: <https://surveyofindia.gov.in/documents/State_District_Subdistrict_PAN%20INDIA.rar>
- Archive size: 202,548,037 bytes.
- Official server Last-Modified: 2026-11-30 08:03:16 UTC.
- Archive SHA-256: `1712d555e8dfcc6fc976deaecf3754a41b46171d14a2fba1368e197110ee9bf3`.
- The complete official download SHA-256 matches the user-provided archive.
- Source workspace: `ABDB_CORR_2025 / UPDATED_STATE_DISTRICT_SUBDIST_2025_WITH_LGD`.
- Source projection: custom Lambert Conformal Conic WGS84 (`LCC_WGS84`).
- Target projection: EPSG:4326, longitude/latitude order.

## API and Admin Map

Public read-only endpoint:

`GET /api/v1/location/bihar/subdistrict-boundaries`

The endpoint joins seven ordered raw-binary chunks of the deterministic gzip stream, decompresses it and validates the full 38-district / 534-feature LGD identity contract before returning GeoJSON. The chunks avoid Base64 text expansion and are individually bounded to 1,000,000 bytes. Responses include:

- `X-Geo-Reference-Only: true`
- `X-Operational-Use-Allowed: false`

The Admin Map fetches the complete layer only after reaching zoom 7, so it does not add the approximately 16 MB uncompressed GeoJSON payload to the initial Bihar-wide fleet-map load. Boundary strokes render at zoom 7 and above; labels start at zoom 9.5. The application gzip middleware compresses sufficiently large responses for transport.

## Operational restrictions

This dataset must never be used for:

- pickup/drop eligibility, serviceability, or point-in-polygon booking checks;
- fare, surge, dispatch, driver assignment, ride distance, or booking decisions;
- creating, submitting, approving, or activating `geofence_zones`;
- operating-city mapping, legal district jurisdiction, or legal subdistrict classification; or
- automatic driver service-area assignment.

Operational serviceability remains exclusively database-owned and controlled by the separate audited `SERVICE_AREA` lifecycle:

`DRAFT -> IN_REVIEW -> APPROVED -> ACTIVE`

No production geofence rows, operating-city mappings, fare rules, or driver assignments are modified by this display layer. All 38 district and 534 subdistrict boundaries are map references only.

## Regeneration

Extract `District_Boundary.*` and `Subdistrict_Boundary.*` from the pinned RAR into one directory, then install the API runtime and optional GIS-generation dependencies with pip install -r backend/requirements.txt -r scripts/requirements-gis.txt. Run:

```bash
python scripts/prepare_soi_bihar_subdistrict_admin_display.py \
  --input-dir "/path/to/extracted/State_District_Subdistrict_PAN INDIA" \
  --source-archive "/path/to/State_District_Subdistrict_PAN INDIA.rar" \
  --output backend/data/geofences/bihar/soi_subdistrict_display/bihar_534_subdistricts_display_epsg4326.geojson.gz \
  --write-report backend/data/geofences/bihar/soi_subdistrict_display/validation_report.json
```

The generator pins the complete archive SHA-256, requires all 38 district LGD identities and all 534 five-character subdistrict LGD codes, checks each geometry for validity, parent containment, overlap and exact parent coverage, and emits deterministic gzip GeoJSON as ordered raw-binary chunks, each no larger than 1,000,000 bytes. The API joins bytes directly without Base64 encoding or text decoding. Source `SUBDIS_TYP` must remain blank for all selected features; any nonblank value stops generation for review. It does not seed or activate operational areas.
