# Claude through Anthropic's API instead of Bedrock (var.claude = "anthropic"), for models the AWS account may not call,
# with no API key: Workload Identity Federation. The Runtime's role asks AWS STS for a short-lived token that says which
# role it is, and the SDK trades that for an Anthropic token (duplex_voice/llm.py, federate).
#
# Two steps, the second in the Claude Console (an organization admin, once):
#   1. terraform apply -var claude=anthropic -target=aws_iam_outbound_web_identity_federation.sts
#      (turns on outbound web identity federation for the AWS account; prints the issuer URL)
#   2. Workload identity > Connect workload > AWS, with that issuer, the subject `terraform output -raw runtime_role`
#      and the audience https://api.anthropic.com. Its IDs go into var.anthropic_federation; then apply the rest.

variable "anthropic_federation" {
  description = "With claude = anthropic: the IDs the Claude Console gave the federation rule (the service account and workspace may be left empty when the rule decides them)."
  type = object({
    rule_id            = string
    organization_id    = string
    service_account_id = optional(string, "")
    workspace_id       = optional(string, "")
  })
  default = null
}

locals {
  federated = var.claude == "anthropic" ? toset(["sts"]) : toset([])
}

# For the whole AWS account. Taken away again with claude = bedrock.
resource "aws_iam_outbound_web_identity_federation" "sts" {
  for_each = local.federated
}

output "sts_issuer" {
  value = one([for it in aws_iam_outbound_web_identity_federation.sts : it.issuer_identifier])
}

output "runtime_role" {
  value = aws_iam_role.runtime.arn
}
