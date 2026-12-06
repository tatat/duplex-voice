#!/bin/bash
# Build the VOICEVOX-only images for Lambda, one per kind of processor, and push them.
set -euo pipefail
cd "$(dirname "$0")"
PROFILE="${AWS_PROFILE:?set AWS_PROFILE to the AWS CLI profile to use}" REGION="${AWS_REGION:-ap-northeast-1}"
REPO="$(aws ecr describe-repositories --repository-names duplex-voice-voicevox --profile "$PROFILE" --region "$REGION" --query 'repositories[0].repositoryUri' --output text)"
aws ecr get-login-password --profile "$PROFILE" --region "$REGION" | docker login --username AWS --password-stdin "${REPO%%/*}" > /dev/null
for ARCH in arm64 amd64; do
    docker build -q --platform "linux/$ARCH" --build-arg "ARCH=$ARCH" --provenance=false -f Dockerfile.voicevox-lambda -t "$REPO:$ARCH" .
    docker push "$REPO:$ARCH" | tail -1 | sed -E 's/[0-9]{12}/************/g'
done
