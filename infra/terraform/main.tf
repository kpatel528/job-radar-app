# The hosted Job Radar as code: a Neon Postgres database, a Vercel project and the environment variables that
# connect them. Plan with:  terraform init && terraform plan -var login_password=...
# Existing resources can be adopted instead of recreated, e.g.:
#   terraform import vercel_project.app <vercel project id>
#   terraform import neon_project.db <neon project id>

resource "neon_project" "db" {
  name       = var.project_name
  region_id  = var.neon_region
  pg_version = 17

  history_retention_seconds = 86400 # point-in-time restore for the last day (free plan limit)
}

resource "vercel_project" "app" {
  name = var.project_name
}

# Fernet key that encrypts API keys stored in the database (32 random bytes, URL-safe base64).
resource "random_bytes" "master_key" {
  length = 32
}

resource "random_password" "cron_secret" {
  length  = 48
  special = false
}

locals {
  fernet_key = replace(replace(random_bytes.master_key.base64, "+", "-"), "/", "_")

  env = {
    DATABASE_URL  = neon_project.db.connection_uri
    JR_MASTER_KEY = local.fernet_key
    JR_PASSWORD   = var.login_password
    CRON_SECRET   = random_password.cron_secret.result
  }
}

resource "vercel_project_environment_variable" "env" {
  for_each   = nonsensitive(toset(keys(local.env)))
  project_id = vercel_project.app.id
  key        = each.key
  value      = local.env[each.key]
  target     = ["production", "preview"]
  sensitive  = true
}
