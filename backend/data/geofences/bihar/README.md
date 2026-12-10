# Bihar district boundary source data

`bihar_four_districts.geojson` contains the unmodified GeoJSON features for Vaishali, Patna, Samastipur, and Saran districts retrieved on 2026-12-09 from the NIC Bihar GIS ArcGIS service:

- Portal: https://gis.bihar.gov.in/DEPTS/HomeDepartment.aspx
- Service: https://gisserver.bihar.gov.in/arcgis/rest/services/AdministrativrBoundaries/District/MapServer
- Layer: `0` (`District`)
- Query output: GeoJSON, EPSG:4326 (WGS 84)
- Attributes retained: `OBJECTID`, `DISTRICT`, `DIST_CODE`, `ST_CODE`, `STDIST`, `AREA_KM`

The source geometry is retained without simplification or clipping. The file is a provenance asset only; it does not seed or activate any database service area. Before activation, each district polygon must pass the application's topology checks and QA booking/dispatch tests. Any source overlap or geometry correction must be explicitly reviewed and documented rather than silently edited.

## Proposed operating-city mapping

The intended MultiCityOperatingConfig.city_code mapping for the requested service areas is:

- Vaishali district -> HAJIPUR
- Patna district -> PATNA
- Samastipur district -> SAMASTIPUR
- Saran district -> CHAPRA

These are proposed application identifiers, not GIS attributes. Each operating-city record must be registered and active in India Operations before its service-area draft can be submitted. This source asset does not create city records or activate service areas.

## Reproducible validation

The committed `validation_report.json` is generated from the exact source file by:

```bash
python scripts/validate_bihar_district_boundaries.py --write-report
python scripts/validate_bihar_district_boundaries.py --check
```

The validator records the source SHA-256, validates district identity and polygon topology, enforces the 10,000-coordinate activation limit across each polygon’s exterior and all interior rings, and reports exterior, interior, and total vertex counts. It measures pairwise intersection areas on the WGS84 ellipsoid using Shapely and `pyproj.Geod`. CI runs `--check` so a source/report drift or newly introduced overlap fails the backend job. The report is deterministic for the fixed source retrieval date; it does not modify the GeoJSON, resolve overlaps, seed the database, or authorize activation.
