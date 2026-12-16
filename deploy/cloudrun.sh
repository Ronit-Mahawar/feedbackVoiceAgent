#!/usr/bin/env bash
# Deploy the dashboard API to Google Cloud Run (decision.md D46).
#
# Needs: gcloud signed in (`gcloud auth login`), a project with billing, and these env vars:
#   GCP_PROJECT        your project id
#   DATABASE_URL       the Postgres URL (stored in Secret Manager, never in the image or CLI args)
#   CLERK_JWKS_URL     https://<your-app>.clerk.accounts.dev/.well-known/jwks.json
#   ALLOWED_EMAILS     comma-separated
#   DASHBOARD_ORIGINS  where the React dashboard is hosted, e.g. https://dashboard.example.com
# Optional: GCP_REGION (default asia-south1, Mumbai), SERVICE (default feedback-api),
#   PIPECAT_PUBLIC_KEY  turns on the dashboard's Talk page (D51); kept in Secret Manager.
#                       Once stored it stays on for later runs without it.
#   PIPECAT_AGENT       agent name from pcc-deploy.toml (default feedback-agent)
#   VOICE_HOST          the voice server's address (deploy/voice.sh, D75), e.g. voice.example.com.
#                       Turns on Plivo calls (D74) and Test call through the voice server.
#                       Give it on every run: each deploy replaces all the API's settings.
#   PHONE_SECRETS_KEY   the key shared with the voice server (D74). Stored once as
#                       feedback-phone-key; later runs may leave it out. A different key is refused.
#
# Safe to re-run: every step creates what's missing and updates what exists.
set -euo pipefail

: "${GCP_PROJECT:?set GCP_PROJECT}"
: "${DATABASE_URL:?set DATABASE_URL}"
: "${CLERK_JWKS_URL:?set CLERK_JWKS_URL}"
: "${ALLOWED_EMAILS:?set ALLOWED_EMAILS}"
: "${DASHBOARD_ORIGINS:?set DASHBOARD_ORIGINS}"
REGION="${GCP_REGION:-asia-south1}"
SERVICE="${SERVICE:-feedback-api}"
REPO="feedback"
SECRET="feedback-database-url"
RUNTIME_SA="${SERVICE}@${GCP_PROJECT}.iam.gserviceaccount.com"
IMAGE="${REGION}-docker.pkg.dev/${GCP_PROJECT}/${REPO}/${SERVICE}:$(git rev-parse --short HEAD 2>/dev/null || date +%s)"

cd "$(dirname "$0")/.."
gc() { gcloud --project "$GCP_PROJECT" --quiet "$@"; }

echo "==> APIs"
gc services enable run.googleapis.com artifactregistry.googleapis.com \
  cloudbuild.googleapis.com secretmanager.googleapis.com

echo "==> Image registry"
gc artifacts repositories describe "$REPO" --location "$REGION" >/dev/null 2>&1 ||
  gc artifacts repositories create "$REPO" --repository-format docker --location "$REGION"

echo "==> DATABASE_URL in Secret Manager"
gc secrets describe "$SECRET" >/dev/null 2>&1 ||
  gc secrets create "$SECRET" --replication-policy automatic
printf '%s' "$DATABASE_URL" | gc secrets versions add "$SECRET" --data-file=- >/dev/null

echo "==> Service account that can read only that secret"
gc iam service-accounts describe "$RUNTIME_SA" >/dev/null 2>&1 ||
  gc iam service-accounts create "$SERVICE" --display-name "Feedback dashboard API"
gc secrets add-iam-policy-binding "$SECRET" \
  --member "serviceAccount:${RUNTIME_SA}" --role roles/secretmanager.secretAccessor >/dev/null

SECRETS="DATABASE_URL=${SECRET}:latest"
PIPECAT_SECRET="feedback-pipecat-key"
if [ -n "${PIPECAT_PUBLIC_KEY:-}" ]; then
  echo "==> PIPECAT_PUBLIC_KEY in Secret Manager"
  gc secrets describe "$PIPECAT_SECRET" >/dev/null 2>&1 ||
    gc secrets create "$PIPECAT_SECRET" --replication-policy automatic
  printf '%s' "$PIPECAT_PUBLIC_KEY" | gc secrets versions add "$PIPECAT_SECRET" --data-file=- >/dev/null
fi
if gc secrets describe "$PIPECAT_SECRET" >/dev/null 2>&1; then
  gc secrets add-iam-policy-binding "$PIPECAT_SECRET" \
    --member "serviceAccount:${RUNTIME_SA}" --role roles/secretmanager.secretAccessor >/dev/null
  SECRETS="${SECRETS},PIPECAT_PUBLIC_KEY=${PIPECAT_SECRET}:latest"
fi

PHONE_SECRET="feedback-phone-key"
if [ -n "${PHONE_SECRETS_KEY:-}" ]; then
  if ! gc secrets describe "$PHONE_SECRET" >/dev/null 2>&1; then
    echo "==> PHONE_SECRETS_KEY in Secret Manager"
    gc secrets create "$PHONE_SECRET" --replication-policy automatic
    printf '%s' "$PHONE_SECRETS_KEY" | gc secrets versions add "$PHONE_SECRET" --data-file=- >/dev/null
  elif [ "$(gc secrets versions access latest --secret "$PHONE_SECRET")" != "$PHONE_SECRETS_KEY" ]; then
    echo "PHONE_SECRETS_KEY differs from the one stored. Changing it would disconnect every Plivo number;" >&2
    echo "leave PHONE_SECRETS_KEY unset to keep the stored key." >&2
    exit 1
  fi
fi
if gc secrets describe "$PHONE_SECRET" >/dev/null 2>&1; then
  gc secrets add-iam-policy-binding "$PHONE_SECRET" \
    --member "serviceAccount:${RUNTIME_SA}" --role roles/secretmanager.secretAccessor >/dev/null
  SECRETS="${SECRETS},PHONE_SECRETS_KEY=${PHONE_SECRET}:latest"
fi

echo "==> Build ${IMAGE}"
gc builds submit --config deploy/cloudbuild.api.yaml --substitutions "_IMAGE=${IMAGE}" .

echo "==> Deploy"
# Values with commas (ALLOWED_EMAILS) go through a file, not --set-env-vars.
ENV_FILE="$(mktemp)"
trap 'rm -f "$ENV_FILE"' EXIT
cat >"$ENV_FILE" <<YAML
CLERK_JWKS_URL: "${CLERK_JWKS_URL}"
ALLOWED_EMAILS: "${ALLOWED_EMAILS}"
DASHBOARD_ORIGINS: "${DASHBOARD_ORIGINS}"
PIPECAT_AGENT: "${PIPECAT_AGENT:-feedback-agent}"
YAML
if [ -n "${VOICE_HOST:-}" ]; then
  printf 'PHONE_PUBLIC_HOST: "%s"\n' "${VOICE_HOST}" >>"$ENV_FILE"
fi
# --allow-unauthenticated: the browser must reach it; every /api route checks the Clerk
# login itself and anything else is a 404 (web/public.py).
gc run deploy "$SERVICE" \
  --image "$IMAGE" --region "$REGION" --platform managed \
  --service-account "$RUNTIME_SA" \
  --set-secrets "$SECRETS" \
  --env-vars-file "$ENV_FILE" \
  --allow-unauthenticated \
  --port 8080 --cpu 1 --memory 512Mi --concurrency 40 \
  --min-instances 0 --max-instances 2 --cpu-boost \
  --timeout 60

URL="$(gc run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)')"
echo "==> Health check"
curl -fsS "${URL}/healthz" && echo
echo
echo "API is live at ${URL}"
echo "Build the dashboard with:  VITE_API_URL=${URL} VITE_CLERK_PUBLISHABLE_KEY=pk_... pnpm --filter dashboard build"
