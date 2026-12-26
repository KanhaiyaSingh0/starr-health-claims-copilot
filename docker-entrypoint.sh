#!/bin/sh
set -eu
umask 077
mkdir -p /var/lib/starr/uploads /var/lib/starr/policies
if [ "$(id -u)" -eq 0 ]; then
  chown app:app /var/lib/starr /var/lib/starr/uploads /var/lib/starr/policies
  exec gosu app:app "$@"
fi
exec "$@"
