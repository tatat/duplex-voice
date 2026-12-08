#!/bin/bash
# The page on its own, built from web/ and put out as static files (S3, or any server): it signs in to Cognito and goes straight
# to the JWT Runtime (deploy/terraform/cognito.tf), with runtime.json from Terraform's outputs beside it.
#   AWS_PROFILE=PROFILE scripts/build_page.sh [DIR]
#   python3 -m http.server -d build/page 8795       # to try it here: http://127.0.0.1:8795
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:-build/page}"
: "${AWS_PROFILE:?set AWS_PROFILE to the AWS CLI profile Terraform uses}"
export TF_VAR_profile="${TF_VAR_profile:-$AWS_PROFILE}"
output() { (cd deploy/terraform && terraform output -raw "$1"); }
REGION="${AWS_REGION:-ap-northeast-1}" RUNTIME="$(output jwt_runtime_arn)" CLIENT="$(output user_pool_client_id)"
(cd web && npm ci --silent && npm run --silent build)
rm -rf "$OUT" && mkdir -p "$OUT"
cp -R duplex_voice/web/. "$OUT/"
python3 -c 'import json, sys; print(json.dumps(dict(zip(("region", "runtime", "client"), sys.argv[1:]))))' \
  "$REGION" "$RUNTIME" "$CLIENT" > "$OUT/runtime.json"
echo "$OUT: $(ls "$OUT" | wc -l | tr -d ' ') files, runtime.json included"
