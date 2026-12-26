# CI deploys the scraper (.github/workflows/scrapers.yml runs `terraform apply` on
# infra/pipeline). Same two pieces as the chat deployer (github_chat_deployer.tf):
#
# 1. deepsets-scraper-boundary: the ceiling on what the scraper's three roles (Lambda, Step
#    Functions, Scheduler) can ever do, whatever inline policy CI writes on them.
# 2. deepsets-scraper-deployer: the role CI assumes. It may update the scraper's resources and
#    only READ the rest of the pipeline stack (bucket settings, publisher role).

locals {
  scraper          = "deepsets-scraper"
  scraper_region   = "eu-west-2"
  scraper_account  = data.aws_caller_identity.current.account_id
  scraper_arn_tail = "${local.scraper_region}:${local.scraper_account}"

  # `production` environment of this repo only (see infra/pipeline/github_publisher.tf).
  scraper_github_sub = "repo:byrnesy924@89000131/deepsets.io@888311615:environment:production"

  scraper_function_arn = "arn:aws:lambda:${local.scraper_arn_tail}:function:${local.scraper}-*"
  scraper_log_groups   = "arn:aws:logs:${local.scraper_arn_tail}:log-group:/aws/lambda/${local.scraper}-*"
  scraper_machine_arn  = "arn:aws:states:${local.scraper_arn_tail}:stateMachine:${local.scraper}"
  scraper_role_arns = [for suffix in ["", "-sfn", "-scheduler"] :
    "arn:aws:iam::${local.scraper_account}:role/${local.scraper}${suffix}"
  ]
  scraper_data_bucket  = "arn:aws:s3:::boiler-room-data-${local.scraper_account}"
  # The account cookie (infra/pipeline/scraper.tf; created by hand, never by Terraform or CI).
  scraper_cookie_arn = "arn:aws:ssm:${local.scraper_arn_tail}:parameter/deepsets/scraper/1001tracklists-cookie"
  scraper_state_bucket = "arn:aws:s3:::boiler-room-tfstate-${local.scraper_account}"
}

# --- 1. The ceiling for the scraper's roles -----------------------------------------------

data "aws_iam_policy_document" "scraper_boundary" {
  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${local.scraper_log_groups}:*"]
  }
  statement {
    sid       = "Bronze"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${local.scraper_data_bucket}/bronze/*"]
  }
  statement {
    sid       = "ListDataBucket"
    actions   = ["s3:ListBucket"]
    resources = [local.scraper_data_bucket]
  }
  statement {
    sid       = "InvokeSteps"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.scraper_function_arn]
  }
  statement {
    sid       = "StartScrape"
    actions   = ["states:StartExecution"]
    resources = [local.scraper_machine_arn]
  }
  statement {
    sid       = "ReadCookie"
    actions   = ["ssm:GetParameter"]
    resources = [local.scraper_cookie_arn]
  }
  statement {
    sid       = "DecryptCookie"
    actions   = ["kms:Decrypt"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${local.scraper_region}.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:PARAMETER_ARN"
      values   = [local.scraper_cookie_arn]
    }
  }
}

resource "aws_iam_policy" "scraper_boundary" {
  name        = "${local.scraper}-boundary"
  description = "Ceiling on what the scraper's roles can do, whatever their inline policies say."
  policy      = data.aws_iam_policy_document.scraper_boundary.json
}

# --- 2. The role CI assumes to deploy the scraper -----------------------------------------

data "aws_iam_policy_document" "scraper_deployer_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [local.scraper_github_sub]
    }
  }
}

resource "aws_iam_role" "scraper_deployer" {
  name                 = "${local.scraper}-deployer"
  description          = "GitHub Actions (production): terraform apply on infra/pipeline (scraper)"
  assume_role_policy   = data.aws_iam_policy_document.scraper_deployer_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "scraper_deployer" {
  # Terraform state: the pipeline stack's state file and its lock file, nothing else.
  statement {
    sid       = "StateList"
    actions   = ["s3:ListBucket"]
    resources = [local.scraper_state_bucket]
  }
  statement {
    sid       = "PipelineState"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${local.scraper_state_bucket}/pipeline/terraform.tfstate*"]
  }

  # Read-only on the rest of the stack, so `plan` can refresh it. The bucket ARN without /*
  # covers the bucket's settings, not the objects in it.
  statement {
    sid       = "ReadDataBucketSettings"
    actions   = ["s3:Get*", "s3:ListBucket"]
    resources = [local.scraper_data_bucket]
  }
  statement {
    sid     = "ReadRoles"
    actions = ["iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies"]
    resources = concat(local.scraper_role_arns, [
      "arn:aws:iam::${local.scraper_account}:role/boiler-room-publisher",
      "arn:aws:iam::${local.scraper_account}:role/boiler-room-silver-builder",
    ])
  }
  statement {
    sid       = "ReadOidcProvider"
    actions   = ["iam:GetOpenIDConnectProvider"]
    resources = [aws_iam_openid_connect_provider.github.arn]
  }

  # The Lambda package. PutObjectTagging: the provider's default_tags are sent with the upload.
  statement {
    sid       = "Package"
    actions   = ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectTagging", "s3:PutObject", "s3:PutObjectTagging"]
    resources = ["${local.scraper_data_bucket}/artifacts/scraper-lambda.zip"]
  }

  # Update only: no create or delete, so a replacement fails in CI for a human to look at.
  statement {
    sid = "Functions"
    actions = [
      "lambda:Get*", "lambda:List*",
      "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration",
      "lambda:TagResource", "lambda:UntagResource",
    ]
    resources = [local.scraper_function_arn]
  }
  statement {
    sid       = "RolePolicies" # capped by the boundary
    actions   = ["iam:PutRolePolicy", "iam:TagRole", "iam:UntagRole"]
    resources = local.scraper_role_arns
  }
  statement {
    sid       = "PassScraperRoles"
    actions   = ["iam:PassRole"]
    resources = local.scraper_role_arns
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["lambda.amazonaws.com", "states.amazonaws.com", "scheduler.amazonaws.com"]
    }
  }
  statement {
    sid = "StateMachine"
    actions = [
      "states:DescribeStateMachine", "states:ListStateMachineVersions",
      "states:UpdateStateMachine", "states:ValidateStateMachineDefinition",
      "states:ListTagsForResource", "states:TagResource", "states:UntagResource",
    ]
    resources = [local.scraper_machine_arn]
  }
  statement {
    sid       = "Schedule"
    actions   = ["scheduler:GetSchedule", "scheduler:UpdateSchedule"]
    resources = ["arn:aws:scheduler:${local.scraper_arn_tail}:schedule/default/${local.scraper}-daily"]
  }
  statement {
    sid       = "LogGroups"
    actions   = ["logs:ListTagsForResource", "logs:PutRetentionPolicy", "logs:TagResource", "logs:UntagResource"]
    resources = [local.scraper_log_groups, "${local.scraper_log_groups}:*"]
  }
  statement {
    sid = "Alarm"
    actions = [
      "cloudwatch:DescribeAlarms", "cloudwatch:PutMetricAlarm", "cloudwatch:ListTagsForResource",
      "cloudwatch:TagResource", "cloudwatch:UntagResource",
    ]
    resources = ["arn:aws:cloudwatch:${local.scraper_arn_tail}:alarm:${local.scraper}-*"]
  }
  statement {
    sid       = "AlertsTopic"
    actions   = ["sns:GetTopicAttributes", "sns:ListTagsForResource"]
    resources = ["arn:aws:sns:${local.scraper_arn_tail}:deepsets-alerts"]
  }
  statement {
    sid       = "AccountLevelReads" # no resource-level permissions for these
    actions   = ["logs:DescribeLogGroups", "sns:ListTopics", "iam:ListOpenIDConnectProviders"]
    resources = ["*"]
  }

  statement {
    sid    = "NeverTouchBoundaries"
    effect = "Deny"
    actions = [
      "iam:PutRolePermissionsBoundary", "iam:DeleteRolePermissionsBoundary",
      "iam:CreatePolicyVersion", "iam:SetDefaultPolicyVersion", "iam:DeletePolicy",
      "iam:CreateRole", "iam:DeleteRole", "iam:AttachRolePolicy", "iam:UpdateAssumeRolePolicy",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "scraper_deployer" {
  name   = "deploy-scraper"
  role   = aws_iam_role.scraper_deployer.id
  policy = data.aws_iam_policy_document.scraper_deployer.json
}

output "scraper_deployer_role_arn" { # GitHub variable AWS_SCRAPER_DEPLOYER_ROLE_ARN
  value = aws_iam_role.scraper_deployer.arn
}
