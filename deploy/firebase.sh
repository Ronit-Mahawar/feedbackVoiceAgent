#!/usr/bin/env bash
# Build and deploy the landing site and the React dashboard to Firebase Hosting (decision.md D50).
#
# Needs: Node + pnpm, `npx firebase-tools login` done once, and these env vars:
#   GCP_PROJECT                 the same Google Cloud project as the API (D46)
#   VITE_API_URL                the Cloud Run API URL that deploy/cloudrun.sh printed
#   VITE_CLERK_PUBLISHABLE_KEY  pk_test_... or pk_live_... from Clerk -> API keys
# Optional:
#   SITE_ID       Firebase site for the landing page  (default: <project>-site  -> https://<id>.web.app)
#   DASHBOARD_ID  Firebase site for the dashboard     (default: <project>-dash)
#   NEXT_PUBLIC_DEMO_URL  where the site's "try it" button goes (default: <dashboard>/talk, D51)
#
# Safe to re-run: sites are created only if missing, then both are rebuilt and redeployed.
# Afterwards, add the dashboard URL to DASHBOARD_ORIGINS and re-run deploy/cloudrun.sh.
set -euo pipefail

: "${GCP_PROJECT:?set GCP_PROJECT}"
: "${VITE_API_URL:?set VITE_API_URL (the Cloud Run URL from deploy/cloudrun.sh)}"
: "${VITE_CLERK_PUBLISHABLE_KEY:?set VITE_CLERK_PUBLISHABLE_KEY}"
SITE_ID="${SITE_ID:-${GCP_PROJECT}-site}"
DASHBOARD_ID="${DASHBOARD_ID:-${GCP_PROJECT}-dash}"
DASHBOARD_URL="https://${DASHBOARD_ID}.web.app"

cd "$(dirname "$0")/.."
# Pinned so a new CLI release can't change a deploy under us.
fb() { npx --yes firebase-tools@15.36.0 --project "$GCP_PROJECT" "$@"; }

echo "==> Firebase on $GCP_PROJECT"
fb apps:list >/dev/null 2>&1 || fb projects:addfirebase "$GCP_PROJECT"

echo "==> Hosting sites"
for id in "$SITE_ID" "$DASHBOARD_ID"; do
  fb hosting:sites:get "$id" >/dev/null 2>&1 || fb hosting:sites:create "$id"
done
fb target:apply hosting site "$SITE_ID" >/dev/null
fb target:apply hosting dashboard "$DASHBOARD_ID" >/dev/null

echo "==> Build"
pnpm install --frozen-lockfile
VITE_API_URL="${VITE_API_URL%/}" VITE_CLERK_PUBLISHABLE_KEY="$VITE_CLERK_PUBLISHABLE_KEY" \
  pnpm --filter dashboard build
NEXT_PUBLIC_DASHBOARD_URL="$DASHBOARD_URL/" \
NEXT_PUBLIC_DEMO_URL="${NEXT_PUBLIC_DEMO_URL:-$DASHBOARD_URL/talk}" \
  pnpm --filter site build

echo "==> Deploy"
fb deploy --only hosting:site,hosting:dashboard --non-interactive

echo
echo "Site:      https://${SITE_ID}.web.app"
echo "Dashboard: $DASHBOARD_URL"
echo "Next: re-run deploy/cloudrun.sh with DASHBOARD_ORIGINS=$DASHBOARD_URL"
echo "      (Clerk development keys work on web.app; a pk_live key needs your own domain.)"
