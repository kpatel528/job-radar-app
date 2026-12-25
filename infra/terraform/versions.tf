terraform {
  required_version = ">= 1.6"
  required_providers {
    vercel = {
      source  = "vercel/vercel"
      version = "~> 3.0"
    }
    neon = {
      source  = "kislerdm/neon"
      version = "~> 0.9"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

# Tokens come from the environment, never from files:
#   export VERCEL_API_TOKEN=...   export NEON_API_KEY=...
provider "vercel" {
  team = var.vercel_team_id
}

provider "neon" {}
