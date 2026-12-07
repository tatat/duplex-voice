# Claude through Anthropic's API instead of Bedrock (var.claude = "anthropic"): for models the AWS account may not call.
# Terraform makes the secret but never holds the key: put it in yourself, once, before the first conversation.
#   aws secretsmanager put-secret-value --secret-id "$(terraform output -raw anthropic_key_secret)" --secret-string "$ANTHROPIC_API_KEY"
# The container reads it as it starts (deploy/entrypoint.sh, --anthropic-key-secret).

resource "aws_secretsmanager_secret" "anthropic" {
  for_each    = var.claude == "anthropic" ? toset(["key"]) : toset([])
  name        = "duplex-voice/anthropic-api-key"
  description = "ANTHROPIC_API_KEY for the duplex-voice Runtime"
  # Gone at once on terraform destroy, so the name can be used again.
  recovery_window_in_days = 0
}

output "anthropic_key_secret" {
  value = one([for key in aws_secretsmanager_secret.anthropic : key.arn])
}
