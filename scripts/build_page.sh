#!/bin/bash
# The page on its own, built from web/ and put out as static files, for the site Terraform made (deploy/terraform/site.tf;
# deploy/site.sh puts it there): it signs in at the user pool's own page and goes straight to the JWT Runtime
# (deploy/terraform/cognito.tf), with runtime.json from Terraform's outputs beside it.
#   AWS_PROFILE=PROFILE scripts/build_page.sh [DIR]
# DIR (build/page in the project, or a path from where this is run) is made anew: what a build left there is
# replaced, and a directory holding anything else is left alone.
set -euo pipefail
case "${1:-}" in
    "") OUT="" ;;
    /*) OUT="$1" ;;
    *) OUT="$PWD/$1" ;;
esac
cd "$(dirname "$0")/.."
OUT="${OUT:-$PWD/build/page}"
if [ -e "$OUT" ] && [ -n "$(ls -A "$OUT")" ] && [ ! -f "$OUT/runtime.json" ]; then
    echo "$OUT is not empty and was not made by this script: not replaced" >&2
    exit 1
fi
: "${AWS_PROFILE:?set AWS_PROFILE to the AWS CLI profile Terraform uses}"
export TF_VAR_profile="${TF_VAR_profile:-$AWS_PROFILE}"
output() { (cd deploy/terraform && terraform output -raw "$1"); }
REGION="$(output region)" RUNTIME="$(output jwt_runtime_arn)" CLIENT="$(output user_pool_client_id)"
(cd web && npm ci --silent && npm run --silent build)
rm -rf "$OUT" && mkdir -p "$OUT"
cp -R duplex_voice/web/. "$OUT/"
LOGIN="$(cd deploy/terraform && terraform output -json site | python3 -c 'import json, sys; print(json.load(sys.stdin)["login"])')"
python3 - "$OUT" "$REGION" "$RUNTIME" "$CLIENT" "$LOGIN" <<'PY'
import json, pathlib, sys

out, region, runtime, client, login = pathlib.Path(sys.argv[1]), *sys.argv[2:]
(out / "runtime.json").write_text(json.dumps({"region": region, "runtime": runtime, "client": client, "login": login}))
PY
echo "$OUT: $(ls "$OUT" | wc -l | tr -d ' ') files, runtime.json included"
