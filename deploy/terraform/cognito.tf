# docs/cognito.md: people in a Cognito user pool, and a second Runtime that lets
# in whoever brings a token from it. The Runtime in main.tf (AWS_IAM) stays, for scripts that sign as the AWS
# identity (scripts/room_client.py --runtime): one Runtime takes either signatures or tokens, not both.
#
#   aws cognito-idp admin-create-user --user-pool-id POOL --username NAME --message-action SUPPRESS
#   aws cognito-idp admin-set-user-password --user-pool-id POOL --username NAME --password '…' --permanent
#   aws cognito-idp initiate-auth --client-id CLIENT --auth-flow USER_PASSWORD_AUTH --auth-parameters USERNAME=NAME,PASSWORD='…'

resource "aws_cognito_user_pool" "people" {
  name = "duplex-voice"

  admin_create_user_config {
    allow_admin_create_user_only = true # no signing up: the people are put in by hand
  }
}

resource "aws_cognito_user_pool_client" "page" {
  name         = "duplex-voice-page"
  user_pool_id = aws_cognito_user_pool.people.id

  generate_secret     = false # a page cannot keep one
  explicit_auth_flows = ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]

  # Where the page is given out by the site (site.tf): it signs in at the user pool's own page, and is sent back
  # with a code.
  allowed_oauth_flows_user_pool_client = local.site
  allowed_oauth_flows                  = local.site ? ["code"] : null
  allowed_oauth_scopes                 = local.site ? ["openid"] : null
  supported_identity_providers         = local.site ? ["COGNITO"] : null
  callback_urls                        = local.site ? ["https://${local.sites.outer.host}/"] : null

  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 1
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}

resource "aws_bedrockagentcore_agent_runtime" "jwt" {
  agent_runtime_name = "duplex_voice_jwt"
  description        = "The same conversation, for those with a token from the Cognito user pool."
  role_arn           = aws_iam_role.runtime.arn
  platform_version   = "V2"

  agent_runtime_artifact {
    container_configuration {
      container_uri = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"
    }
  }

  network_configuration {
    network_mode = "PUBLIC"
  }

  protocol_configuration {
    server_protocol = "HTTP"
  }

  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url = "https://cognito-idp.${var.region}.amazonaws.com/${aws_cognito_user_pool.people.id}/.well-known/openid-configuration"
      # Cognito's access tokens carry client_id, not aud.
      allowed_clients = [aws_cognito_user_pool_client.page.id]
    }
  }

  # The token itself, passed on to the container: who is talking, for a room's names.
  request_header_configuration {
    request_header_allowlist = ["Authorization"]
  }

  environment_variables = aws_bedrockagentcore_agent_runtime.app.environment_variables

  lifecycle_configuration {
    idle_runtime_session_timeout = 900
    max_lifetime                 = 7200
  }

  depends_on = [aws_iam_role_policy.runtime]
}

output "user_pool_id" {
  value = aws_cognito_user_pool.people.id
}

output "user_pool_client_id" {
  value = aws_cognito_user_pool_client.page.id
}

output "jwt_runtime_arn" {
  value = aws_bedrockagentcore_agent_runtime.jwt.agent_runtime_arn
}
