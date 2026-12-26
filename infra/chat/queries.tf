# Saved CloudWatch Logs Insights queries (backend build plan 5.7): CloudWatch -> Logs Insights ->
# Saved queries -> "deepsets-chat/...". Built on the per-turn JSON line (src/chat/telemetry.py):
# Insights turns its keys (outcome, durationMs, CostMicros, ...) into fields automatically.
#
# Cost: $0.005 per GB scanned; a month of this chat's logs is a few MB, so effectively free.
# Logs are kept 14 days, so these see at most the last two weeks.

locals {
  query_logs = [aws_cloudwatch_log_group.chat.name]
}

# The monthly-review numbers: how much the chat was used, how often it failed, what it cost.
resource "aws_cloudwatch_query_definition" "turns_per_day" {
  name            = "${local.name}/turns-and-cost-per-day"
  log_group_names = local.query_logs
  query_string    = <<-EOT
    filter event = "chat_turn"
    | stats count(*) as turns,
            sum(FailedTurns) as failed,
            sum(CostMicros) / 1000000 as usd,
            avg(durationMs) as avg_ms,
            sum(inputTokens) as input_tokens,
            sum(outputTokens) as output_tokens
      by bin(1d) as day
    | sort day desc
  EOT
}

# "The chat feels slow": the slowest recent turns, with what they cost and how they ended.
resource "aws_cloudwatch_query_definition" "slowest_turns" {
  name            = "${local.name}/slowest-turns"
  log_group_names = local.query_logs
  query_string    = <<-EOT
    filter event = "chat_turn"
    | fields @timestamp, messageId, outcome, stopReason, durationMs, inputTokens, outputTokens, CostMicros
    | sort durationMs desc
    | limit 20
  EOT
}

# After a deepsets-chat-failed-turns alarm: which errors, how many, when.
resource "aws_cloudwatch_query_definition" "failed_turns" {
  name            = "${local.name}/failed-turns"
  log_group_names = local.query_logs
  query_string    = <<-EOT
    filter event = "chat_turn" and outcome = "error"
    | stats count(*) as turns by errorCode, bin(1h) as hour
    | sort hour desc
  EOT
}

# After a deepsets-chat-errors alarm: the tracebacks and error lines (start-up and runtime).
resource "aws_cloudwatch_query_definition" "errors" {
  name            = "${local.name}/errors-and-tracebacks"
  log_group_names = local.query_logs
  query_string    = <<-EOT
    filter @message like /Traceback|ERROR|Exception|ModuleNotFoundError/
    | fields @timestamp, @message
    | sort @timestamp desc
    | limit 50
  EOT
}
