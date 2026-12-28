# Dedicated Render Cron image: pg_dump + pg_restore + an isolated temporary PostgreSQL 18 cluster.
# This worker never runs inside the customer-facing API process.
FROM postgres:18-bookworm

USER root

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv postgresql-contrib-18 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY infra/backup/requirements.txt /app/requirements.txt
RUN python3 -m venv /opt/backup-venv \
    && /opt/backup-venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/backup-venv/bin/pip install --no-cache-dir -r /app/requirements.txt

COPY infra/backup/encryption.py /app/encryption.py
COPY infra/backup/backup_to_r2.py /app/backup_to_r2.py
COPY infra/backup/self_test_restore.py /app/self_test_restore.py

ENV PATH="/opt/backup-venv/bin:/usr/lib/postgresql/18/bin:/usr/bin:/bin" \
    PYTHONUNBUFFERED=1 \
    PGDATA=/tmp/vaisentra-restore-pgdata

# The official image entrypoint is intentionally bypassed. The worker starts/stops
# its own temporary PostgreSQL cluster for a real restore test before publishing.
USER postgres
ENTRYPOINT []
CMD ["python3", "/app/backup_to_r2.py"]
