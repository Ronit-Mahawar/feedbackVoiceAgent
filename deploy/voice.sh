#!/usr/bin/env bash
# Deploy the voice server to a Compute Engine VM in Mumbai (decision.md D75): Plivo calls from
# the dashboard (D74) and browser test calls through Daily, served over HTTPS by Caddy.
#
# Needs: gcloud signed in (`gcloud auth login`), a project with billing, and these env vars:
#   GCP_PROJECT        the same Google Cloud project as the API (D46)
#   VOICE_HOST         the server's address on your domain, e.g. voice.example.com
#   VOICE_ENV_FILE     the voice agent's settings (default .env.voice; see deploy/voice.env.example).
#                      Stored in Secret Manager as feedback-voice-env, never in the image.
#   PHONE_SECRETS_KEY  the key the API shares (D74). Stored once as feedback-phone-key; later runs
#                      may leave it out. A different key is refused: it would disconnect every
#                      business's Plivo number.
#   DATABASE_URL       only needed if deploy/cloudrun.sh hasn't stored it yet (feedback-database-url)
# Optional: GCP_REGION (default asia-south1, Mumbai), GCP_ZONE (default <region>-a),
#   VM (default feedback-voice), MACHINE (default e2-standard-2: 2 vCPUs, 8 GB).
#
# First run: creates the VM with a fixed IP and prints it. Add a DNS A record VOICE_HOST -> that
# IP; Caddy then gets the HTTPS certificate by itself. Later runs build the new image and restart
# the containers in place (a call in progress at that moment is cut off).
# Safe to re-run: every step creates what's missing and updates what exists.
set -euo pipefail

: "${GCP_PROJECT:?set GCP_PROJECT}"
: "${VOICE_HOST:?set VOICE_HOST, e.g. voice.example.com}"
VOICE_HOST="${VOICE_HOST#https://}"; VOICE_HOST="${VOICE_HOST%%/*}"
REGION="${GCP_REGION:-asia-south1}"
ZONE="${GCP_ZONE:-${REGION}-a}"
VM="${VM:-feedback-voice}"
MACHINE="${MACHINE:-e2-standard-2}"
ENV_FILE="${VOICE_ENV_FILE:-.env.voice}"
REPO="feedback"
RUNTIME_SA="${VM}@${GCP_PROJECT}.iam.gserviceaccount.com"
IMAGE="${REGION}-docker.pkg.dev/${GCP_PROJECT}/${REPO}/voice:$(git rev-parse --short HEAD 2>/dev/null || date +%s)"

cd "$(dirname "$0")/.."
[ -f "$ENV_FILE" ] || { echo "No $ENV_FILE. Copy deploy/voice.env.example to $ENV_FILE and fill it in." >&2; exit 1; }
gc() { gcloud --project "$GCP_PROJECT" --quiet "$@"; }
has_secret() { gc secrets describe "$1" >/dev/null 2>&1; }

echo "==> APIs"
gc services enable compute.googleapis.com artifactregistry.googleapis.com \
  cloudbuild.googleapis.com secretmanager.googleapis.com

echo "==> Image registry"
gc artifacts repositories describe "$REPO" --location "$REGION" >/dev/null 2>&1 ||
  gc artifacts repositories create "$REPO" --repository-format docker --location "$REGION"

echo "==> Settings in Secret Manager"
has_secret feedback-voice-env || gc secrets create feedback-voice-env --replication-policy automatic
gc secrets versions add feedback-voice-env --data-file="$ENV_FILE" >/dev/null

if [ -n "${PHONE_SECRETS_KEY:-}" ]; then
  if ! has_secret feedback-phone-key; then
    gc secrets create feedback-phone-key --replication-policy automatic
    printf '%s' "$PHONE_SECRETS_KEY" | gc secrets versions add feedback-phone-key --data-file=- >/dev/null
  elif [ "$(gc secrets versions access latest --secret feedback-phone-key)" != "$PHONE_SECRETS_KEY" ]; then
    echo "PHONE_SECRETS_KEY differs from the one stored. Changing it would disconnect every Plivo number;" >&2
    echo "leave PHONE_SECRETS_KEY unset to keep the stored key." >&2
    exit 1
  fi
fi
has_secret feedback-phone-key || { echo "Set PHONE_SECRETS_KEY (the same key as the API) for the first run." >&2; exit 1; }

if [ -n "${DATABASE_URL:-}" ]; then
  has_secret feedback-database-url || gc secrets create feedback-database-url --replication-policy automatic
  printf '%s' "$DATABASE_URL" | gc secrets versions add feedback-database-url --data-file=- >/dev/null
fi
has_secret feedback-database-url || { echo "Set DATABASE_URL (or run deploy/cloudrun.sh first)." >&2; exit 1; }

echo "==> Service account that can read only those secrets and pull the image"
gc iam service-accounts describe "$RUNTIME_SA" >/dev/null 2>&1 ||
  gc iam service-accounts create "$VM" --display-name "Charcha voice server"
for s in feedback-voice-env feedback-phone-key feedback-database-url; do
  gc secrets add-iam-policy-binding "$s" \
    --member "serviceAccount:${RUNTIME_SA}" --role roles/secretmanager.secretAccessor >/dev/null
done
gc artifacts repositories add-iam-policy-binding "$REPO" --location "$REGION" \
  --member "serviceAccount:${RUNTIME_SA}" --role roles/artifactregistry.reader >/dev/null

echo "==> Build ${IMAGE}"
gc builds submit --config deploy/cloudbuild.voice.yaml --substitutions "_IMAGE=${IMAGE}" .

echo "==> Fixed IP and firewall (HTTPS only; the voice port stays inside the VM)"
gc compute addresses describe "$VM" --region "$REGION" >/dev/null 2>&1 ||
  gc compute addresses create "$VM" --region "$REGION"
IP="$(gc compute addresses describe "$VM" --region "$REGION" --format 'value(address)')"
gc compute firewall-rules describe "${VM}-web" >/dev/null 2>&1 ||
  gc compute firewall-rules create "${VM}-web" --network default --direction INGRESS \
    --allow tcp:80,tcp:443 --target-tags "$VM" --description "Caddy: HTTPS for the voice server (D75)"

METADATA="voice-image=${IMAGE},voice-host=${VOICE_HOST}"
FILES="startup-script=deploy/voice/startup.sh,compose=deploy/voice/compose.yaml,caddyfile=deploy/voice/Caddyfile"
if gc compute instances describe "$VM" --zone "$ZONE" >/dev/null 2>&1; then
  echo "==> Update ${VM}"
  gc compute instances add-metadata "$VM" --zone "$ZONE" --metadata "$METADATA" --metadata-from-file "$FILES"
  if ! gc compute ssh "$VM" --zone "$ZONE" --command "sudo google_metadata_script_runner startup"; then
    echo "SSH didn't work; restarting the VM instead (about a minute)."
    gc compute instances reset "$VM" --zone "$ZONE"
  fi
else
  echo "==> Create ${VM} (${MACHINE}, Ubuntu 24.04) in ${ZONE}"
  gc compute instances create "$VM" --zone "$ZONE" --machine-type "$MACHINE" \
    --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
    --boot-disk-size 30GB --boot-disk-type pd-balanced \
    --address "$IP" --tags "$VM" \
    --service-account "$RUNTIME_SA" --scopes cloud-platform \
    --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
    --metadata "$METADATA" --metadata-from-file "$FILES"
fi

echo "==> Waiting for https://${VOICE_HOST}/healthz"
for _ in $(seq 1 30); do
  if curl -fsS --max-time 5 "https://${VOICE_HOST}/healthz" >/dev/null 2>&1; then
    echo
    echo "Voice server is live at https://${VOICE_HOST} (IP ${IP})."
    echo "Next: deploy/cloudrun.sh with VOICE_HOST=${VOICE_HOST}, so the dashboard can place calls."
    exit 0
  fi
  sleep 10
done
echo
echo "Not answering yet. If this is the first run, add this DNS record at your domain's provider:"
echo "    ${VOICE_HOST}   A   ${IP}"
echo "Caddy gets the certificate a minute or two after the record is live. To see what the VM did:"
echo "    gcloud compute ssh ${VM} --zone ${ZONE} --command 'sudo journalctl -u google-startup-scripts -n 50'"
exit 1
