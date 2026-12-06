# Chat back end (backend build plan, phase 4): the DynamoDB table now; the Lambda, its role and
# Function URL in step 4.6. Separate state, so changing the chat never touches the data or site.
#
#   terraform -chdir=infra/chat init "-backend-config=backend.hcl"
#   terraform -chdir=infra/chat plan "-out=chat.tfplan"
#
# Normally deployed by CI on merge to main (.github/workflows/chat.yml, role
# deepsets-chat-deployer); a local apply is for the first boundary attach and emergencies.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }

  backend "s3" {
    key          = "chat/terraform.tfstate"
    region       = "eu-west-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = "eu-west-2" # London
  default_tags {
    tags = { project = "boiler-room-analytics", stack = "chat", managed-by = "terraform" }
  }
}
