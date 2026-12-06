# Account-wide guardrails: budgets now; later the GitHub OIDC provider and billing alarms.
# Kept apart from the other stacks so tearing down the site never removes the cost alarms.
#
#   terraform -chdir=infra/account init "-backend-config=backend.hcl"
#   terraform -chdir=infra/account plan "-out=account.tfplan"

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }

  backend "s3" {
    key          = "account/terraform.tfstate"
    region       = "eu-west-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = "eu-west-2" # London
  default_tags {
    tags = { project = "boiler-room-analytics", stack = "account", managed-by = "terraform" }
  }
}

# Cost Explorer (cost.tf) has a single endpoint, in us-east-1, whatever region the rest uses.
provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"
  default_tags {
    tags = { project = "boiler-room-analytics", stack = "account", managed-by = "terraform" }
  }
}

data "aws_caller_identity" "current" {}
