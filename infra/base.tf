variable "name" {
  description = "Globally unique sandbox prefix, for example csdemo1234."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9]{5,16}$", var.name))
    error_message = "Use 6 to 17 lowercase letters or digits, starting with a letter."
  }
}

variable "location" {
  type    = string
  default = "eastus2"
}

data "azurerm_client_config" "current" {}

resource "azurerm_resource_group" "demo" {
  name     = "rg-${var.name}-interop"
  location = var.location
  tags     = { workload = "azure-healthcare-interop", environment = "sandbox" }
}
