# The VOICEVOX engine alone as Lambda functions, one per kind of processor, to measure how fast each reads.
# Called through a function URL, signed with the caller's AWS identity.
#
#   terraform apply -target=aws_ecr_repository.voicevox     # 1. where the images go
#   ../push-voicevox.sh                                     # 2. build and push both
#   terraform apply                                         # 3. the functions (again after each push: it takes up what was built)

variable "voicevox_lambda_memory" {
  description = "MB of memory for the VOICEVOX functions: Lambda gives processors in proportion (10240: 6 vCPUs)."
  type        = number
  default     = 10240
}

variable "voicevox_lambda_concurrency" {
  description = "How many of each VOICEVOX function may run at once (-1: as many as the account allows). A bound on what a flood of requests can cost; reserving any needs the account's limit to leave 100 unreserved."
  type        = number
  default     = -1
}

locals {
  voicevox_lambda = { arm64 = "arm64", amd64 = "x86_64" } # the image's tag = Lambda's name for the architecture
}

resource "aws_ecr_repository" "voicevox" {
  name         = "duplex-voice-voicevox"
  force_delete = true
}

# push-voicevox.sh moves the two tags to what it built: what they pointed at before goes after a week.
resource "aws_ecr_lifecycle_policy" "voicevox" {
  repository = aws_ecr_repository.voicevox.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "what a tag was moved away from"
      selection    = { tagStatus = "untagged", countType = "sinceImagePushed", countUnit = "days", countNumber = 7 }
      action       = { type = "expire" }
    }]
  })
}

# What each tag points at now. A function keeps the image its tag named when it was made, and Terraform sees no
# change in a tag that was moved: named by what it is, a rebuilt image is a change, and the next apply takes it up.
data "aws_ecr_image" "voicevox" {
  for_each        = local.voicevox_lambda
  repository_name = aws_ecr_repository.voicevox.name
  image_tag       = each.key
}

resource "aws_iam_role" "voicevox_lambda" {
  name = "duplex-voice-voicevox-lambda"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "voicevox_lambda_logs" {
  role       = aws_iam_role.voicevox_lambda.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_lambda_function" "voicevox" {
  for_each      = local.voicevox_lambda
  function_name = "duplex-voice-voicevox-${each.key}"
  role          = aws_iam_role.voicevox_lambda.arn
  package_type  = "Image"
  image_uri     = "${aws_ecr_repository.voicevox.repository_url}@${data.aws_ecr_image.voicevox[each.key].image_digest}"
  architectures = [each.value]
  memory_size   = var.voicevox_lambda_memory
  timeout       = 120

  reserved_concurrent_executions = var.voicevox_lambda_concurrency
  environment {
    variables = {
      VV_CPU_NUM_THREADS = "4" # measured: faster than 3, and than all 6
      # The voice is passed on as the engine makes it (/streaming_synthesis), not when a sentence is whole.
      AWS_LWA_INVOKE_MODE = "response_stream"
    }
  }
  depends_on = [aws_iam_role_policy_attachment.voicevox_lambda_logs]
}

resource "aws_lambda_function_url" "voicevox" {
  for_each           = local.voicevox_lambda
  function_name      = aws_lambda_function.voicevox[each.key].function_name
  authorization_type = "AWS_IAM"
  invoke_mode        = "RESPONSE_STREAM"
}

output "voicevox_urls" {
  value = { for kind, url in aws_lambda_function_url.voicevox : kind => url.function_url }
}
