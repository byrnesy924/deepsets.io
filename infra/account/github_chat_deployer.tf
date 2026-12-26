# CI deploys the chat back end (.github/workflows/chat.yml runs `terraform apply` on infra/chat).
# Two pieces, both here and not in infra/chat (a stack shouldn't define who may change it):
#
# 1. deepsets-chat-boundary: a PERMISSIONS BOUNDARY, the ceiling on what the chat Lambda's role
#    can ever do. A role's effective permissions are its policies AND its boundary, so whatever
#    inline policy CI writes on the chat role, the Lambda can't exceed this list.
# 2. deepsets-chat-deployer: the role CI assumes. It may manage the chat stack's resources, write
#    the chat role's inline policy (capped by 1), but never change or remove a boundary, and
#    never touch other roles, stacks or state.
#
# Changing the boundary (e.g. the AI-engineering feature adding an LLM permission) is a
# deliberate, local `terraform apply` of this stack, never something CI can do.

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = "eu-west-2"
  chat       = "deepsets-chat"

  # Same claims as the publisher role (infra/pipeline/github_publisher.tf): GitHub's `sub` names
  # the repo with its immutable owner and repo ids, and the `production` environment (main only).
  github_sub = "repo:byrnesy924@89000131/deepsets.io@888311615:environment:production"

  chat_function_arn = "arn:aws:lambda:${local.region}:${local.account_id}:function:${local.chat}"
  chat_role_arn     = "arn:aws:iam::${local.account_id}:role/${local.chat}"
  chat_table_arn    = "arn:aws:dynamodb:${local.region}:${local.account_id}:table/${local.chat}"
  chat_log_group    = "arn:aws:logs:${local.region}:${local.account_id}:log-group:/aws/lambda/${local.chat}"
  chat_secret_arn   = "arn:aws:ssm:${local.region}:${local.account_id}:parameter/deepsets/chat/origin-secret"
  # The Anthropic API key (created by hand). Keep in step with infra/chat's anthropic_key_parameter.
  chat_anthropic_key_arn = "arn:aws:ssm:${local.region}:${local.account_id}:parameter/deepsets/chat/anthropic-api-key"
  # The chat's gold file in the private bucket (infra/pipeline/main.tf; src/export_chat_sets.py).
  chat_sets_arn    = "arn:aws:s3:::boiler-room-data-${local.account_id}/gold/chat/*"
  state_bucket_arn = "arn:aws:s3:::boiler-room-tfstate-${local.account_id}"
}

# --- 1. The ceiling for the chat Lambda's role --------------------------------------------

data "aws_iam_policy_document" "chat_boundary" {
  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${local.chat_log_group}:*"]
  }
  statement {
    sid       = "OriginSecret"
    actions   = ["ssm:GetParameter"]
    resources = [local.chat_secret_arn]
  }
  statement {
    sid       = "AnthropicKey"
    actions   = ["ssm:GetParameter"]
    resources = [local.chat_anthropic_key_arn]
  }
  statement {
    sid       = "ChatTable"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:PutItem"]
    resources = [local.chat_table_arn]
  }
  statement {
    sid       = "ChatSetsRead" # read only, one prefix; no ListBucket (the pointer key is known)
    actions   = ["s3:GetObject"]
    resources = [local.chat_sets_arn]
  }
  statement {
    # Haiku only, via the EU cross-region inference profile. The profile fans out to several EU
    # regions, so the underlying foundation-model ARN needs a region wildcard.
    sid     = "InvokeHaiku"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:aws:bedrock:eu-*::foundation-model/anthropic.claude-haiku-*",
      "arn:aws:bedrock:${local.region}:${local.account_id}:inference-profile/eu.anthropic.claude-haiku-*",
    ]
  }
}

resource "aws_iam_policy" "chat_boundary" {
  name        = "${local.chat}-boundary"
  description = "Ceiling on what the chat Lambda's role can do, whatever its inline policy says."
  policy      = data.aws_iam_policy_document.chat_boundary.json
}

output "chat_boundary_arn" {
  value = aws_iam_policy.chat_boundary.arn
}

# --- 2. The role CI assumes to deploy the chat --------------------------------------------

data "aws_iam_policy_document" "chat_deployer_trust" {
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
      values   = [local.github_sub]
    }
  }
}

resource "aws_iam_role" "chat_deployer" {
  name                 = "${local.chat}-deployer"
  description          = "GitHub Actions (production): terraform apply on infra/chat"
  assume_role_policy   = data.aws_iam_policy_document.chat_deployer_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "chat_deployer" {
  # Terraform state: the chat stack's state file and its lock file, nothing else.
  statement {
    sid       = "StateList"
    actions   = ["s3:ListBucket"]
    resources = [local.state_bucket_arn]
  }
  statement {
    sid       = "ChatState"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${local.state_bucket_arn}/chat/terraform.tfstate*"]
  }

  # The function, its Function URL and its resource policy. Not create or delete: a change
  # that would replace the function fails in CI on purpose, for a human to look at.
  statement {
    sid = "ChatFunction"
    actions = [
      "lambda:Get*", "lambda:List*",
      "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration",
      "lambda:PutFunctionConcurrency", "lambda:DeleteFunctionConcurrency",
      "lambda:UpdateFunctionUrlConfig", "lambda:AddPermission", "lambda:RemovePermission",
      "lambda:TagResource", "lambda:UntagResource",
    ]
    resources = [local.chat_function_arn, "${local.chat_function_arn}:*"]
  }
  statement {
    sid       = "WebAdapterLayer" # attaching a layer needs read access to it
    actions   = ["lambda:GetLayerVersion"]
    resources = ["arn:aws:lambda:${local.region}:753240598075:layer:LambdaAdapterLayerArm64:*"]
  }

  # The chat role: read it, write its inline policy (capped by the boundary), hand it to Lambda.
  statement {
    sid = "ChatRole"
    actions = [
      "iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies",
      "iam:PutRolePolicy", "iam:TagRole", "iam:UntagRole",
    ]
    resources = [local.chat_role_arn]
  }
  statement {
    sid       = "PassChatRoleToLambda"
    actions   = ["iam:PassRole"]
    resources = [local.chat_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["lambda.amazonaws.com"]
    }
  }

  statement {
    sid = "ChatTable" # no DeleteTable: the table also has deletion protection
    actions = [
      "dynamodb:Describe*", "dynamodb:ListTagsOfResource",
      "dynamodb:UpdateTable", "dynamodb:UpdateTimeToLive", "dynamodb:UpdateContinuousBackups",
      "dynamodb:TagResource", "dynamodb:UntagResource",
    ]
    resources = [local.chat_table_arn]
  }

  statement {
    sid       = "ChatLogGroup"
    actions   = ["logs:ListTagsForResource", "logs:PutRetentionPolicy", "logs:TagResource", "logs:UntagResource"]
    resources = [local.chat_log_group, "${local.chat_log_group}:*"]
  }
  statement {
    sid = "LogsAccountLevel" # these APIs have no resource-level permissions
    actions = [
      "logs:DescribeLogGroups",
      "logs:DescribeQueryDefinitions", "logs:PutQueryDefinition", "logs:DeleteQueryDefinition",
    ]
    resources = ["*"]
  }

  statement {
    sid = "ChatAlarms"
    actions = [
      "cloudwatch:DescribeAlarms", "cloudwatch:PutMetricAlarm", "cloudwatch:ListTagsForResource",
      "cloudwatch:TagResource", "cloudwatch:UntagResource",
    ]
    resources = ["arn:aws:cloudwatch:${local.region}:${local.account_id}:alarm:${local.chat}-*"]
  }
  # The alarms' data source looks the topic up (and the provider reads its tags too: added
  # 2026-12-06 after CI's first run asked for it).
  statement {
    sid       = "AlertsTopic"
    actions   = ["sns:GetTopicAttributes", "sns:ListTagsForResource"]
    resources = [aws_sns_topic.alerts.arn]
  }
  statement {
    sid       = "ListTopics" # no resource-level permission exists for listing
    actions   = ["sns:ListTopics"]
    resources = ["*"]
  }

  # The guard on the guard: CI can never loosen or remove a boundary, or rewrite a policy.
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

resource "aws_iam_role_policy" "chat_deployer" {
  name   = "deploy-chat"
  role   = aws_iam_role.chat_deployer.id
  policy = data.aws_iam_policy_document.chat_deployer.json
}

output "chat_deployer_role_arn" { # GitHub variable AWS_CHAT_DEPLOYER_ROLE_ARN (not a secret)
  value = aws_iam_role.chat_deployer.arn
}
