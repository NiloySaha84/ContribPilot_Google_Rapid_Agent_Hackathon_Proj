#!/usr/bin/env bash
set -euo pipefail

# Deploy the GitLab MCP backend to Cloud Run (Docker image via Cloud Build).
#
# Usage:
#   ./scripts/deploy-cloud-run.sh PROJECT_ID [REGION] [SERVICE_NAME]
#
# Example:
#   MCP_AUTH_TOKEN="$(openssl rand -hex 32)" ./scripts/deploy-cloud-run.sh my-gcp-project us-central1 gitlab-mcp-backend

PROJECT_ID="${1:?Usage: $0 PROJECT_ID [REGION] [SERVICE_NAME]}"
REGION="${2:-us-central1}"
SERVICE_NAME="${3:-gitlab-mcp-backend}"
# MCP_AUTH_TOKEN is optional. Agent Builder can't send custom headers, so leave it
# unset if you're using the UI. Only set it when your client can pass Bearer auth.
MCP_AUTH_TOKEN="${MCP_AUTH_TOKEN:-}"

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/cloud-run-source-deploy/${SERVICE_NAME}"

echo "Project:  ${PROJECT_ID}"
echo "Region:   ${REGION}"
echo "Service:  ${SERVICE_NAME}"
echo "Image:    ${IMAGE}"

gcloud config set project "${PROJECT_ID}"

echo "Enabling required APIs..."
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com

echo "Ensuring Artifact Registry repository exists..."
if ! gcloud artifacts repositories describe cloud-run-source-deploy \
  --location="${REGION}" >/dev/null 2>&1; then
  gcloud artifacts repositories create cloud-run-source-deploy \
    --repository-format=docker \
    --location="${REGION}" \
    --description="Cloud Run container images"
fi

echo "Building and pushing image..."
gcloud builds submit "${ROOT_DIR}" \
  --region "${REGION}" \
  --config "${ROOT_DIR}/cloudbuild.yaml" \
  --substitutions "_IMAGE=${IMAGE}"

ENV_VARS="GITLAB_BASE_URL=https://gitlab.com,OAUTH_CLIENT_NAME=Hackathon MCP Backend,OAUTH_SCOPE=mcp,REQUEST_TIMEOUT=15,PERSIST_TOKENS=0,GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GCP_PROJECT_ID=${PROJECT_ID}"
if [ -n "${MCP_AUTH_TOKEN}" ]; then
  ENV_VARS="${ENV_VARS},MCP_AUTH_TOKEN=${MCP_AUTH_TOKEN}"
fi

echo "Deploying to Cloud Run..."
gcloud run deploy "${SERVICE_NAME}" \
  --image "${IMAGE}" \
  --region "${REGION}" \
  --platform managed \
  --allow-unauthenticated \
  --port 8080 \
  --set-env-vars "${ENV_VARS}"

if [ -z "${MCP_AUTH_TOKEN}" ]; then
  gcloud run services update "${SERVICE_NAME}" \
    --region "${REGION}" \
    --remove-env-vars MCP_AUTH_TOKEN >/dev/null 2>&1 || true
fi

PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
# status.url can return a different hostname (*.a.run.app) that breaks OAuth redirect matching.
# Stick with the project-number URL format instead.
SERVICE_URL="https://${SERVICE_NAME}-${PROJECT_NUMBER}.${REGION}.run.app"
echo "Service URL: ${SERVICE_URL}"

echo "Updating APP_BASE_URL..."
gcloud run services update "${SERVICE_NAME}" \
  --region "${REGION}" \
  --update-env-vars "APP_BASE_URL=${SERVICE_URL}"
DEFAULT_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
RUN_SA="$(gcloud run services describe "${SERVICE_NAME}" --region "${REGION}" --format='value(spec.template.spec.serviceAccountName)' || true)"
TARGET_SA="${RUN_SA:-${DEFAULT_SA}}"

echo "Granting Secret Manager access to ${TARGET_SA}..."
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${TARGET_SA}" \
  --role="roles/secretmanager.admin" \
  --quiet >/dev/null || true

if [ -n "${MCP_AUTH_TOKEN}" ]; then
  AUTH_LINE="MCP auth: required. Clients must send 'Authorization: Bearer ${MCP_AUTH_TOKEN}'."
else
  AUTH_LINE="MCP auth: open (no token). Required for the Agent Builder UI, which cannot send auth headers."
fi

cat <<EOF

Deployment complete
===================
Service URL:     ${SERVICE_URL}
MCP endpoint:    ${SERVICE_URL}/mcp
OAuth login:     ${SERVICE_URL}/auth/gitlab
Auth status:     ${SERVICE_URL}/auth/status
Health:          ${SERVICE_URL}/health

${AUTH_LINE}

Next step: open ${SERVICE_URL}/auth/gitlab and log in with GitLab.
EOF
