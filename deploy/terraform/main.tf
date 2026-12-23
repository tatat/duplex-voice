# duplex-voice on Amazon Bedrock AgentCore Runtime: one container (VOICEVOX and the server),
# called over a WebSocket signed with the caller's AWS identity (scripts). People come in through cognito.tf's.
#
#   terraform apply -target=aws_ecr_repository.app      # 1. where the image goes
#   ../push.sh TAG                                      # 2. build and push it
#   terraform apply -var image_tag=TAG                  # 3. the role and the Runtime

variable "profile" {
  description = "The AWS CLI profile to create this with (or set TF_VAR_profile)."
  type        = string
}

variable "region" {
  type    = string
  default = "ap-northeast-1"
}

variable "image_tag" {
  description = "The tag of the image in the repository that the Runtime runs: the one given to push.sh. A new one each time, since a Runtime is not made anew for a tag it already has."
  type        = string
}

variable "app_args" {
  description = "More flags for the server: see python -m duplex_voice --help."
  type        = string
  default     = "--sonic-transcribe --transcribe-vocabulary duplex-voice-names --web-search --sonic-gate ずんだもん,ずんだ,積んだもん,つんだもん,すんだもん,住んだもん --sonic-gate-start off"
}

variable "voicevox_args" {
  description = "More flags for the VOICEVOX engine in the container, where it is there (deploy/Dockerfile, run without DUPLEX_TTS_URL; as set up here VOICEVOX is the Lambda function, and these go unused). Two threads: the Runtime has 2 vCPUs, and the engine would use one."
  type        = string
  default     = "--cpu_num_threads 2"
}

variable "claude" {
  description = "Where Claude is asked: bedrock (as the AWS account), or anthropic (Anthropic's API, by Workload Identity Federation: anthropic.tf)."
  type        = string
  default     = "bedrock"
  validation {
    condition     = contains(["bedrock", "anthropic"], var.claude)
    error_message = "claude is bedrock or anthropic."
  }
}

provider "aws" {
  region  = var.region
  profile = var.profile
  default_tags {
    tags = { app = "duplex-voice" }
  }
}

data "aws_caller_identity" "me" {}

locals {
  account = data.aws_caller_identity.me.account_id
}

resource "aws_ecr_repository" "app" {
  name         = "duplex-voice"
  force_delete = true # a trial: destroy takes the images with it
}

# Each push is a new tag: the last few are kept, to go back to.
resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "what a tag was moved away from"
        selection    = { tagStatus = "untagged", countType = "sinceImagePushed", countUnit = "days", countNumber = 7 }
        action       = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "the last ten"
        selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 10 }
        action       = { type = "expire" }
      },
    ]
  })
}

# Who the container is to AWS.
resource "aws_iam_role" "runtime" {
  name = "duplex-voice-runtime"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account }
        ArnLike      = { "aws:SourceArn" = "arn:aws:bedrock-agentcore:${var.region}:${local.account}:*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "runtime" {
  name = "duplex-voice"
  role = aws_iam_role.runtime.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid      = "Image"
        Effect   = "Allow"
        Action   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
        Resource = aws_ecr_repository.app.arn
      },
      { Sid = "ImageLogin", Effect = "Allow", Action = "ecr:GetAuthorizationToken", Resource = "*" },
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams", "logs:DescribeLogGroups"]
        Resource = "arn:aws:logs:${var.region}:${local.account}:log-group:/aws/bedrock-agentcore/runtimes/*"
      },
      { Sid = "LogGroups", Effect = "Allow", Action = "logs:DescribeLogGroups", Resource = "*" },
      {
        Sid      = "Traces"
        Effect   = "Allow"
        Action   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"]
        Resource = "*"
      },
      {
        Sid       = "Metrics"
        Effect    = "Allow"
        Action    = "cloudwatch:PutMetricData"
        Resource  = "*"
        Condition = { StringEquals = { "cloudwatch:namespace" = "bedrock-agentcore" } }
      },
      {
        # Nova Sonic (a two-way stream), here; and Claude, through profiles that may answer from another region
        # (a global one names its model with no region at all).
        Sid    = "Models"
        Effect = "Allow"
        Action = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream", "bedrock:InvokeModelWithBidirectionalStream"]
        Resource = [
          "arn:aws:bedrock:${var.region}::foundation-model/amazon.nova-*",
          "arn:aws:bedrock:*::foundation-model/anthropic.*",
          "arn:aws:bedrock:${var.region}:${local.account}:inference-profile/*.anthropic.*",
        ]
      },
      { Sid = "Listen", Effect = "Allow", Action = "transcribe:StartStreamTranscription", Resource = "*" },
      {
        Sid      = "Voice"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunctionUrl", "lambda:InvokeFunction"]
        Resource = aws_lambda_function.voicevox["arm64"].arn
      },
      {
        Sid      = "Search"
        Effect   = "Allow"
        Action   = "bedrock-agentcore:InvokeWebSearch"
        Resource = "arn:aws:bedrock-agentcore:${var.region}:aws:tool/web-search.v1"
      },
      ], local.files_statements, local.pages_statements, [
      # A token from AWS STS saying who this is, traded for Anthropic's (anthropic.tf).
      for _ in local.federated : { Sid = "Federation", Effect = "Allow", Action = "sts:GetWebIdentityToken", Resource = "*" }
    ])
  })
}

resource "aws_bedrockagentcore_agent_runtime" "app" {
  agent_runtime_name = "duplex_voice"
  description        = "A voice conversation: Nova Sonic listens and writes, VOICEVOX speaks, Claude thinks behind them."
  role_arn           = aws_iam_role.runtime.arn
  platform_version   = "V2" # the image with VOICEVOX's voices is past what V1 takes (2 GB)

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

  environment_variables = merge({
    AWS_REGION    = var.region
    DUPLEX_ARGS   = "${var.app_args} --files s3://${aws_s3_bucket.files.bucket} --code-interpreter${local.pages_args}"
    VOICEVOX_ARGS = var.voicevox_args
    # VOICEVOX as a Lambda function (voicevox_lambda.tf): the Runtime's 2 vCPUs read slower than they speak.
    DUPLEX_TTS_URL = aws_lambda_function_url.voicevox["arm64"].function_url
    DUPLEX_CLAUDE  = var.claude
    }, var.claude == "anthropic" ? {
    ANTHROPIC_FEDERATION_RULE_ID = var.anthropic_federation.rule_id
    ANTHROPIC_ORGANIZATION_ID    = var.anthropic_federation.organization_id
    ANTHROPIC_SERVICE_ACCOUNT_ID = var.anthropic_federation.service_account_id
    ANTHROPIC_WORKSPACE_ID       = var.anthropic_federation.workspace_id
  } : {})

  # A conversation that has gone quiet for 15 minutes is let go, and none lasts more than 2 hours.
  lifecycle_configuration {
    idle_runtime_session_timeout = 900
    max_lifetime                 = 7200
  }

  lifecycle {
    precondition {
      condition     = var.claude != "anthropic" || var.anthropic_federation != null
      error_message = "claude = anthropic needs anthropic_federation, the IDs from the Claude Console (anthropic.tf)."
    }
  }

  depends_on = [aws_iam_role_policy.runtime]
}

output "runtime_arn" {
  value = aws_bedrockagentcore_agent_runtime.app.agent_runtime_arn
}

output "repository" {
  value = aws_ecr_repository.app.repository_url
}

output "region" {
  value = var.region
}
