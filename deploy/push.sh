#!/bin/bash
# Build the image and push it to the repository Terraform made.  ./push.sh [TAG]
# DOCKERFILE=Dockerfile for the one with VOICEVOX inside; by default the server alone.
set -euo pipefail
cd "$(dirname "$0")/.."
PROFILE="${AWS_PROFILE:?set AWS_PROFILE to the AWS CLI profile to use}" REGION="${AWS_REGION:-ap-northeast-1}" TAG="${1:-latest}"
REPO="$(aws ecr describe-repositories --repository-names duplex-voice --profile "$PROFILE" --region "$REGION" --query 'repositories[0].repositoryUri' --output text)"
aws ecr get-login-password --profile "$PROFILE" --region "$REGION" | docker login --username AWS --password-stdin "${REPO%%/*}" > /dev/null
docker build --platform linux/arm64 --provenance=false -f "deploy/${DOCKERFILE:-Dockerfile.slim}" -t "$REPO:$TAG" .
docker push "$REPO:$TAG" | tail -1 | sed -E 's/[0-9]{12}/************/g'
