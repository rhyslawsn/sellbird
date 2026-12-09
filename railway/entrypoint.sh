#!/bin/sh
set -e
# Railway volumes mount root-owned; hand them to the runtime user.
mkdir -p /app/data /home/sellbird/.claude
chown -R sellbird:sellbird /app/data /home/sellbird/.claude
export SELLBIRD_ALLOW_REMOTE=1
# Allow the Railway public domain (and a custom one if set).
export SELLBIRD_ALLOWED_HOSTS="${SELLBIRD_ALLOWED_HOSTS:-${RAILWAY_PUBLIC_DOMAIN:-}}"
exec runuser -u sellbird -- env PATH="$PATH" python -m sellbird dashboard --host 0.0.0.0 --port "${PORT:-5555}"
