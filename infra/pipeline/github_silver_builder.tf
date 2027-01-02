# The role GitHub Actions assumes to build silver (.github/workflows/build-silver.yml): read the
# scrapers' bronze runs, write silver runs. Separate from the publisher role (github_publisher.tf)
# on purpose: publishing the graph can't change the data it is built from, and building silver
# can't touch the live layout state.
#   trust policy       WHO may assume this role?   the publisher's: this repo's `production` environment
#   permission policy  WHAT may they then do?      read bronze runs and silver, write silver;
#                                                  read and add Spotify / Discogs lookups (enrichment)

resource "aws_iam_role" "silver_builder" {
  name        = "boiler-room-silver-builder"
  description = "GitHub Actions (production environment): build silver runs from bronze"
  # Same trust as the publisher: only this repo's `production` environment, which only `main` may use.
  assume_role_policy   = data.aws_iam_policy_document.publisher_trust.json
  max_session_duration = 3600 # credentials last at most an hour
}

data "aws_iam_policy_document" "silver_builder" {
  # Key names only, not contents. `aws s3 sync` lists, and without it S3 answers a missing key
  # with 403 instead of 404 (see the publisher).
  statement {
    sid       = "ListPrivateBucket"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.private.arn]
  }

  # Inputs: the committed bronze runs (not the raw HTML pages), and the existing silver runs, so
  # the new run is compared with the latest one (row-count check) and unchanged data is reused.
  statement {
    sid     = "ReadBronzeRunsAndSilver"
    actions = ["s3:GetObject"]
    resources = [
      "${aws_s3_bucket.private.arn}/bronze/runs/*",
      "${aws_s3_bucket.private.arn}/silver/*",
    ]
  }

  # Genre enrichment (docs/enrichment_design.md): the Spotify and Discogs answers are bronze of
  # their own, read to skip what was already looked up and added to by each build. Only these
  # sources' prefixes: the role still can't touch the scraped pages or runs. No delete: runs
  # are kept.
  statement {
    sid     = "ReadWriteEnrichmentLookups"
    actions = ["s3:GetObject", "s3:PutObject"]
    resources = [
      "${aws_s3_bucket.private.arn}/bronze/api/source=spotify/*",
      "${aws_s3_bucket.private.arn}/bronze/api/source=discogs/*",
    ]
  }

  # Output: new silver runs. No delete anywhere: runs are kept, and a compromised workflow can't
  # wipe them.
  statement {
    sid       = "WriteSilver"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.private.arn}/silver/*"]
  }

  # Output: the chat's gold tables (src/export_chat_tables.py), read back to skip unchanged
  # data. Only tables.v1: the older gold/chat/sets.v1 and anything else under gold/ stay out of
  # reach. No delete.
  statement {
    sid       = "ReadWriteChatTables"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.private.arn}/gold/chat/tables.v1/*"]
  }
}

resource "aws_iam_role_policy" "silver_builder" {
  name   = "build-silver"
  role   = aws_iam_role.silver_builder.id
  policy = data.aws_iam_policy_document.silver_builder.json
}

output "silver_builder_role_arn" { # GitHub variable AWS_SILVER_BUILDER_ROLE_ARN (not a secret)
  value = aws_iam_role.silver_builder.arn
}
