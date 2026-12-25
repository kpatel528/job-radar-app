output "vercel_project_id" {
  value = vercel_project.app.id
}

output "neon_project_id" {
  value = neon_project.db.id
}

output "cron_secret" {
  value     = random_password.cron_secret.result
  sensitive = true
}
