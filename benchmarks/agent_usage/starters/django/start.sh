#!/bin/sh
# Start the app the way the graders do: a fresh database with the fixture
# data, served on 0.0.0.0:${PORT:-8000}.
#
# Set DJANGO_DB_PATH to keep the database somewhere other than db.sqlite3.
set -eu
cd "$(dirname "$0")"

db="${DJANGO_DB_PATH:-db.sqlite3}"
rm -f "$db"
python manage.py migrate --noinput
python manage.py loaddata fixtures/base.json
# --noreload: one process, so stopping this script stops the server.
exec python manage.py runserver "0.0.0.0:${PORT:-8000}" --noreload
