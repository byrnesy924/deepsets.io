# The account's alerts inbox (backend build plan 5.2): anything that should wake you publishes
# to this topic, and it emails `alert_email`. Stacks find it by name:
#
#   data "aws_sns_topic" "alerts" { name = "deepsets-alerts" }
#
# Today: the chat alarms (infra/chat, 5.3). The budgets (budgets.tf) keep emailing directly.
#
# Cost: free tier covers 1,000 email notifications a month.
#
# Not encrypted with a customer-managed KMS key on purpose: CloudWatch alarms can't publish to
# a KMS-encrypted topic without an extra key policy, and alerts carry no secrets.
resource "aws_sns_topic" "alerts" {
  name = "deepsets-alerts"
}

# Email subscriptions start "pending confirmation": AWS emails a link and sends nothing else
# until it is clicked (so nobody can subscribe someone else's inbox). Terraform can't click it.
resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

output "alerts_topic_arn" {
  value = aws_sns_topic.alerts.arn
}
