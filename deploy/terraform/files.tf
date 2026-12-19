# The files of the conversations (duplex_voice/files.py, S3): what people attach and what Claude makes for them.
# A page posts to the bucket and reads from it by itself, at addresses the container signs as its role.

variable "page_origins" {
  description = "The origins of the pages that may post files to the bucket (https://example.com). An address to post to is signed for one file, so any origin may be let use one."
  type        = list(string)
  default     = ["*"]
}

variable "files_days" {
  description = "Days a file of a conversation is kept."
  type        = number
  default     = 7
}

resource "aws_s3_bucket" "files" {
  bucket        = "duplex-voice-files-${local.account}"
  force_destroy = true # a trial: destroy takes the files with it
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# A page's script posts the form, and is told whether it was taken. Reading (a picture, a link) asks no leave.
resource "aws_s3_bucket_cors_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  cors_rule {
    allowed_methods = ["POST"]
    allowed_origins = var.page_origins
    allowed_headers = ["*"]
    max_age_seconds = 3600
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    id     = "kept"
    status = "Enabled"
    filter {}
    expiration {
      days = var.files_days
    }
  }
  # What a page sent and nobody took into a conversation.
  rule {
    id     = "incoming"
    status = "Enabled"
    filter {
      prefix = "incoming/"
    }
    expiration {
      days = 1
    }
  }
}

locals {
  files_statements = [
    {
      Sid      = "Files"
      Effect   = "Allow"
      Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
      Resource = "${aws_s3_bucket.files.arn}/*"
    },
    # (Without it, a file that is not there is answered as one that may not be seen.)
    { Sid = "FilesList", Effect = "Allow", Action = "s3:ListBucket", Resource = aws_s3_bucket.files.arn },
    {
      Sid      = "Scripts"
      Effect   = "Allow"
      Action   = ["bedrock-agentcore:StartCodeInterpreterSession", "bedrock-agentcore:InvokeCodeInterpreter", "bedrock-agentcore:StopCodeInterpreterSession"]
      Resource = "arn:aws:bedrock-agentcore:${var.region}:aws:code-interpreter/aws.codeinterpreter.v1"
    },
  ]
}

output "files_bucket" {
  value = aws_s3_bucket.files.bucket
}
