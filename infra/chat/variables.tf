# Chat limits: change them here, then plan + apply (docs/pipeline_map.md, section E).
# They reach the Lambda as environment variables (src/chat/limits.py reads them at start-up).

variable "rate_per_minute" {
  type        = number
  default     = 5
  description = "Questions per visitor per minute (then 429 with Retry-After)."
}

variable "rate_per_day" {
  type        = number
  default     = 60
  description = "Questions per visitor per UTC day."
}

variable "feedback_per_minute" {
  type        = number
  default     = 10
  description = "Thumbs up/down per visitor per minute (its own counter, not the questions')."
}

variable "daily_cap_usd" {
  type        = number
  default     = 1.00
  description = "Model spend per UTC day, all visitors together (then 503 over_budget)."
}

variable "off_topic_lockout" {
  type        = bool
  default     = true
  description = "Lock visitors out after off_topic_limit off-topic questions (the testing toggle)."
}

variable "off_topic_limit" {
  type        = number
  default     = 3
  description = "Off-topic questions (the triage agent's call) before a visitor is locked out."
}

variable "lockout_hours" {
  type        = number
  default     = 24
  description = "How long off-topic strikes last, and so how long a lockout lasts (403 locked_out)."
}

variable "price_input_per_mtok" {
  type        = number
  default     = 0.10
  description = "The model's $ per million input tokens (prices usage for the cap)."
}

variable "price_output_per_mtok" {
  type        = number
  default     = 0.50
  description = "The model's $ per million output tokens."
}

variable "max_concurrency" {
  type = number
  # -1 = no reservation (the account-wide limit of 10 caps it meanwhile). Set to 5 once the
  # Lambda concurrency quota increase is approved (backend build plan 4.7), then merge: CI applies.
  default     = -1
  description = "Chats running at once (reserved concurrency). More are throttled before any code runs; also bounds how far the daily cap can be overshot."
}

variable "chat_core" {
  type        = string
  default     = "src.chat.core:AnthropicCore"
  description = "module:Class of the chat core (the dummy until the AI-engineering feature)."
}

variable "package" {
  type        = string
  default     = "../../build/chat-lambda.zip"
  description = "Built by `uv run python -m src.build_chat_lambda` (path relative to this stack)."
}

variable "origin_secret_parameter" {
  type        = string
  default     = "/deepsets/chat/origin-secret"
  description = "SSM SecureString shared with the Worker (step 4.5). Only its name is used here."
}

variable "anthropic_key_parameter" {
  type        = string
  default     = "/deepsets/chat/anthropic-api-key"
  description = "SSM SecureString holding the Anthropic API key, created by hand (the value is never in Terraform). Only its name is used here. Keep in step with infra/account/github_chat_deployer.tf."
}
