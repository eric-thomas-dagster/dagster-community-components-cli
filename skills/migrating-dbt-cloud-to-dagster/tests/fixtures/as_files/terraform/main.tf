# A small account kept as code: two linked projects made by one module.
terraform {
  required_providers {
    dbtcloud = { source = "dbt-labs/dbtcloud" }
  }
}

variable "hour" { default = 5 }
variable "dbt_token" {
  type      = string
  sensitive = true
}
variable "notify" { type = string }

module "platform" {
  source       = "./modules/project"
  name         = "platform"
  hour         = var.hour
  ci_statement = "dbt build --select state:modified+"
}

module "sales" {
  source         = "./modules/project"
  name           = "sales"
  hour           = var.hour + 1
  after_job_id   = module.platform.build_job_id
  after_project  = module.platform.project_id
  ci_statement   = "dbt build --select state:modified+"
}

resource "dbtcloud_notification" "failed" {
  notification_type = 4
  external_email    = var.notify
  on_failure        = [module.platform.build_job_id]
}
