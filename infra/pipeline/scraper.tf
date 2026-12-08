# The scraper (docs/web_scraper_design.md, stage 4): Step Functions runs the same three steps as
# a local `uv run python -m src.scrapers.cli run`, writing bronze to the private bucket.
#
#   EventBridge Scheduler (weekly, created DISABLED) ──► state machine deepsets-scraper
#     Map over platforms, ONE AT A TIME (one site, one crawl delay):
#       plan   Lambda: list the platform's sets, choose what to fetch  (bronze/runs/…/_work)
#       loop:  Wait 10 s ──► fetch Lambda (one page ──► bronze/html)  until done or refused
#       commit Lambda: parse, tables, quality checks, _manifest.json (raises if quality fails)
#     any platform not committed ──► the execution fails ──► alarm ──► deepsets-alerts email
#
# Build the package first:  uv run python -m src.build_scraper_lambda
# Run by hand (no schedule needed):
#   aws stepfunctions start-execution --state-machine-arn <scraper_state_machine_arn output> \
#     --input '{"platforms": ["BoilerRoom"], "max_fetches": 5}'
#
# Cost (6 platforms x 150 pages a week): ~3,000 state transitions ($0.025 per 1,000, 4,000 a
# month free) and ~1,800 GB-s of Lambda (400,000 free): about $0.10 a run, mostly free tier.
# Wait states cost nothing while waiting. 1 alarm (10 free).

variable "scraper_package" {
  description = "Scraper Lambda zip, relative to this folder (src/build_scraper_lambda.py)."
  type        = string
  default     = "../../build/scraper-lambda.zip"
}

variable "scraper_platforms" {
  description = "Platforms the schedule scrapes, in order (names from src/scrapers/platforms.py)."
  type        = list(string)
  default     = ["BoilerRoom", "Mixmag", "HOR", "ADE", "TheLotRadio", "KioskRadio"]
}

variable "scraper_max_fetches" {
  description = "Pages per platform per scheduled run (the recheck cap). Keep platforms x this under ~2,500: a Standard execution holds 25,000 history events, ~9 per page."
  type        = number
  default     = 150
}

variable "scraper_schedule_enabled" {
  description = "Run weekly. Off until 1001tracklists has been asked (scraper design, open decision 5)."
  type        = bool
  default     = false
}

locals {
  scraper_name = "deepsets-scraper"
  scraper_steps = {
    plan   = { memory = 1024, timeout = 300 } # reads every committed run of the platform
    fetch  = { memory = 512, timeout = 420 }  # one page; worst case ~330 s: 4 x 30 s requests + 210 s back-off
    commit = { memory = 1024, timeout = 600 } # parses up to max_fetches pages
  }
  crawl_delay_seconds = 10 # robots.txt asks for 8; the client adds up to 4 more if reused warm
  # Ceiling on all three roles below, since CI can write their policies
  # (infra/account/github_scraper_deployer.tf: apply that first).
  scraper_boundary_arn = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/${local.scraper_name}-boundary"
}

# --- Package: Lambda takes zips over 50 MB only from S3 -------------------------------------

resource "aws_s3_object" "scraper_package" {
  bucket      = aws_s3_bucket.private.id
  key         = "artifacts/scraper-lambda.zip"
  source      = "${path.module}/${var.scraper_package}"
  source_hash = filebase64sha256("${path.module}/${var.scraper_package}") # re-upload on change
}

# --- Lambda role: bronze only ----------------------------------------------------------------

resource "aws_cloudwatch_log_group" "scraper" {
  for_each          = local.scraper_steps
  name              = "/aws/lambda/${local.scraper_name}-${each.key}"
  retention_in_days = 14
}

data "aws_iam_policy_document" "scraper_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
    # No aws:SourceAccount condition (unlike the Step Functions / Scheduler roles): Lambda is not
    # documented to send it for execution roles, and attaching the role needs iam:PassRole here.
  }
}

resource "aws_iam_role" "scraper" {
  name                 = local.scraper_name
  assume_role_policy   = data.aws_iam_policy_document.scraper_assume.json
  permissions_boundary = local.scraper_boundary_arn
}

data "aws_iam_policy_document" "scraper" {
  statement {
    sid       = "ReadWriteBronze" # pages are never overwritten: the code checks before writing
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.private.arn}/bronze/*"]
  }
  statement {
    # Unconditioned on purpose: without s3:ListBucket on the bucket, reading a missing key
    # returns 403 instead of 404, and the bronze store relies on "missing" (S3Storage.get).
    # Exposes key names only (silver/, web-state/), never their contents.
    sid       = "ListBucket"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.private.arn]
  }
  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [for g in aws_cloudwatch_log_group.scraper : "${g.arn}:*"]
  }
}

resource "aws_iam_role_policy" "scraper" {
  name   = "scraper"
  role   = aws_iam_role.scraper.id
  policy = data.aws_iam_policy_document.scraper.json
}

# --- The three Lambdas (one package) -----------------------------------------------------------

resource "aws_lambda_function" "scraper" {
  for_each          = local.scraper_steps
  function_name     = "${local.scraper_name}-${each.key}"
  role              = aws_iam_role.scraper.arn
  s3_bucket         = aws_s3_object.scraper_package.bucket
  s3_key            = aws_s3_object.scraper_package.key
  s3_object_version = aws_s3_object.scraper_package.version_id # the bucket is versioned
  source_code_hash  = filebase64sha256("${path.module}/${var.scraper_package}")
  handler           = "src.scrapers.aws_lambda.${each.key}"
  runtime           = "python3.13" # must match PYTHON_VERSION in src/build_scraper_lambda.py
  architectures     = ["arm64"]
  memory_size       = each.value.memory
  timeout           = each.value.timeout

  environment {
    variables = { BRONZE_BUCKET = aws_s3_bucket.private.bucket }
  }
  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.scraper[each.key].name
  }
  depends_on = [aws_iam_role_policy.scraper, aws_cloudwatch_log_group.scraper]
}

# --- State machine -----------------------------------------------------------------------------

locals {
  lambda_retry = [{
    ErrorEquals = [
      "Lambda.ServiceException", "Lambda.AWSLambdaException", "Lambda.SdkClientException",
      "Lambda.TooManyRequestsException",
    ]
    IntervalSeconds = 2
    MaxAttempts     = 3
    BackoffRate     = 2
  }]
  # A failed platform is recorded and the next one still runs; the execution fails at the end.
  platform_failed = [{
    ErrorEquals = ["States.ALL"]
    Next        = "PlatformFailed"
    Output = {
      platform  = "{% $states.input.platform %}"
      committed = false
      error     = "{% $states.errorOutput.Error %}"
      cause     = "{% $states.errorOutput.Cause %}"
    }
  }]

  scraper_definition = {
    Comment       = "Scrape each platform in turn: plan, fetch one page at a time, commit."
    QueryLanguage = "JSONata"
    StartAt       = "Platforms"
    States = {
      Platforms = {
        Type           = "Map"
        Items          = "{% $states.input.platforms %}"
        MaxConcurrency = 1 # never two platforms at once: they share one site
        ItemSelector = {
          platform    = "{% $states.context.Map.Item.Value %}"
          max_fetches = "{% $exists($states.input.max_fetches) ? $states.input.max_fetches : ${var.scraper_max_fetches} %}"
        }
        ItemProcessor = {
          ProcessorConfig = { Mode = "INLINE" }
          StartAt         = "Plan"
          States = {
            Plan = {
              Type      = "Task"
              Resource  = "arn:aws:states:::lambda:invoke"
              Arguments = { FunctionName = aws_lambda_function.scraper["plan"].arn, Payload = "{% $states.input %}" }
              Output    = "{% $states.result.Payload %}"
              Retry     = local.lambda_retry
              Catch     = local.platform_failed
              Next      = "MorePages"
            }
            MorePages = {
              Type    = "Choice"
              Choices = [{ Condition = "{% $states.input.done %}", Next = "Commit" }]
              Default = "CrawlDelay"
            }
            CrawlDelay = {
              Type    = "Wait"
              Seconds = local.crawl_delay_seconds
              Next    = "Fetch"
            }
            Fetch = {
              Type      = "Task"
              Resource  = "arn:aws:states:::lambda:invoke"
              Arguments = { FunctionName = aws_lambda_function.scraper["fetch"].arn, Payload = "{% $states.input %}" }
              Output    = "{% $states.result.Payload %}"
              Retry     = local.lambda_retry
              Catch     = local.platform_failed
              Next      = "MorePages"
            }
            Commit = {
              Type      = "Task"
              Resource  = "arn:aws:states:::lambda:invoke"
              Arguments = { FunctionName = aws_lambda_function.scraper["commit"].arn, Payload = "{% $states.input %}" }
              Output    = "{% $states.result.Payload %}"
              Retry     = local.lambda_retry
              Catch     = local.platform_failed
              End       = true
            }
            PlatformFailed = { Type = "Pass", End = true }
          }
        }
        Next = "AllCommitted"
      }
      AllCommitted = {
        Type = "Choice"
        Choices = [{
          Condition = "{% $count($states.input[committed = false]) > 0 %}"
          Next      = "SomePlatformsFailed"
        }]
        Default = "Done"
      }
      SomePlatformsFailed = {
        Type  = "Fail"
        Error = "PlatformsNotCommitted"
        Cause = "{% $string($states.input[committed = false]) %}"
      }
      Done = { Type = "Succeed" }
    }
  }
}

data "aws_iam_policy_document" "scraper_sfn_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "scraper_sfn" {
  name                 = "${local.scraper_name}-sfn"
  assume_role_policy   = data.aws_iam_policy_document.scraper_sfn_assume.json
  permissions_boundary = local.scraper_boundary_arn
}

data "aws_iam_policy_document" "scraper_sfn" {
  statement {
    sid     = "InvokeScraperSteps"
    actions = ["lambda:InvokeFunction"]
    resources = flatten([
      for f in aws_lambda_function.scraper : [f.arn, "${f.arn}:*"]
    ])
  }
}

resource "aws_iam_role_policy" "scraper_sfn" {
  name   = "invoke-scraper"
  role   = aws_iam_role.scraper_sfn.id
  policy = data.aws_iam_policy_document.scraper_sfn.json
}

# No CloudWatch Logs for the state machine: the execution history (90 days, free) shows every
# step's input and output, and the Lambdas log the detail.
resource "aws_sfn_state_machine" "scraper" {
  name       = local.scraper_name
  type       = "STANDARD" # runs for hours (Express stops at 5 minutes)
  role_arn   = aws_iam_role.scraper_sfn.arn
  definition = jsonencode(local.scraper_definition)
  depends_on = [aws_iam_role_policy.scraper_sfn]
}

# --- Weekly schedule (created disabled) ----------------------------------------------------------

data "aws_iam_policy_document" "scraper_scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "scraper_scheduler" {
  name                 = "${local.scraper_name}-scheduler"
  assume_role_policy   = data.aws_iam_policy_document.scraper_scheduler_assume.json
  permissions_boundary = local.scraper_boundary_arn
}

resource "aws_iam_role_policy" "scraper_scheduler" {
  name = "start-scraper"
  role = aws_iam_role.scraper_scheduler.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "states:StartExecution", Resource = aws_sfn_state_machine.scraper.arn }]
  })
}

resource "aws_scheduler_schedule" "scraper" {
  name                         = "${local.scraper_name}-weekly"
  state                        = var.scraper_schedule_enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = "cron(0 3 ? * MON *)" # Monday 03:00 London, a quiet hour
  schedule_expression_timezone = "Europe/London"
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_sfn_state_machine.scraper.arn
    role_arn = aws_iam_role.scraper_scheduler.arn
    input    = jsonencode({ platforms = var.scraper_platforms, max_fetches = var.scraper_max_fetches })
    retry_policy {
      maximum_retry_attempts = 0 # a missed week is picked up by next week's recheck rules
    }
  }
}

# --- Alarm: any execution that didn't succeed emails deepsets-alerts ----------------------------

data "aws_sns_topic" "alerts" {
  name = "deepsets-alerts" # infra/account/alerts.tf
}

resource "aws_cloudwatch_metric_alarm" "scraper_failed" {
  alarm_name          = "${local.scraper_name}-failed"
  alarm_description   = "A scraper execution failed (a platform not committed: quality failed, or the site refusing us). Runbook: docs/pipeline_map.md, scraper section; the execution's history names the platform and its failed checks."
  namespace           = "AWS/States"
  metric_name         = "ExecutionsFailed"
  dimensions          = { StateMachineArn = aws_sfn_state_machine.scraper.arn }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching" # no run this hour is normal
  alarm_actions       = [data.aws_sns_topic.alerts.arn]
  ok_actions          = [data.aws_sns_topic.alerts.arn]
}

output "scraper_state_machine_arn" {
  value = aws_sfn_state_machine.scraper.arn
}
