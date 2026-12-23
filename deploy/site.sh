#!/bin/bash
# The app's page, built (scripts/build_page.sh) and put where the site gives it out (deploy/terraform/site.tf:
# app. of site_domain), in place of what was there.
#   AWS_PROFILE=PROFILE deploy/site.sh
set -euo pipefail
cd "$(dirname "$0")/.."
: "${AWS_PROFILE:?set AWS_PROFILE to the AWS CLI profile Terraform uses}"
export TF_VAR_profile="${TF_VAR_profile:-$AWS_PROFILE}"
SITE="$(cd deploy/terraform && terraform output -json site)"
BUCKET="$(python3 -c 'import json, sys; print(json.loads(sys.argv[1]).get("made", {}).get("bucket", ""))' "$SITE")"
[ -n "$BUCKET" ] || { echo "there is no site: set site_domain (deploy/terraform/site.tf)" >&2; exit 1; }
scripts/build_page.sh build/page
# The page itself and what says where it goes are asked for anew each time; the rest is named by what is in it.
aws s3 sync build/page "$BUCKET" --delete --cache-control no-cache
echo "put out at $BUCKET"
