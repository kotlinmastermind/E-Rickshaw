#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PHOTON_DIR="${ROOT}/photon"
mkdir -p "${PHOTON_DIR}"

PHOTON_VERSION="${PHOTON_VERSION:-1.3.0}"
PHOTON_JAR="${PHOTON_DIR}/photon.jar"
PHOTON_DB_FILENAME="${PHOTON_DB_FILENAME:-photon-db-india-1.0-latest.tar.bz2}"
PHOTON_DB="${PHOTON_DIR}/${PHOTON_DB_FILENAME}"
PHOTON_DB_URL="${PHOTON_DB_URL:-https://download1.graphhopper.com/public/asia/india/${PHOTON_DB_FILENAME}}"
PHOTON_DB_MD5_URL="${PHOTON_DB_MD5_URL:-${PHOTON_DB_URL}.md5}"
PHOTON_JAR_URL="https://github.com/komoot/photon/releases/download/${PHOTON_VERSION}/photon-${PHOTON_VERSION}.jar"

if [[ ! -f "${PHOTON_JAR}" ]]; then
  curl --fail --location --retry 3 "${PHOTON_JAR_URL}" --output "${PHOTON_JAR}.tmp"
  mv "${PHOTON_JAR}.tmp" "${PHOTON_JAR}"
fi

if [[ ! -d "${PHOTON_DIR}/photon_data" ]]; then
  curl --fail --location --retry 3 "${PHOTON_DB_URL}" --output "${PHOTON_DB}"
  curl --fail --location --retry 3 "${PHOTON_DB_MD5_URL}" --output "${PHOTON_DB}.md5"
  (
    cd "${PHOTON_DIR}"
    md5sum --check "$(basename "${PHOTON_DB}").md5"
    tar --extract --bzip2 --file "$(basename "${PHOTON_DB}")"
  )
  rm -f "${PHOTON_DB}" "${PHOTON_DB}.md5"
fi

if [[ ! -d "${PHOTON_DIR}/photon_data" ]]; then
  echo "Photon data archive did not create ${PHOTON_DIR}/photon_data." >&2
  echo "Inspect the archive layout and configure PHOTON_DB_URL/PHOTON_DB_FILENAME for the current India extract." >&2
  exit 1
fi

echo "Photon JAR and India data are ready in ${PHOTON_DIR}."
echo "Run: docker compose -f ${ROOT}/docker-compose.yml up -d photon"
