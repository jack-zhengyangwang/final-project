# CSCI 143 Final Project

![build](https://github.com/jack-zhengyangwang/final-project/actions/workflows/build.yml/badge.svg)

A Twitter clone built with Flask, PostgreSQL, and nginx. nginx is the reverse
proxy that also serves static and media files, Gunicorn is the application
server, and PostgreSQL is the database. Every service runs in its own Docker
container, coordinated with Docker Compose, with separate development (Flask
dev server with live reload) and production (Gunicorn behind nginx, multi-stage
image, non-root user) configurations.

## Build Instructions

After cloning the repo, create three `.env` files in the project root. They are
listed in `.gitignore` and are never committed.

`.env.prod.db` holds the database credentials:

```
POSTGRES_USER={your username}
POSTGRES_PASSWORD={your password}
POSTGRES_DB={your db name}
```

`.env.prod`:

```
FLASK_APP=project/__init__.py
FLASK_DEBUG=0
DATABASE_URL=postgresql://{your username}:{your password}@db:5432/{your db name}
SECRET_KEY={a random secret}
SQL_HOST=db
SQL_PORT=5432
DATABASE=postgres
APP_FOLDER=/home/app/web
```

`.env.dev`:

```
FLASK_APP=project/__init__.py
FLASK_DEBUG=1
DATABASE_URL=postgresql://hello_flask:hello_flask@db:5432/hello_flask_dev
SECRET_KEY=dev
SQL_HOST=db
SQL_PORT=5432
DATABASE=postgres
APP_FOLDER=/usr/src/app
```

The dev database credentials must match the `db` service in
`docker-compose.yml`.

### Production

```
$ docker compose -f docker-compose.prod.yml up -d --build
```

The schema in `services/postgres/schema.sql` loads automatically the first
time the `db` volume is created.

### Development

```
$ docker compose up -d --build
```

To load test data, run `./load_data.sh NUM_TWEETS`; see the comments at the
top of the script.

### Using the app

The app runs at `http://localhost:1147`.

- `/` lists the most recent messages
- `/login`, `/logout`, `/create_account` manage accounts
- `/create_message` posts a new message when logged in

To shut the containers down and delete the volumes, run:

```
$ docker compose down -v
```

Add `-f docker-compose.prod.yml` to shut down the production stack.
