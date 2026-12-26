# Cost allocation tags (backend build plan 5.6). Every resource carries `project` and `stack`
# (each stack's provider default_tags), but Billing ignores tags until they are activated here.
# After activation, Cost Explorer can group or filter by them, e.g. "what does stack=chat cost?".
#
# - Only spend from activation onwards is tagged (no backfill); new data shows within ~24 h.
# - A key can only be activated once Billing has seen it on a billed resource; if the apply says
#   the key isn't found, wait a day and apply again.
# - Free. Cloudflare costs never appear here (separate bill: Billing -> Billable Usage there).
resource "aws_ce_cost_allocation_tag" "project" {
  provider = aws.us_east_1
  tag_key  = "project"
  status   = "Active"
}

resource "aws_ce_cost_allocation_tag" "stack" {
  provider = aws.us_east_1
  tag_key  = "stack"
  status   = "Active"
}
