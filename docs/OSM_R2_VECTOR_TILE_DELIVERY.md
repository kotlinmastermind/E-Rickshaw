# OSM vector tile delivery with Cloudflare R2

## Architecture

The app's vector source expects individual XYZ tile responses at:

- QA: \`https://tiles-qa.vaisentratechnologies.in/india/{z}/{x}/{y}\`
- Production: \`https://tiles.vaisentratechnologies.in/india/{z}/{x}/{y}\`

The URL template intentionally has no filename suffix because it matches the existing Android and Admin map source configuration. R2 object keys use the same path.

Cloudflare resources reserved for this purpose:

| Environment | R2 bucket | Custom hostname |
|---|---|---|
| QA | \`vaisentra-osm-vector-tiles-qa\` | \`tiles-qa.vaisentratechnologies.in\` |
| Production | \`vaisentra-osm-vector-tiles\` | \`tiles.vaisentratechnologies.in\` |

These buckets are dedicated to public OpenStreetMap vector tiles. Do not place customer KYC, driver documents, ride media, database backups, or other private content in them. The custom domains are intentionally public read-only delivery endpoints; browser CORS permits GET/HEAD only. Cloudflare terminates TLS with a minimum version of TLS 1.2.

A Cloudflare Cache Rule matches only these two hostnames under \`/india/\`. Successful 2xx tile responses are eligible for edge caching for one day; 3xx/4xx responses are not cached and 5xx responses are not stored. Browser cache TTL is one hour. Each uploaded object also receives \`Cache-Control: public, max-age=3600, s-maxage=86400\`.

## Generate MBTiles

Run \`infra/osm/build-vector-tiles.sh\` on a machine with sufficient CPU, RAM, and persistent SSD space. The current script generates \`infra/osm/tiles/india.mbtiles\` from the India OSM extract. Do not run a full India import on the existing Render free API service.

MBTiles stores rows in TMS order. The publisher converts each TMS row to XYZ before uploading. It opens the source SQLite database read-only and validates that the archive declares \`format=pbf\`.

## Publish to QA first

Create an R2 S3 API token/key with Object Read & Write scoped only to the QA tile bucket. Keep credentials in the build host's protected environment, not in Git, command history, or chat:

- \`R2_ACCOUNT_ID\`
- \`R2_ACCESS_KEY_ID\`
- \`R2_SECRET_ACCESS_KEY\`

Set \`R2_BUCKET\` to \`vaisentra-osm-vector-tiles-qa\`, or pass the bucket explicitly. The publisher refuses all bucket names other than the dedicated QA and Production tile buckets.

First run a dry run. It prints the archive zoom range and tile count without writing or deleting any object:

\`\`\`bash
python infra/osm/publish_mbtiles_to_r2.py --bucket vaisentra-osm-vector-tiles-qa
\`\`\`

For an initial smoke upload, use a small bounded sample:

\`\`\`bash
python infra/osm/publish_mbtiles_to_r2.py --bucket vaisentra-osm-vector-tiles-qa --limit 100 --apply
\`\`\`

After validating sample tile paths and the custom hostname, publish the complete archive to QA:

\`\`\`bash
python infra/osm/publish_mbtiles_to_r2.py --bucket vaisentra-osm-vector-tiles-qa --apply
\`\`\`

The script uploads concurrently with bounded batches and retries. It sets the Mapbox vector-tile content type and adds \`Content-Encoding: gzip\` only when the stored tile bytes have a gzip signature.

## Refresh and prune

A normal full publish overwrites the matching XYZ object keys. It does not remove old keys by default. After a complete replacement archive has uploaded successfully, use \`--prune\` to remove tile keys below \`india/\` that are no longer present in the new MBTiles archive:

\`\`\`bash
python infra/osm/publish_mbtiles_to_r2.py --bucket vaisentra-osm-vector-tiles-qa --apply --prune
\`\`\`

Never use \`--prune\` with \`--limit\`; the script rejects that combination. Pruning runs only after the full upload succeeds and is restricted to the selected tile prefix in the dedicated bucket.

Once QA data, TLS, endpoint responses, and Patna/Hajipur map rendering are verified, publish the approved archive to the Production bucket using a separately scoped Production key. Do not copy QA credentials into Production.

## App configuration and release gate

The backend setting \`OSM_VECTOR_TILE_TEMPLATE\` is environment-specific:

- QA: \`https://tiles-qa.vaisentratechnologies.in/india/{z}/{x}/{y}\`
- Production: \`https://tiles.vaisentratechnologies.in/india/{z}/{x}/{y}\`

Do not set the Render environment variable until the corresponding custom hostname reports active SSL, the complete tile archive has been uploaded, and sample tile requests return successful vector-tile responses. Keep Production unset until QA has passed the real-map review. The current PR that adds road/place/POI label layers does not provision or upload the tile archive.

The publisher is an explicit operator tool; it does not run from the public API, does not expose write routes, and does not mutate the MBTiles source. No R2 credential values belong in this repository.
