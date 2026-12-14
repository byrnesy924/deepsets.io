# The scraper (docs/web_scraper_design.md, stage 4): Step Functions runs the same three steps as
# a local `uv run python -m src.scrapers.cli run`, writing bronze to the private bucket.
#
#   EventBridge Scheduler (daily, 03:00 London)──► state machine deepsets-scraper
#     platforms ONE AT A TIME, within ONE request budget (default 100) shared across them:
#       plan   Lambda: list the platform's sets, choose its share of pages (bronze/runs/…/_work)
#       loop:  Wait 10 s ──► fetch Lambda (one page ──► bronze/html)  until done, refused or
#              the site's access limit (401/206/429: stop at the first one)
#       commit Lambda: parse, tables, quality checks, _manifest.json (raises if quality fails;
#              a limit stop still commits the pages fetched before it)
#     a platform not committed, or the access limit hit ──► the rest are skipped, the execution
#     fails ──► alarm ──► deepsets-alerts email
#
# Why a budget: 1001tracklists answers ~48 set pages per visitor, then 401/206 for 2-8 hours
# (fetch timeline of run 20261208T230651Z). Budget 100: anonymously a run stops at that limit
# (one 401, no retries, pages kept, SiteLimitReached alert); a logged-in account may allow 100.
#
# Build the package first:  uv run python -m src.build_scraper_lambda
# Run by hand (no schedule needed):
#   aws stepfunctions start-execution --state-machine-arn <scraper_state_machine_arn output> \
#     --input '{"platforms": ["BoilerRoom"], "budget": 100}'
#
# Cost (100 requests a day): ~600 state transitions a day, ~18,000 a month ($0.025 per 1,000,
# 4,000 a month free: ~$0.35 a month) and ~600 GB-s of Lambda a month (400,000 free). Wait
# states cost nothing while waiting. 1 alarm (10 free).

variable "scraper_package" {
  description = "Scraper Lambda zip, relative to this folder (src/build_scraper_lambda.py)."
  type        = string
  default     = "../../build/scraper-lambda.zip"
}

variable "scraper_platforms" {
  description = "Platforms the schedule scrapes, in order (names from src/scrapers/platforms.py)."
  type        = list(string)
  # BoilerRoom only until its backfill is done (~50 pages a day); then add, in order:
  # "Mixmag", "HOR", "ADE", "TheLotRadio", "KioskRadio".
  default = ["BoilerRoom"]
}

variable "scraper_budget" {
  description = "Requests to 1001tracklists per scheduled run, shared across the platforms (listings included). The site allows ~48 set pages per visitor before refusing for hours."
  type        = number
  default     = 100
}

variable "scraper_schedule_enabled" {
  description = "Run daily. On since 2026-12-14 (1001tracklists agreed; scraper design, open decision 5)."
  type        = bool
  default     = true
}

locals {
  scraper_name = "deepsets-scraper"
  scraper_steps = {
    plan   = { memory = 1024, timeout = 300 } # reads every committed run of the platform
    fetch  = { memory = 512, timeout = 420 }  # one page; worst case ~330 s: 4 x 30 s requests + 210 s back-off
    commit = { memory = 1024, timeout = 600 } # parses the run's pages (up to ~100 a day)
  }
  crawl_delay_seconds = 10 # robots.txt asks for 8; the client adds up to 4 more if reused warm
  # Ceiling on all three roles below, since CI can write their policies
  # (infra/account/github_scraper_deployer.tf: apply that first).
  scraper_boundary_arn = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/${local.scraper_name}-boundary"
  # The project account's session cookie (1001tracklists agreed, 2026-12-10), a SecureString
  # encrypted with the AWS-managed aws/ssm key. Created and renewed BY HAND (runbook S), not
  # here: an aws_ssm_parameter resource would copy the value into the state file.
  scraper_cookie_parameter     = "/deepsets/scraper/1001tracklists-cookie"
  scraper_cookie_parameter_arn = "arn:aws:ssm:eu-west-2:${data.aws_caller_identity.current.account_id}:parameter${local.scraper_cookie_parameter}"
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
  statement {
    sid       = "ReadCookie" # this one parameter, nothing else in Parameter Store
    actions   = ["ssm:GetParameter"]
    resources = [local.scraper_cookie_parameter_arn]
  }
  statement {
    sid       = "DecryptCookie" # only through SSM, only for that parameter
    actions   = ["kms:Decrypt"]
    resources = ["*"] # the aws/ssm key; the conditions pin it to the parameter
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.eu-west-2.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:PARAMETER_ARN"
      values   = [local.scraper_cookie_parameter_arn]
    }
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
    variables = {
      BRONZE_BUCKET    = aws_s3_bucket.private.bucket
      COOKIE_PARAMETER = local.scraper_cookie_parameter # missing parameter = anonymous
    }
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
  # Pages this platform may fetch: an even share of the budget left, minus its listing request
  # (src/scrapers/cli.py platform_cap; unused shares roll forward to later platforms).
  platform_cap = "$floor($budget / ($count($platforms) - $i)) - 1"

  # A failed platform is recorded and stops the rest (a broken run or a refusing site is no
  # reason to keep asking); the execution then fails, which fires the alarm.
  platform_failed = [{
    ErrorEquals = ["States.ALL"]
    Assign = {
      results = "{% $append($results, [{'platform': $platforms[$i], 'committed': false, 'error': $states.errorOutput.Error, 'cause': $states.errorOutput.Cause}]) %}"
      i       = "{% $i + 1 %}"
      stop    = true
    }
    Next = "NextPlatform"
  }]

  scraper_definition = {
    Comment       = "Scrape platforms in turn within one request budget: plan, fetch one page at a time, commit."
    QueryLanguage = "JSONata"
    StartAt       = "Start"
    States = {
      # Workflow variables carry the budget from platform to platform (a Map can't).
      Start = {
        Type = "Pass"
        Assign = {
          platforms = "{% $states.input.platforms %}"
          budget    = "{% $exists($states.input.budget) ? $states.input.budget : ${var.scraper_budget} %}"
          i         = 0
          results   = []
          stop      = false
        }
        Next = "NextPlatform"
      }
      NextPlatform = {
        Type = "Choice"
        Choices = [
          { Condition = "{% $stop or $i >= $count($platforms) %}", Next = "Report" },
          { Condition = "{% ${local.platform_cap} < 1 %}", Next = "SkipPlatform" },
        ]
        Default = "Plan"
      }
      SkipPlatform = {
        Type   = "Pass" # its share is used up; later platforms get a larger share
        Assign = { i = "{% $i + 1 %}" }
        Next   = "NextPlatform"
      }
      Plan = {
        Type     = "Task"
        Resource = "arn:aws:states:::lambda:invoke"
        Arguments = {
          FunctionName = aws_lambda_function.scraper["plan"].arn
          Payload      = "{% {'platform': $platforms[$i], 'max_fetches': ${local.platform_cap}} %}"
        }
        Output = "{% $states.result.Payload %}"
        Retry  = local.lambda_retry
        Catch  = local.platform_failed
        Next   = "MorePages"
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
      # Commits what was fetched, also when the run stopped at the site's access limit; that
      # stops the remaining platforms (the limit is per visitor, not per platform).
      Commit = {
        Type      = "Task"
        Resource  = "arn:aws:states:::lambda:invoke"
        Arguments = { FunctionName = aws_lambda_function.scraper["commit"].arn, Payload = "{% $states.input %}" }
        Output    = "{% $states.result.Payload %}"
        Assign = {
          results = "{% $append($results, [$states.result.Payload]) %}"
          budget  = "{% $budget - $states.result.Payload.requests %}"
          stop    = "{% $boolean($states.result.Payload.limitReached) %}"
          i       = "{% $i + 1 %}"
        }
        Retry = local.lambda_retry
        Catch = local.platform_failed
        Next  = "NextPlatform"
      }
      Report = {
        Type = "Choice"
        Choices = [
          { Condition = "{% $count($results[committed = false]) > 0 %}", Next = "SomePlatformsFailed" },
          { Condition = "{% $stop %}", Next = "SiteLimitReached" },
        ]
        Default = "Done"
      }
      SomePlatformsFailed = {
        Type  = "Fail"
        Error = "PlatformsNotCommitted"
        Cause = "{% $string($results[committed = false]) %}"
      }
      # The pages before the limit are committed; failing the execution is just the alert.
      SiteLimitReached = {
        Type  = "Fail"
        Error = "SiteLimitReached"
        Cause = "{% $string($results[$boolean(limitReached)]) %}"
      }
      Done = {
        Type   = "Succeed"
        Output = "{% {'results': $results, 'budgetLeft': $budget} %}"
      }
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

# --- Daily schedule (on: scraper_schedule_enabled) ---------------------------------------------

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
  name                         = "${local.scraper_name}-daily"
  state                        = var.scraper_schedule_enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = "cron(0 3 * * ? *)" # 03:00 London every day, a quiet hour
  schedule_expression_timezone = "Europe/London"
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_sfn_state_machine.scraper.arn
    role_arn = aws_iam_role.scraper_scheduler.arn
    input    = jsonencode({ platforms = var.scraper_platforms, budget = var.scraper_budget })
    retry_policy {
      maximum_retry_attempts = 0 # a missed day is picked up by the next day's recheck rules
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
