variable "region" {
  description = "AWS region for the central fleet systems."
  type        = string
  default     = "eu-central-1"
}

variable "name_prefix" {
  description = "Prefix for every resource name."
  type        = string
  default     = "edge-fleet"
}

variable "rings" {
  description = "Rollout rings, in order. Each becomes an IoT thing group that a deployment can target."
  type        = list(string)
  default     = ["canary", "early", "broad"]

  validation {
    condition     = length(var.rings) > 0 && var.rings[0] == "canary"
    error_message = "The first ring must be \"canary\": nothing reaches the fleet without passing a canary."
  }
}

variable "log_retention_days" {
  description = "How long device logs are kept in CloudWatch."
  type        = number
  default     = 30
}
