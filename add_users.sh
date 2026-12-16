#!/usr/bin/env bash
#
# Grow this project's users table toward a target size by pulling real
# users at random from the CSCI 143 homework twitter database.
#
#   usage: ./add_users.sh TARGET_USERS [COMPOSE_FILE]
#
# TARGET_USERS  desired minimum number of rows in users
# COMPOSE_FILE  compose file running the target `db` service
#               (default: docker-compose.yml)
#
# Users are pulled in batches via TABLESAMPLE SYSTEM, so each batch is a
# random slice of the source table rather than a fixed prefix. Existing
# screen_names are left alone (ON CONFLICT DO NOTHING). The script stops
# with an error if a batch adds no new rows, since that means there is
# nothing left in the source worth sampling.
#
# The homework database is only ever read from.

set -euo pipefail

SRC_CONTAINER=${SRC_CONTAINER:-twitter_postgres_indexes-pg_normalized_batch-1}
BATCH_SAMPLE_PERCENT=${BATCH_SAMPLE_PERCENT:-5}

usage() {
    echo "usage: $0 TARGET_USERS [COMPOSE_FILE]" >&2
    exit 2
}

[ $# -ge 1 ] && [ $# -le 2 ] || usage

TARGET_USERS=$1
COMPOSE_FILE=${2:-docker-compose.yml}

case "$TARGET_USERS" in
    ''|*[!0-9]*) usage ;;
esac
[ "$TARGET_USERS" -ge 1 ] || usage

if [ "$(docker inspect -f '{{.State.Running}}' "$SRC_CONTAINER" 2>/dev/null)" != "true" ]; then
    echo "$0: the source container $SRC_CONTAINER is not running" >&2
    exit 1
fi

creds=$(docker compose -f "$COMPOSE_FILE" exec -T db \
        sh -c 'printf "%s %s\n" "$POSTGRES_USER" "$POSTGRES_DB"')

DB_USER=${creds%% *}
DB_NAME=${creds##* }
if [ -z "$DB_USER" ] || [ -z "$DB_NAME" ] || [ "$DB_USER" = "$creds" ]; then
    echo "$0: could not read POSTGRES_USER / POSTGRES_DB from the db service" >&2
    exit 1
fi

# psql against the homework database; never writes to it.
src_psql() {
    docker exec -i "$SRC_CONTAINER" \
        psql -q -v ON_ERROR_STOP=1 -U postgres -d postgres "$@"
}

# psql against this project's database.
tgt_psql() {
    docker compose -f "$COMPOSE_FILE" exec -T db \
        psql -q -v ON_ERROR_STOP=1 -U "$DB_USER" -d "$DB_NAME" "$@"
}

current_count() {
    tgt_psql -tA -c "SELECT count(*) FROM users;"
}

count=$(current_count)
echo "users currently: $count (target: $TARGET_USERS)" >&2

while [ "$count" -lt "$TARGET_USERS" ]; do
    echo "sampling a batch of users from $SRC_CONTAINER ..." >&2

    batch=$(src_psql -c "
        COPY (
            SELECT screen_name, name, COALESCE(created_at, now()) AS created_at
            FROM users TABLESAMPLE SYSTEM (${BATCH_SAMPLE_PERCENT})
            WHERE screen_name IS NOT NULL
        ) TO STDOUT;
    ")

    before=$count
    {
        printf '%s\n' \
            'CREATE TEMP TABLE stage_users (' \
            '    screen_name TEXT, name TEXT, created_at TIMESTAMPTZ);' \
            'COPY stage_users (screen_name, name, created_at) FROM STDIN;'
        printf '%s\n' "$batch"
        printf '%s\n' \
            '\.' \
            'INSERT INTO users (screen_name, name, created_at)' \
            '    SELECT screen_name, name, created_at FROM stage_users' \
            '    ON CONFLICT (screen_name) DO NOTHING;'
    } | tgt_psql

    count=$(current_count)
    echo "users now: $count" >&2

    if [ "$count" -le "$before" ]; then
        echo "$0: a batch added no rows; the source has nothing left to offer" >&2
        exit 1
    fi
done

echo "fixing sequence and analyzing ..." >&2
tgt_psql <<'SQL'
DO $$
BEGIN
    PERFORM setval(pg_get_serial_sequence('users', 'id_users')::regclass,
                   COALESCE((SELECT max(id_users) FROM users), 1),
                   EXISTS (SELECT 1 FROM users));
END
$$;

ANALYZE users;
SQL

echo "users=$(current_count)" >&2
