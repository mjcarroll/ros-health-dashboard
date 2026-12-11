#!/usr/bin/env bash
# Create the Fly.io app, set its secrets and deploy it. Run after `fly auth login`:
#
#   deploy/fly-setup.sh path/to/env-file
#
# The env file holds JENKINS_{CI,BUILD}_{USER,TOKEN} and GITHUB_TOKEN. The Cloudflare values are
# prompted for (the token without echo) unless already in the environment.
set -euo pipefail
cd "$(dirname "$0")/.."
env_file=$(realpath -- "${1:?usage: $0 env-file}" 2>/dev/null || echo "$1")
set -a; source "$env_file"; set +a

[ -n "${CLOUDFLARE_ACCOUNT_ID:-}" ] || read -rp "Cloudflare account ID: " CLOUDFLARE_ACCOUNT_ID
[ -n "${D1_DATABASE_ID:-}" ] || read -rp "D1 database ID (ros-health): " D1_DATABASE_ID
[ -n "${CLOUDFLARE_API_TOKEN:-}" ] || { read -rsp "Cloudflare API token (D1 edit, hidden): " CLOUDFLARE_API_TOKEN; echo; }

app=$(sed -n 's/^app = "\(.*\)"/\1/p' fly.toml)
fly status -a "$app" >/dev/null 2>&1 || fly apps create "$app"

for name in JENKINS_CI_USER JENKINS_CI_TOKEN JENKINS_BUILD_USER JENKINS_BUILD_TOKEN GITHUB_TOKEN \
            CLOUDFLARE_ACCOUNT_ID CLOUDFLARE_API_TOKEN D1_DATABASE_ID; do
  [ -n "${!name:-}" ] || { echo "$name is empty" >&2; exit 1; }
  printf '%s=%s\n' "$name" "${!name}"
done | fly secrets import --stage -a "$app"

fly deploy --ha=false
