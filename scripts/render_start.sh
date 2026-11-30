#!/usr/bin/env bash
# Render start command: prepare the database, then run the web server and the camera worker
# in one container. The worker replays the demo videos and posts to the server on localhost.
set -e

python manage.py migrate --noinput
python manage.py seed_demo

# Camera worker in the background; restarted if it ever stops.
(
  while true; do
    python manage.py run_cameras --url "http://127.0.0.1:${PORT}" || true
    echo "Camera worker stopped; restarting in 5 s"
    sleep 5
  done
) &

exec daphne --proxy-headers -b 0.0.0.0 -p "${PORT}" config.asgi:application
