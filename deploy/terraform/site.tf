# Two sites under one domain, each letting in only whoever has signed in at the Cognito user pool: the app's page
# (app.DOMAIN) and what it shows in a frame (pages.DOMAIN). Each asks Cognito for itself: a function at CloudFront's
# edge (deploy/edge) sends whoever has no tokens to the user pool's sign-in page (auth.DOMAIN) and keeps the tokens
# it comes back with in cookies of that host alone, which a page's scripts cannot read. Signed in at one, a browser
# is let through the other without being asked again: Cognito knows it. The three hosts are of one site, as a
# browser reckons it, so the cookies go with a request made from a frame.
#
# The domain is a zone of its own here, which the zone above it hands over to
# (an NS record there, of the name servers this gives out: site_name_servers).
#
#   (cd ../edge && npm ci && npm run build)              # 1. the function, as one file (build/edge/auth.js)
#   terraform apply -target=aws_route53_zone.site        # 2. the zone; then the NS record in the zone above
#   terraform apply                                      # 3. the rest (the certificate waits for the NS record)

variable "site_domain" {
  description = "The domain the sites are under (app., pages. and auth. of it), as a zone of its own in this account."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$", var.site_domain))
    error_message = "A domain's name, such as duplex.example.com."
  }
}

# CloudFront takes its certificates and its functions from us-east-1, wherever the rest is.
provider "aws" {
  alias   = "global"
  region  = "us-east-1"
  profile = var.profile
  default_tags {
    tags = { app = "duplex-voice" }
  }
}

locals {
  # The two sites: where each is, and what of the bucket it gives out.
  sites = {
    outer = { host = "app.${var.site_domain}", path = "outer" }
    inner = { host = "pages.${var.site_domain}", path = "${local.site_pages}shown" } # what duplex_voice/pages.py shows (S3Shelf)
  }
  auth_host    = "auth.${var.site_domain}"
  files_origin = "https://${aws_s3_bucket.files.bucket}.s3.${var.region}.amazonaws.com"
  site_pages   = "pages/" # where the conversations' pages are kept in the bucket: drafts/ and shown/ under it

  # What the Runtime's container may do there, and what it is started with (main.tf): it keeps the conversations'
  # pages there.
  pages_statements = [
    {
      Sid      = "Pages"
      Effect   = "Allow"
      Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
      Resource = "${aws_s3_bucket.site.arn}/${local.site_pages}*"
    },
    # (Without it, a file that is not there is answered as one that may not be seen.)
    { Sid = "PagesList", Effect = "Allow", Action = "s3:ListBucket", Resource = aws_s3_bucket.site.arn },
  ]
  pages_args = " --pages s3://${aws_s3_bucket.site.bucket}/${trimsuffix(local.site_pages, "/")} --pages-origin https://${local.sites.inner.host}"
}

# ---- the domain

resource "aws_route53_zone" "site" {
  name = var.site_domain
}

resource "aws_acm_certificate" "site" {
  provider                  = aws.global
  domain_name               = var.site_domain
  subject_alternative_names = ["*.${var.site_domain}"]
  validation_method         = "DNS"
  lifecycle {
    create_before_destroy = true
  }
}

# (The domain and its wildcard are shown to be ours by one and the same record.)
resource "aws_route53_record" "certificate" {
  zone_id = aws_route53_zone.site.zone_id
  name    = tolist(aws_acm_certificate.site.domain_validation_options)[0].resource_record_name
  type    = tolist(aws_acm_certificate.site.domain_validation_options)[0].resource_record_type
  records = [tolist(aws_acm_certificate.site.domain_validation_options)[0].resource_record_value]
  ttl     = 300
}

resource "aws_acm_certificate_validation" "site" {
  provider                = aws.global
  certificate_arn         = aws_acm_certificate.site.arn
  validation_record_fqdns = [aws_route53_record.certificate.fqdn]
}

# ---- signing in

resource "aws_cognito_user_pool_domain" "site" {
  domain                = local.auth_host
  certificate_arn       = aws_acm_certificate_validation.site.certificate_arn
  user_pool_id          = aws_cognito_user_pool.people.id
  managed_login_version = 1
  # Cognito takes a domain only where the one above it resolves.
  depends_on = [aws_route53_record.apex]
}

# A client for each site: the tokens one site holds are another client's at the other, and neither is the page's
# own (cognito.tf), which alone the Runtime lets in.
resource "aws_cognito_user_pool_client" "site" {
  for_each     = local.sites
  name         = "duplex-voice-site-${each.key}"
  user_pool_id = aws_cognito_user_pool.people.id

  generate_secret                      = false # the code is exchanged with a verifier (PKCE), not a secret
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid"]
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = ["https://${each.value.host}/oauth2/idpresponse"]
  logout_urls                          = each.key == "outer" ? ["https://${each.value.host}/"] : [] # where signing out (deploy/edge: /signout) ends
  explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH"]

  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 1
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}

# ---- the function at the edge

resource "random_password" "nonce" {
  for_each = local.sites
  length   = 48
  special  = false
}

# A function at the edge is given no environment: what it needs is packed with it.
data "archive_file" "edge" {
  for_each    = local.sites
  type        = "zip"
  output_path = "${path.module}/../../build/edge/${each.key}.zip"
  source {
    filename = "auth.js"
    content  = file("${path.module}/../../build/edge/auth.js")
  }
  source {
    filename = "config.json"
    content = jsonencode({
      region             = var.region
      userPoolId         = aws_cognito_user_pool.people.id
      userPoolAppId      = aws_cognito_user_pool_client.site[each.key].id
      userPoolDomain     = local.auth_host
      host               = each.value.host
      signOut            = each.key == "outer"
      nonceSigningSecret = random_password.nonce[each.key].result
    })
  }
}

resource "aws_iam_role" "edge" {
  name = "duplex-voice-edge"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = ["lambda.amazonaws.com", "edgelambda.amazonaws.com"] }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "edge_logs" {
  role       = aws_iam_role.edge.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_lambda_function" "edge" {
  for_each         = local.sites
  provider         = aws.global
  function_name    = "duplex-voice-edge-${each.key}"
  role             = aws_iam_role.edge.arn
  runtime          = "nodejs22.x"
  handler          = "auth.handler"
  filename         = data.archive_file.edge[each.key].output_path
  source_code_hash = data.archive_file.edge[each.key].output_base64sha256
  publish          = true # CloudFront takes a version, not the function as it changes
  timeout          = 5    # the most a function may take before a request is looked up
  memory_size      = 128
}

# ---- what is given out

resource "aws_s3_bucket" "site" {
  bucket        = "duplex-voice-site-${local.account}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "site" {
  bucket                  = aws_s3_bucket.site.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Read by the two distributions and by nothing else.
resource "aws_s3_bucket_policy" "site" {
  bucket = aws_s3_bucket.site.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [for key, made in aws_cloudfront_distribution.site : {
      Effect    = "Allow"
      Principal = { Service = "cloudfront.amazonaws.com" }
      Action    = "s3:GetObject"
      Resource  = "${aws_s3_bucket.site.arn}/${local.sites[key].path}/*"
      Condition = { StringEquals = { "AWS:SourceArn" = made.arn } }
    }]
  })
}

resource "aws_cloudfront_origin_access_control" "site" {
  name                              = "duplex-voice-site"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# As duplex_voice/pages.py answers a page it gives out itself (POLICY, which a test holds this to).
resource "aws_cloudfront_response_headers_policy" "pages" {
  name = "duplex-voice-pages"
  security_headers_config {
    content_security_policy {
      content_security_policy = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; media-src 'self' data: blob:; connect-src 'self'; worker-src 'none'; webrtc 'block'; base-uri 'none'; form-action 'none'"
      override                = true
    }
    content_type_options {
      override = true
    }
    referrer_policy {
      referrer_policy = "no-referrer"
      override        = true
    }
  }
}

# The app's page is come back to with a code in its address (web/src/direct.ts): what it asks for then does not
# say where from.
resource "aws_cloudfront_response_headers_policy" "app" {
  name = "duplex-voice-app"
  security_headers_config {
    # What the page may load and reach, as the app's own server says it (duplex_voice/server.py, policy): its own
    # files; Cognito, the Runtime and the bucket of the conversations' files; in its frame the conversations'
    # pages, which pass through the sign-in page on their way in, and nothing at its own origin; and the page
    # itself in nobody's frame.
    content_security_policy {
      content_security_policy = join("; ", [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' ${local.files_origin}",
        "connect-src 'self' https://cognito-idp.${var.region}.amazonaws.com https://bedrock-agentcore.${var.region}.amazonaws.com wss://bedrock-agentcore.${var.region}.amazonaws.com ${local.files_origin} https://${local.auth_host}",
        "frame-src https://${local.sites.inner.host} https://${local.auth_host}",
        "worker-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
      ])
      override = true
    }
    content_type_options {
      override = true
    }
    referrer_policy {
      referrer_policy = "no-referrer"
      override        = true
    }
  }
}

data "aws_cloudfront_cache_policy" "none" {
  name = "Managed-CachingDisabled"
}

resource "aws_cloudfront_distribution" "site" {
  for_each            = local.sites
  enabled             = true
  comment             = "duplex-voice ${each.key}: ${each.value.host}"
  aliases             = [each.value.host]
  default_root_object = "index.html"
  price_class         = "PriceClass_200"
  http_version        = "http2and3"
  is_ipv6_enabled     = true

  origin {
    origin_id                = "bucket"
    domain_name              = aws_s3_bucket.site.bucket_regional_domain_name
    origin_path              = "/${each.value.path}"
    origin_access_control_id = aws_cloudfront_origin_access_control.site.id
  }

  default_cache_behavior {
    target_origin_id       = "bucket"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.none.id # what is given out depends on who asks
    compress               = true
    # The inner site's pages are written in conversations: answered with what this app's own server gives them.
    # The app's page: see the policy.
    response_headers_policy_id = each.key == "inner" ? aws_cloudfront_response_headers_policy.pages.id : aws_cloudfront_response_headers_policy.app.id

    lambda_function_association {
      event_type = "viewer-request"
      lambda_arn = aws_lambda_function.edge[each.key].qualified_arn
    }
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    acm_certificate_arn      = aws_acm_certificate_validation.site.certificate_arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
}

# ---- names

resource "aws_route53_record" "site" {
  for_each = { for pair in setproduct(keys(local.sites), ["A", "AAAA"]) : "${pair[0]} ${pair[1]}" => pair }
  zone_id  = aws_route53_zone.site.zone_id
  name     = local.sites[each.value[0]].host
  type     = each.value[1]
  alias {
    name                   = aws_cloudfront_distribution.site[each.value[0]].domain_name
    zone_id                = aws_cloudfront_distribution.site[each.value[0]].hosted_zone_id
    evaluate_target_health = false
  }
}

# The domain itself, which Cognito wants to resolve before it takes auth. of it: nothing is given out there (the
# distribution does not answer to the name).
resource "aws_route53_record" "apex" {
  zone_id = aws_route53_zone.site.zone_id
  name    = var.site_domain
  type    = "A"
  alias {
    name                   = aws_cloudfront_distribution.site["outer"].domain_name
    zone_id                = aws_cloudfront_distribution.site["outer"].hosted_zone_id
    evaluate_target_health = false
  }
}

resource "aws_route53_record" "auth" {
  zone_id = aws_route53_zone.site.zone_id
  name    = local.auth_host
  type    = "A"
  alias {
    name                   = aws_cognito_user_pool_domain.site.cloudfront_distribution
    zone_id                = aws_cognito_user_pool_domain.site.cloudfront_distribution_zone_id
    evaluate_target_health = false
  }
}

output "site_name_servers" {
  description = "What the zone above site_domain hands the domain over to: an NS record there, of these."
  value       = aws_route53_zone.site.name_servers
}

# What the app's page is built with and put out by (scripts/build_page.sh, deploy/site.sh).
output "site" {
  value = {
    login  = "https://${local.auth_host}"
    pages  = "https://${local.sites.inner.host}"
    bucket = "s3://${aws_s3_bucket.site.bucket}/${local.sites.outer.path}"
  }
}

output "site_urls" {
  value = { for key, one in local.sites : key => "https://${one.host}/" }
}
