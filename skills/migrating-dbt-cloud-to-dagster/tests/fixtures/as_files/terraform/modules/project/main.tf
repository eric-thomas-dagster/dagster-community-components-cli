variable "name" { type = string }
variable "hour" { type = number }
variable "ci_statement" { type = string }
variable "after_job_id" { default = null }
variable "after_project" { default = null }

resource "dbtcloud_project" "this" {
  name = var.name
}

resource "dbtcloud_environment" "prod" {
  project_id      = dbtcloud_project.this.id
  name            = "Production"
  type            = "deployment"
  deployment_type = "production"
  dbt_version     = "latest"
}

resource "dbtcloud_environment" "ci" {
  project_id  = dbtcloud_project.this.id
  name        = "CI"
  type        = "deployment"
  dbt_version = "latest"
}

resource "dbtcloud_job" "build" {
  project_id     = dbtcloud_project.this.id
  environment_id = dbtcloud_environment.prod.environment_id
  name           = "Daily build"
  execute_steps  = ["dbt --warn-error-options '{\"include\": []}' build"]
  schedule_type  = "days_of_week"
  schedule_days  = [1, 2, 3, 4, 5]
  schedule_hours = [var.hour]
  triggers = {
    github_webhook       = false
    git_provider_webhook = false
    schedule             = true
    on_merge             = false
  }

  dynamic "job_completion_trigger_condition" {
    for_each = var.after_job_id == null ? [] : [1]
    content {
      job_id     = var.after_job_id
      project_id = var.after_project
      statuses   = ["success"]
    }
  }
}

resource "dbtcloud_job" "ci" {
  project_id     = dbtcloud_project.this.id
  environment_id = dbtcloud_environment.ci.environment_id
  name           = "CI"
  execute_steps  = [var.ci_statement]
  triggers = {
    github_webhook       = true
    git_provider_webhook = false
    schedule             = false
    on_merge             = false
  }
}

output "build_job_id" { value = dbtcloud_job.build.id }
output "project_id" { value = dbtcloud_project.this.id }
