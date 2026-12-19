#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "${ROOT}/tiles"
docker run --rm \
  -e JAVA_TOOL_OPTIONS="${PLANETILER_JAVA_TOOL_OPTIONS:--Xmx24g}" \
  -v "${ROOT}/tiles:/data" \
  ghcr.io/onthegomap/planetiler:latest \
  --download \
  --area=india \
  --output=/data/india.mbtiles \
  --force
echo "Generated ${ROOT}/tiles/india.mbtiles"
echo "Start Martin: docker compose -f ${ROOT}/docker-compose.yml up -d martin"
echo "Martin URL path: /india/{z}/{x}/{y}"
