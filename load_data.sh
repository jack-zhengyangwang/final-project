#!/usr/bin/env bash
#
# Fill this project's database from the CSCI 143 homework twitter database.
#
#   usage: ./load_data.sh NUM_TWEETS [COMPOSE_FILE]
#
# NUM_TWEETS    number of tweets to load, newest first
# COMPOSE_FILE  compose file running the target `db` service
#               (default: docker-compose.yml)
#
# The homework database is only ever read from. The user and database to
# load into come from POSTGRES_USER / POSTGRES_DB inside the db service,
# so the script works for the dev and the production stack alike.
#
# Running the script twice with the same arguments changes nothing.

set -euo pipefail

SRC_CONTAINER=${SRC_CONTAINER:-twitter_postgres_indexes-pg_normalized_batch-1}

usage() {
    echo "usage: $0 NUM_TWEETS [COMPOSE_FILE]" >&2
    exit 2
}

[ $# -ge 1 ] && [ $# -le 2 ] || usage

NUM_TWEETS=$1
COMPOSE_FILE=${2:-docker-compose.yml}

case "$NUM_TWEETS" in
    ''|*[!0-9]*) usage ;;
esac
[ "$NUM_TWEETS" -ge 1 ] || usage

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

LOAD_TMP=$(mktemp -d)

# The FTS and trigram indexes slow down the bulk load, and are therefore
# dropped before loading and recreated afterwards, exactly as in
# schema.sql. This happens on every exit, including failure, so the
# indexes are never left missing.
recreate_indexes() {
    echo "recreating indexes ..." >&2
    tgt_psql <<'SQL'
SET maintenance_work_mem = '1GB';
CREATE INDEX IF NOT EXISTS tweets_fts_rum_idx ON tweets USING rum (fts rum_tsvector_ops);
CREATE INDEX IF NOT EXISTS words_word_trgm_idx ON words USING gin (word gin_trgm_ops);
SQL
}

trap 'recreate_indexes; rm -rf "$LOAD_TMP"' EXIT

echo "dropping indexes for faster load ..." >&2
tgt_psql -c "DROP INDEX IF EXISTS tweets_fts_rum_idx;"
tgt_psql -c "DROP INDEX IF EXISTS words_word_trgm_idx;"

# ---------------------------------------------------------------- selection
#
# chosen  the NUM_TWEETS newest tweets that have text and an author.
# auth    the authors of those tweets. A screen_name can be held by several
#         source users, so each screen_name is collapsed onto its smallest
#         id_users and every chosen tweet is rewritten to point at that
#         canonical user. Authors with no screen_name are skipped.

CHOSEN_AUTH=$(cat <<SQL
chosen AS (
    SELECT id_tweets, id_users, text, created_at
    FROM (
        SELECT DISTINCT ON (id_tweets)
               id_tweets, id_users, text, created_at
        FROM tweets
        WHERE text IS NOT NULL
          AND id_users IS NOT NULL
        ORDER BY id_tweets DESC
    ) t
    ORDER BY id_tweets DESC
    LIMIT ${NUM_TWEETS}
),
auth AS (
    SELECT id_users,
           min(id_users) OVER (PARTITION BY screen_name) AS canon_id
    FROM (
        SELECT id_users, min(screen_name) AS screen_name
        FROM users
        WHERE id_users IN (SELECT id_users FROM chosen)
          AND screen_name IS NOT NULL
        GROUP BY id_users
    ) u
)
SQL
)

# need  how many more users are needed so that users ends up with at least
#       half as many rows as tweets.
# pad   those users, taken from the rest of the source users table and
#       skipping screen_names that are already spoken for.

USERS_SQL=$(cat <<SQL
COPY (
WITH ${CHOSEN_AUTH},
canon AS (
    SELECT u.id_users, u.screen_name, u.name,
           COALESCE(u.created_at, now()) AS created_at
    FROM (
        SELECT id_users, min(screen_name) AS screen_name,
               min(name) AS name, min(created_at) AS created_at
        FROM users
        WHERE id_users IN (SELECT canon_id FROM auth)
        GROUP BY id_users
    ) u
),
tweets_out AS (
    SELECT c.id_tweets, a.canon_id AS id_users, c.text,
           COALESCE(c.created_at, now()) AS created_at
    FROM chosen c
    JOIN auth a ON a.id_users = c.id_users
),
need AS (
    SELECT GREATEST(
               0,
               ((SELECT count(*) FROM tweets_out) + 1) / 2
                   - (SELECT count(*) FROM canon)
           ) AS deficit
),
pad AS (
    SELECT u.id_users, u.screen_name, u.name,
           COALESCE(u.created_at, now()) AS created_at
    FROM users u
    WHERE u.screen_name IS NOT NULL
      AND NOT EXISTS (
              SELECT 1 FROM canon c
              WHERE c.screen_name = u.screen_name
          )
    -- source users can repeat screen_names among themselves, so pull
    -- three times as many candidates as the deficit requires.
    LIMIT (SELECT deficit FROM need) * 3
)
SELECT id_users, screen_name, name, created_at FROM canon
UNION ALL
SELECT id_users, screen_name, name, created_at FROM pad
) TO STDOUT;
SQL
)

TWEETS_SQL=$(cat <<SQL
COPY (
WITH ${CHOSEN_AUTH},
tweets_out AS (
    SELECT c.id_tweets, a.canon_id AS id_users, c.text,
           COALESCE(c.created_at, now()) AS created_at
    FROM chosen c
    JOIN auth a ON a.id_users = c.id_users
)
SELECT id_tweets, id_users, text, created_at
FROM tweets_out
ORDER BY id_tweets
) TO STDOUT;
SQL
)

echo "extracting from $SRC_CONTAINER ..." >&2
src_psql -c "$USERS_SQL"  > "$LOAD_TMP/users.tsv"
src_psql -c "$TWEETS_SQL" > "$LOAD_TMP/tweets.tsv"

echo "loading users into $DB_NAME ..." >&2
{
    printf '%s\n' \
        'CREATE TEMP TABLE stage_users (' \
        '    id_users BIGINT, screen_name TEXT, name TEXT, created_at TIMESTAMPTZ);' \
        'COPY stage_users (id_users, screen_name, name, created_at) FROM STDIN;'
    cat "$LOAD_TMP/users.tsv"
    printf '%s\n' \
        '\.' \
        'INSERT INTO users (id_users, screen_name, name, created_at)' \
        '    SELECT id_users, screen_name, name, created_at FROM stage_users' \
        '    ON CONFLICT DO NOTHING;'
} | tgt_psql

echo "loading tweets into $DB_NAME ..." >&2
{
    printf '%s\n' \
        'CREATE TEMP TABLE stage_tweets (' \
        '    id_tweets BIGINT, id_users BIGINT, text TEXT, created_at TIMESTAMPTZ);' \
        'COPY stage_tweets (id_tweets, id_users, text, created_at) FROM STDIN;'
    cat "$LOAD_TMP/tweets.tsv"
    printf '%s\n' \
        '\.' \
        'INSERT INTO tweets (id_tweets, id_users, text, created_at)' \
        '    SELECT s.id_tweets, s.id_users, s.text, s.created_at' \
        '    FROM stage_tweets s' \
        '    JOIN users u ON u.id_users = s.id_users' \
        '    ON CONFLICT DO NOTHING;'
} | tgt_psql

echo "filling words ..." >&2
tgt_psql <<'SQL'
INSERT INTO words (word, tweet_count)
SELECT word, count(*) AS tweet_count
FROM (
    SELECT DISTINCT id_tweets, lower(token) AS word
    FROM (
        SELECT id_tweets,
               regexp_replace(
                   regexp_replace(
                       regexp_replace(text, 'https?://[^[:space:]]+', '', 'g'),
                       '@[A-Za-z0-9_]+', '', 'g'),
                   '[0-9]+', '', 'g') AS cleaned
        FROM tweets
    ) AS t,
    regexp_split_to_table(t.cleaned, '[^A-Za-z]+') AS tokenized(token)
    WHERE token <> ''
      AND char_length(token) >= 3
) AS s
GROUP BY word
HAVING count(*) >= 5
ON CONFLICT (word) DO UPDATE SET tweet_count = EXCLUDED.tweet_count;
SQL

echo "fixing sequences and analyzing ..." >&2
tgt_psql <<'SQL'
DO $$
BEGIN
    PERFORM setval(pg_get_serial_sequence('users', 'id_users')::regclass,
                   COALESCE((SELECT max(id_users) FROM users), 1),
                   EXISTS (SELECT 1 FROM users));
    PERFORM setval(pg_get_serial_sequence('tweets', 'id_tweets')::regclass,
                   COALESCE((SELECT max(id_tweets) FROM tweets), 1),
                   EXISTS (SELECT 1 FROM tweets));
END
$$;

ANALYZE users;
ANALYZE tweets;
ANALYZE words;
SQL

tgt_psql -tA -c "SELECT 'users=' || (SELECT count(*) FROM users)
                      || ' tweets=' || (SELECT count(*) FROM tweets)
                      || ' words=' || (SELECT count(*) FROM words);"

echo "topping up users ..." >&2
"$(dirname "$0")/add_users.sh" "$(( (NUM_TWEETS + 1) / 2 ))" "$COMPOSE_FILE"
