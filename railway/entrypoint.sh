#!/bin/sh
set -e

# Railway volumes mount root-owned. One volume per service, at /app/data.
mkdir -p /app/data/claude-home

# Everything Sellbird writes lives in one home folder on the volume: config
# (sellbird.yaml, sellbird.local.yaml), .env keys, prompts/, skills/ (training
# output) and data/ (database, tokens). Without this only data/ survived a deploy.
H=/app/data/home
if [ ! -d "$H" ]; then
  mkdir -p "$H/data"
  # First run on this layout: move what was already in /app/data (database, tokens).
  find /app/data -mindepth 1 -maxdepth 1 ! -name home ! -name claude-home -exec mv {} "$H/data/" \;
fi
mkdir -p "$H/data"
# Seed from the image; never overwrite what the user has changed.
cp -an /app/sellbird.yaml "$H/" 2>/dev/null || true
cp -an /app/prompts "$H/" 2>/dev/null || true
cp -an /app/skills "$H/" 2>/dev/null || true
cp -an /app/prompts/. "$H/prompts/" 2>/dev/null || true
cp -an /app/skills/. "$H/skills/" 2>/dev/null || true

chown -R sellbird:sellbird /app/data
rm -rf /home/sellbird/.claude
ln -s /app/data/claude-home /home/sellbird/.claude
chown -h sellbird:sellbird /home/sellbird/.claude

export SELLBIRD_HOME="$H"
export SELLBIRD_ALLOW_REMOTE=1
export SELLBIRD_ALLOWED_HOSTS="${SELLBIRD_ALLOWED_HOSTS:-${RAILWAY_PUBLIC_DOMAIN:-}}"
# Stay in /app: `python -m sellbird` imports the package from here.
cd /app
exec runuser -u sellbird -- env PATH="$PATH" python -m sellbird dashboard --host 0.0.0.0 --port "${PORT:-5555}"
