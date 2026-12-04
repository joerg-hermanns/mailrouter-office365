#!/bin/sh
# Starts as root, prepares /data and then switches to the unprivileged user "mailrouter".
set -e
if [ "$(id -u)" = "0" ]; then
  mkdir -p /data
  if [ ! -f /data/config.yaml ]; then
    echo "No /data/config.yaml found – creating one from the template (please adjust 'mailboxes')."
    cp /app/defaults/config.example.yaml /data/config.yaml
  fi
  chown -R mailrouter:mailrouter /data
  exec setpriv --reuid=mailrouter --regid=mailrouter --init-groups "$@"
fi
exec "$@"
