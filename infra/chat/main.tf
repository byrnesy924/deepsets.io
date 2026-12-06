# One table for everything the chat counts or keeps between requests (single-table design;
# item layout and the atomic counters: src/chat/limits.py):
#
#   rate#<client>#m#<YYYYMMDDHHMM>   questions this minute    (limit 5)
#   rate#<client>#d#<YYYYMMDD>       questions today          (limit 60)
#   spend#<YYYYMMDD>                 model spend today        (cap $1)
#   feedback#<messageId>             thumbs up / down         (step 4.11)
#
# The limits themselves are Lambda environment variables (step 4.6), not table settings: see
# docs/pipeline_map.md, section E, "Chat limits".
#
# Cost: on-demand, pay per request (~4 requests per chat turn: about $0.005 per 1,000 turns);
# storage within the always-free 25 GB; TTL deletes are free.
resource "aws_dynamodb_table" "chat" {
  name         = "deepsets-chat"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }

  # Items carry `expires_at` (epoch seconds); DynamoDB deletes them some time after, for free.
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  # A hard ceiling on request rate, so a bug or a flood can't run up an on-demand bill.
  # 50 writes/s is ~15 chat turns per second: far above real traffic.
  on_demand_throughput {
    max_read_request_units  = 50
    max_write_request_units = 50
  }

  # Feedback is the one thing here worth keeping: refuse accidental deletes (API, console or
  # `terraform destroy`). Turn off first if you ever do want to delete the table.
  deletion_protection_enabled = true

  # Encryption at rest with an AWS-owned key (free); point-in-time recovery off (paid, and
  # nothing here is irreplaceable except small feedback items).
}
