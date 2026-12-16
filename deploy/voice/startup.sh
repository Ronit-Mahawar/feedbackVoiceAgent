#!/usr/bin/env bash
# The voice VM's startup script (decision.md D75). Runs as root at every boot, and again on
# every deploy (deploy/voice.sh runs `google_metadata_script_runner startup`). It:
#   1. installs Docker and Compose once;
#   2. writes the voice server's settings, root-only, from Secret Manager;
#   3. writes compose.yaml and the Caddyfile from the VM's metadata;
#   4. pulls the image named in the metadata and (re)starts the containers.
# It uses the VM's service account through the metadata server, so it needs no gcloud and no keys.
set -euo pipefail

md() { curl -fsS -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/$1"; }
attr() { md "instance/attributes/$1"; }
json() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

PROJECT="$(md project/project-id)"
IMAGE="$(attr voice-image)"
HOST="$(attr voice-host)"

if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  echo "charcha: installing Docker"
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -yq docker.io docker-compose-v2
  systemctl enable --now docker
fi

TOKEN="$(md instance/service-accounts/default/token | json '["access_token"]')"
secret() {
  curl -fsS -H "Authorization: Bearer ${TOKEN}" \
    "https://secretmanager.googleapis.com/v1/projects/${PROJECT}/secrets/$1/versions/latest:access" |
    python3 -c "import base64,json,sys; sys.stdout.write(base64.b64decode(json.load(sys.stdin)['payload']['data']).decode())"
}

echo "charcha: settings from Secret Manager"
install -d -m 700 /etc/charcha
umask 077
# Compose reads this file. Single quotes keep values as they are (no $ expansion); the shared
# settings come last, so they win over the same names in feedback-voice-env.
{
  secret feedback-voice-env
  printf '\n'
  printf 'DATABASE_URL=%s\n' "$(secret feedback-database-url)"
  printf 'PHONE_SECRETS_KEY=%s\n' "$(secret feedback-phone-key)"
  printf 'PHONE_PUBLIC_HOST=%s\n' "$HOST"
} | python3 -c '
import re, sys
out = []
for line in sys.stdin.read().splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    key = key.strip().removeprefix("export ").strip()
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'\''":
        value = value[1:-1]
    else:
        value = re.split(r"(?:^|\s+)#", value, maxsplit=1)[0].strip()  # an inline comment
    if "'\''" in value:
        sys.exit(f"charcha: {key} contains a single quote, which the settings file cannot hold")
    out.append(f"{key}='\''{value}'\''")
print("\n".join(out))
' > /etc/charcha/voice.env.new
mv /etc/charcha/voice.env.new /etc/charcha/voice.env
umask 022

echo "charcha: compose files"
install -d /opt/charcha
attr compose > /opt/charcha/compose.yaml
attr caddyfile > /opt/charcha/Caddyfile
printf 'VOICE_IMAGE=%s\nVOICE_HOST=%s\n' "$IMAGE" "$HOST" > /opt/charcha/.env

echo "charcha: starting ${IMAGE}"
printf '%s' "$TOKEN" | docker login -u oauth2accesstoken --password-stdin "https://${IMAGE%%/*}" >/dev/null
cd /opt/charcha
docker compose pull -q
docker compose up -d --remove-orphans
docker image prune -f >/dev/null
echo "charcha: voice server up on https://${HOST}"
