# Operational geofence geometry contract

The operational geofence API accepts either the existing legacy coordinate ring or a GeoJSON geometry object.

## Accepted input

Legacy input remains supported for existing Android/Admin clients:

\`\`\`json
[
  {"lat": 25.0, "lng": 85.0},
  {"lat": 25.0, "lng": 85.2},
  {"lat": 25.2, "lng": 85.2},
  {"lat": 25.2, "lng": 85.0}
]
\`\`\`

New multi-part district/subdistrict candidates should use a GeoJSON \`Polygon\` or \`MultiPolygon\` geometry, including every interior ring:

\`\`\`json
{
  "type": "Polygon",
  "coordinates": [
    [
      [85.0, 25.0],
      [86.0, 25.0],
      [86.0, 26.0],
      [85.0, 26.0],
      [85.0, 25.0]
    ],
    [
      [85.4, 25.4],
      [85.6, 25.4],
      [85.6, 25.6],
      [85.4, 25.6],
      [85.4, 25.4]
    ]
  ]
}
\`\`\`

GeoJSON positions are always \`[longitude, latitude]\`. A \`MultiPolygon\` contains one or more Polygon coordinate arrays. Each polygon has an exterior ring followed by zero or more interior rings (holes).

## Validation and runtime behavior

- Rings must be explicitly closed and contain at least three distinct vertices.
- The 10,000-vertex cap includes closure positions, all exterior rings, and all interior rings across every MultiPolygon part.
- Coordinates must be finite and within WGS84 longitude/latitude ranges.
- Self-intersecting polygons, invalid holes, overlapping MultiPolygon components, empty geometries, and unsupported geometry types are rejected. The API never repairs or silently snaps candidate geometry.
- Point-in-geometry tests preserve holes and disconnected components. A point in a hole or in the gap between MultiPolygon parts is outside service coverage.
- Positive-area overlaps are blocked; shared edges alone remain permissible.
- The Admin Map renders the complete Polygon/MultiPolygon geometry, including holes.
- \`SERVICE_AREA\` creation through the older Location API also creates a DRAFT and enters the same audited approval lifecycle. It cannot directly create an active operational area.

Existing legacy coordinate arrays remain supported. No operational data is created by enabling this geometry contract. Candidate boundary quality, source provenance, independent approval, applicable tariffs, and real booking/dispatch testing remain separate go-live gates.

## Source-data cautions

Survey of India 1:1,000,000-scale district/subdistrict products may be useful for statewide planning and initial locality partitioning. They are not, by themselves, evidence of street-level positional accuracy or legal/survey-grade jurisdiction. Preserve source provenance and all rings. Do not convert a source candidate into an active SERVICE_AREA until the source/version, topology, local operational suitability, and independent Admin approval have been verified.
