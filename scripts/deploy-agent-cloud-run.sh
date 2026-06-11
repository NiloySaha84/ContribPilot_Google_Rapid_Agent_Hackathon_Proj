#!/usr/bin/env bash
set -euo pipefail

# Deploy ContribPilot (FastAPI + chat UI) to Cloud Run.
#
# Usage:
#   ./scripts/deploy-agent-cloud-run.sh PROJECT_ID [REGION] [SERVICE_NAME]
#
# Example:
#   ./scripts/deploy-agent-cloud-run.sh ai-course-builder-12 us-central1 contrib-pilot-agent

PROJECT_ID="${1:?Usage: $0 PROJECT_ID [REGION] [SERVICE_NAME]}"
REGION="${2:-us-central1}"
SERVICE_NAME="${3:-contrib-pilot-agent}"

ADK_MODEL="${ADK_MODEL:-gemini-2.5-flash}"
MCP_BACKEND_URL="${MCP_BACKEND_URL:-https://gitlab-mcp-backend-1054578230448.us-central1.run.app/mcp}"

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SOURCE_DIR="${ROOT_DIR}/contrib_pilot"

echo "Project:  ${PROJECT_ID}"
echo "Region:   ${REGION}"
echo "Service:  ${SERVICE_NAME}"
echo "Model:    ${ADK_MODEL}"

gcloud config set project "${PROJECT_ID}"

echo "Enabling required APIs..."
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  aiplatform.googleapis.com

echo "Granting Vertex AI access to the Cloud Run runtime service account..."
PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
RUNTIME_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${RUNTIME_SA}" \
  --role="roles/aiplatform.user" \
  --quiet >/dev/null || true

echo "Deploying to Cloud Run from ${SOURCE_DIR}..."
gcloud run deploy "${SERVICE_NAME}" \
  --source "${SOURCE_DIR}" \
  --region "${REGION}" \
  --platform managed \
  --allow-unauthenticated \
  --port 8080 \
  --memory 1Gi \
  --timeout 300 \
  --set-env-vars "GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${REGION},ADK_MODEL=${ADK_MODEL},MCP_BACKEND_URL=${MCP_BACKEND_URL}"

SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" --region "${REGION}" --format='value(status.url)')"

cat <<EOF

Deployment complete
===================
Service URL:  ${SERVICE_URL}
Health:       ${SERVICE_URL}/health
Chat UI:      ${SERVICE_URL}/

Open the Service URL in your browser to chat with ContribPilot.
EOF
