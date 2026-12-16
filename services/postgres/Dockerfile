FROM postgres:13

# The rum extension is not part of the official image, so build it from
# source against the image's own headers.
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        build-essential \
        postgresql-server-dev-13 \
        systemtap-sdt-dev; \
    git clone --depth 1 https://github.com/postgrespro/rum /tmp/rum; \
    make -C /tmp/rum USE_PGXS=1 PG_CONFIG=/usr/lib/postgresql/13/bin/pg_config install; \
    rm -rf /tmp/rum; \
    apt-get purge -y --auto-remove build-essential postgresql-server-dev-13 git systemtap-sdt-dev; \
    rm -rf /var/lib/apt/lists/*

# Load the schema when the data directory is initialized.
COPY schema.sql /docker-entrypoint-initdb.d/10-schema.sql
