#!/bin/sh
set -e
# Railway allows one volume per service, mounted at /app/data and root-owned.
# Hand it to the runtime user and keep the Claude CLI login on it too.
mkdir -p /app/data/claude-home
chown -R sellbird:sellbird /app/data
rm -rf /home/sellbird/.claude
ln -s /app/data/claude-home /home/sellbird/.claude
chown -h sellbird:sellbird /home/sellbird/.claude
export SELLBIRD_ALLOW_REMOTE=1
# Allow the Railway public domain (and a custom one if set).
export SELLBIRD_ALLOWED_HOSTS="${SELLBIRD_ALLOWED_HOSTS:-${RAILWAY_PUBLIC_DOMAIN:-}}"
exec runuser -u sellbird -- env PATH="$PATH" python -m sellbird dashboard --host 0.0.0.0 --port "${PORT:-5555}"
