variable "project_name" {
  description = "Name used for the Vercel project and the Neon project."
  type        = string
  default     = "job-radar"
}

variable "vercel_team_id" {
  description = "Vercel team (scope) id; null for a personal account."
  type        = string
  default     = null
}

variable "neon_region" {
  description = "Neon region; keep it next to the Vercel function region (iad1 = us-east-1)."
  type        = string
  default     = "aws-us-east-1"
}

variable "login_password" {
  description = "Password for the hosted site's login page."
  type        = string
  sensitive   = true
}
