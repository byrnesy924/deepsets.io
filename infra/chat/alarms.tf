# Chat alarms (backend build plan 5.3). Each emails through the account's alerts topic
# (infra/account/alerts.tf) when it goes into ALARM, and again when it recovers (OK).
#
#   deepsets-chat-errors        the Lambda itself failed: crash, timeout, start-up failure
#   deepsets-chat-failed-turns  turns answered with an `error` event (model or core failures)
#   deepsets-chat-throttles     the concurrency ceiling turned visitors away
#   deepsets-chat-spend         model spend in the last 24 h passed 80% of the daily cap
#   deepsets-chat-model-unavailable  the model can't be used: Anthropic credit gone or key rejected
#
# "Missing data" means no traffic, which is fine: treated as not breaching.
# Cost: free tier covers 10 alarms; these are 5.

data "aws_sns_topic" "alerts" {
  name = "deepsets-alerts"
}

locals {
  alarm_actions = [data.aws_sns_topic.alerts.arn]
  runbook       = "Runbook: docs/pipeline_map.md, section F (logs: aws logs tail /aws/lambda/${local.name})."
}

resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "${local.name}-errors"
  alarm_description   = "The chat Lambda failed (crash, timeout or start-up). ${local.runbook}"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.chat.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

# From the per-turn log line (EMF, src/chat/telemetry.py). Three in 15 minutes, not one: a single
# failed model call is normal noise; a run of them means the model or the core is broken.
resource "aws_cloudwatch_metric_alarm" "failed_turns" {
  alarm_name          = "${local.name}-failed-turns"
  alarm_description   = "3+ chat turns ended in an error within 15 minutes. ${local.runbook}"
  namespace           = "Deepsets/Chat"
  metric_name         = "FailedTurns"
  statistic           = "Sum"
  period              = 900
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 3
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "throttles" {
  alarm_name          = "${local.name}-throttles"
  alarm_description   = "Visitors were turned away: more chats at once than max_concurrency allows. ${local.runbook}"
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  dimensions          = { FunctionName = aws_lambda_function.chat.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

# A rolling 24-hour window (CloudWatch can't align to UTC midnight like the cap does), so it can
# fire a little early or late relative to the cap's day; its job is "spend is high", early.
resource "aws_cloudwatch_metric_alarm" "spend" {
  alarm_name          = "${local.name}-spend"
  alarm_description   = "Chat model spend in the last 24 h passed 80% of the daily cap (${var.daily_cap_usd} USD). ${local.runbook}"
  namespace           = "Deepsets/Chat"
  metric_name         = "CostMicros"
  statistic           = "Sum"
  period              = 86400 # one day: the longest an alarm period can be
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.daily_cap_usd * 0.8 * 1000000 # micro-dollars
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

# One turn is enough: the visitor already sees "the chat is currently unavailable" and nothing
# fixes itself. Needs the owner to top up Anthropic credit or fix the key (docs/pipeline_map.md F).
# From the ModelUnavailable metric in the per-turn EMF line (src/chat/telemetry.py).
resource "aws_cloudwatch_metric_alarm" "model_unavailable" {
  alarm_name          = "${local.name}-model-unavailable"
  alarm_description   = "The chat can't reach the model: Anthropic credit used up, or the API key was rejected. Top up at console.anthropic.com or rotate the key. ${local.runbook}"
  namespace           = "Deepsets/Chat"
  metric_name         = "ModelUnavailable"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}
