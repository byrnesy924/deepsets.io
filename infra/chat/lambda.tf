# The chat Lambda: FastAPI behind the Lambda Web Adapter, streaming over a Function URL.
#
#   Worker (map.deepsets.io/api/*) ──X-Origin-Secret──► Function URL ──► Lambda (run.sh → uvicorn)
#
# The URL is public by AWS's definition (auth NONE: the Worker can't sign AWS requests), so the
# app itself refuses any request without the origin secret (403). Cost: free tier covers
# 1M requests and 400,000 GB-seconds a month; arm64 is ~20% cheaper than x86.

data "aws_caller_identity" "current" {}

locals {
  name   = "deepsets-chat"
  region = "eu-west-2"
  # Lambda Web Adapter (github.com/aws/aws-lambda-web-adapter, README "Zip Packages"), layer
  # version 30 checked 2026-12-06. A newer version is a deliberate change: bump, plan, test.
  web_adapter_layer = "arn:aws:lambda:${local.region}:753240598075:layer:LambdaAdapterLayerArm64:30"
  secret_arn        = "arn:aws:ssm:${local.region}:${data.aws_caller_identity.current.account_id}:parameter${var.origin_secret_parameter}"
  anthropic_key_arn = "arn:aws:ssm:${local.region}:${data.aws_caller_identity.current.account_id}:parameter${var.anthropic_key_parameter}"
  # The private bucket (infra/pipeline/main.tf). The chat reads only the gold file that
  # src/export_chat_sets.py writes under gold/chat/ (capped by the boundary's ChatSetsRead).
  private_bucket = "boiler-room-data-${data.aws_caller_identity.current.account_id}"
}

# Logs kept 14 days, then deleted (log storage is the cost that grows quietly).
resource "aws_cloudwatch_log_group" "chat" {
  name              = "/aws/lambda/${local.name}"
  retention_in_days = 14
}

# --- Role: what the Lambda may do ---------------------------------------------------------

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "chat" {
  name               = local.name
  assume_role_policy = data.aws_iam_policy_document.assume.json
  # The ceiling (infra/account/github_chat_deployer.tf): CI may edit this role's inline policy
  # below, but the Lambda can never do more than the boundary allows. Attached by a local apply;
  # CI is denied changing or removing it.
  permissions_boundary = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/${local.name}-boundary"
}

data "aws_iam_policy_document" "chat" {
  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.chat.arn}:*"]
  }
  statement {
    sid       = "ReadOriginSecret" # SecureString with the AWS-managed key: no kms grant needed
    actions   = ["ssm:GetParameter"]
    resources = [local.secret_arn]
  }
  statement {
    sid       = "ReadAnthropicKey" # same: AWS-managed key, no kms grant; must stay inside the boundary
    actions   = ["ssm:GetParameter"]
    resources = [local.anthropic_key_arn]
  }
  statement {
    sid       = "LimitsAndFeedback" # atomic counters (UpdateItem), spend check, feedback (Put)
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:PutItem"]
    resources = [aws_dynamodb_table.chat.arn]
  }
  statement {
    sid       = "ReadChatSets" # SSE-S3 bucket: no kms grant needed; no ListBucket (known keys)
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${local.private_bucket}/gold/chat/*"]
  }
  statement {
    sid     = "InvokeHaiku" # must stay inside the boundary (infra/account/github_chat_deployer.tf)
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:aws:bedrock:eu-*::foundation-model/anthropic.claude-haiku-*",
      "arn:aws:bedrock:${local.region}:${data.aws_caller_identity.current.account_id}:inference-profile/eu.anthropic.claude-haiku-*",
    ]
  }
}

resource "aws_iam_role_policy" "chat" {
  name   = "chat"
  role   = aws_iam_role.chat.id
  policy = data.aws_iam_policy_document.chat.json
}

# --- Function -----------------------------------------------------------------------------

resource "aws_lambda_function" "chat" {
  function_name    = local.name
  role             = aws_iam_role.chat.arn
  filename         = "${path.module}/${var.package}"
  source_code_hash = filebase64sha256("${path.module}/${var.package}") # redeploy only on change
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "run.sh" # started by the adapter (AWS_LAMBDA_EXEC_WRAPPER)
  layers           = [local.web_adapter_layer]
  memory_size      = 512 # also buys CPU: parsing the graph JSON on a cold start
  timeout          = 120 # one chat turn; the Function URL streams up to the timeout

  # At most this many at once (spend guard 3 of 3, with the per-visitor limit and the daily cap).
  reserved_concurrent_executions = var.max_concurrency

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.chat.name
  }

  environment {
    variables = {
      AWS_LAMBDA_EXEC_WRAPPER      = "/opt/bootstrap"  # hand start-up to the web adapter
      AWS_LWA_INVOKE_MODE          = "response_stream" # stream, don't buffer the response
      AWS_LWA_PORT                 = "8080"
      AWS_LWA_READINESS_CHECK_PATH = "/healthz"
      CHAT_CORE                    = var.chat_core
      CHAT_TABLE                   = aws_dynamodb_table.chat.name
      CHAT_ORIGIN_SECRET_PARAM     = var.origin_secret_parameter
      ANTHROPIC_API_KEY_PARAM      = var.anthropic_key_parameter
      CHAT_GRAPH_BASE_URL          = "https://map.deepsets.io/graph/v1/"
      CHAT_SETS_BUCKET             = local.private_bucket
      CHAT_RATE_PER_MINUTE         = tostring(var.rate_per_minute)
      CHAT_RATE_PER_DAY            = tostring(var.rate_per_day)
      CHAT_FEEDBACK_PER_MINUTE     = tostring(var.feedback_per_minute)
      CHAT_DAILY_CAP_USD           = tostring(var.daily_cap_usd)
      CHAT_PRICE_INPUT_PER_MTOK    = tostring(var.price_input_per_mtok)
      CHAT_PRICE_OUTPUT_PER_MTOK   = tostring(var.price_output_per_mtok)
      CHAT_OFF_TOPIC_LOCKOUT       = var.off_topic_lockout ? "on" : "off"
      CHAT_OFF_TOPIC_LIMIT         = tostring(var.off_topic_limit)
      CHAT_LOCKOUT_HOURS           = tostring(var.lockout_hours)
    }
  }

  depends_on = [aws_iam_role_policy.chat, aws_cloudwatch_log_group.chat]
}

# --- Function URL -------------------------------------------------------------------------

resource "aws_lambda_function_url" "chat" {
  function_name      = aws_lambda_function.chat.function_name
  authorization_type = "NONE"
  invoke_mode        = "RESPONSE_STREAM"
}

# Since October 2025 a public (auth NONE) URL needs two resource-policy statements, and the API
# (unlike the console) doesn't add them: invoke the URL, and invoke the function, but the second
# ONLY via the URL. Without that condition, any AWS account could call the function directly.
resource "aws_lambda_permission" "url" {
  statement_id           = "FunctionURLAllowPublicAccess"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.chat.function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "invoke_via_url" {
  statement_id             = "FunctionURLInvokeAllowPublicAccess"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.chat.function_name
  principal                = "*"
  invoked_via_function_url = true
}
