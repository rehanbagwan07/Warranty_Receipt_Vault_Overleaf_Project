#!/bin/sh
set -e
flask --app run db upgrade
flask --app run seed-admin
exec gunicorn -w 3 -b 0.0.0.0:8000 --access-logfile - --error-logfile - "run:app"
