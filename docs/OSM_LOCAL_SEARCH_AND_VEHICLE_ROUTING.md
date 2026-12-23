# OpenStreetMap local search and vehicle-aware routing

## What this adds

- India-wide place search blends the curated Verified Places database, Mapbox Geocoding v5, and an optional self-hosted Photon geocoder.
- Search preserves Devanagari text, ranks exact names above spelling variants, retains close-by shops with different coordinates, and expands common local terms such as Chowk/Chauk/Chok, Bazaar/Bazar, Gali/Gully, Mohalla, Mandir, Masjid, and Dukan.
- Route preview, fare comparison, booking route persistence, and Driver App rerouting resolve the same vehicle category into one of three OSM routing profiles.
- A vehicle route is rejected when the configured OSM router cannot provide a route for that vehicle. The system does not replace a two-wheeler/E-rickshaw route with a car route or draw a straight-line shortcut.
- OpenStreetMap attribution is returned with OSM route results.

- Customer Android, Driver Android, and Admin fleet maps render OSM road names from the OpenMapTiles `transportation_name` layer. Major roads appear at city zoom; local/minor/service/track/path labels are delayed until close zoom to reduce label collisions.
- Named suburb, quarter, neighbourhood, borough, hamlet, village, and isolated-dwelling features are rendered from the OpenMapTiles `place` layer. Named POIs are shown only at close street zoom (z16+) so mapped chowks, landmarks, markets, and local reference points can appear without crowding city views. Explicitly mapped motorway junction names are also rendered when present.
- Label text prefers `name:nonlatin`, then `name`, `name:latin`, and finally `ref`, so local-script names can be displayed when they exist in the tile attributes. Labels use collision avoidance and a halo for legibility.

## Do I need an OpenStreetMap account?

No. Reading and using OpenStreetMap data does not require an OSM user account. The map data is available under the Open Database License (ODbL); the application must display the required attribution and comply with applicable ODbL obligations. See the [OpenStreetMap copyright page](https://www.openstreetmap.org/copyright).

A separate account or API key is only needed if the selected managed hosting provider requires one. This implementation does not depend on the public Photon, Nominatim, or OSRM demo servers for production traffic.

## Services to host

The reference Compose file in `infra/osm/docker-compose.yml` provisions:

1. **Valhalla** using OpenStreetMap India road graph data from Geofabrik.
2. **Photon 1.3.0** using the compatible 1.x India database extract supplied by GraphHopper.
3. **Planetiler + Martin 1.13.0** to generate and serve OSM vector tiles. Customer and Driver Android maps plus the Admin fleet map draw the OpenMapTiles transportation source layer.

Run infra/osm/build-vector-tiles.sh to create tiles/india.mbtiles, then run infra/osm/bootstrap-photon.sh to download the Photon JAR and India database extract. As of 18 December 2026, the India 1.x dump is 613.3 MB and was updated on 15 December 2026. GraphHopper publishes refreshed regional extracts periodically; use the latest India 1.x dump matching Photon 1.x. The bootstrap script supports PHOTON_DB_URL, PHOTON_DB_FILENAME, and PHOTON_VERSION overrides because upstream file names and dump revisions can change. See the Photon download index at https://download1.graphhopper.com/public/ and the Asia/India regional listing at https://download1.graphhopper.com/public/asia/index.html.

The pinned Valhalla image downloads and builds its routing tiles from the Geofabrik India PBF on first startup (use_tiles_ignore_pbf=False). Planetiler creates tiles/india.mbtiles; Martin 1.13.0 serves that file as the india tile source. These are substantial import jobs requiring persistent SSD storage, adequate RAM and CPU, and scheduled data refreshes. Do not place these services on the current Render free backend instance. Use a dedicated persistent VM/container host or a managed routing provider with vehicle costing support.

The Photon database dump for the 1.x line supports English and the local language (plus German and French); it does not include full geometries or structured-search features. The dump version must match the Photon major release. See the [Photon installation guide](https://github.com/komoot/photon#installation).

## Backend environment variables

Keep the existing Mapbox public token configured for the current Mapbox basemap/style. OpenStreetMap does not replace that basemap in this integration. Configure the application server to reach Photon and Valhalla over a private network or authenticated private ingress. Customer/Driver Android apps and the Admin fleet map fetch Martin tiles over a public HTTPS URL:

| Variable | Example | Purpose |
|---|---|---|
| `VALHALLA_BASE_URL` | `http://valhalla:8002` | Vehicle-aware OSM route endpoint |
| `VALHALLA_API_KEY` | empty for private local network | Optional bearer token for a secured routing gateway |
| `OSM_PHOTON_API_URL` | `http://photon:2322` | India OSM place search endpoint |
| `OSM_PHOTON_API_KEY` | empty for private local network | Optional bearer token for a secured geocoding gateway |
| `OSM_VECTOR_TILE_TEMPLATE` | `https://tiles.example.com/india/{z}/{x}/{y}` | Public HTTPS tile URL for Android and Admin map overlays |

Do not expose Valhalla or Photon directly to the public internet without authentication, request limits, and an ingress policy. The Compose network is not published to host ports; its containers can make outbound requests to fetch map data. If the backend remains on Render, it cannot resolve the Compose service names; configure an authenticated private endpoint reachable by Render, or run the backend and OSM services in the same private network. Publish Martin through an HTTPS reverse proxy/CDN with caching and rate limits; set OSM_VECTOR_TILE_TEMPLATE to that public tile URL. The API returns this template to Android clients and the Admin map. All three map surfaces draw the OpenMapTiles transportation layer below road labels.

## Vehicle profiles and limitations

- **Car:** Valhalla `auto` costing with a conservative default compact-car size (width 1.9 m, height 2.0 m, length 4.5 m, weight 2.0 t). These are configurable engineering defaults, not the exact dimensions of every registered car.
- **Two-wheeler:** Valhalla motorcycle costing (currently marked beta upstream). The adapter does not send the unsupported motor_scooter top_speed option to this profile.
- **E-rickshaw:** Valhalla `motor_scooter` costing with a 35 km/h top-speed cap. Valhalla has no native e-rickshaw costing model, so this is the nearest built-in powered two/three-wheeler profile, not a perfect physical simulation.

Access/width restrictions depend on the OSM tags actually present for each road. Missing or incomplete tags and unmapped alleys cannot be inferred by the router. Before unrestricted launch, validate representative streets in Patna/Hajipur on the ground and enrich verified access data where necessary. A route returned by the router is not a legal or physical survey of a street.

Photon and Valhalla databases need regular data refreshes. Use atomic database/tile replacement with a rollback copy; do not update their live data directories in place.
