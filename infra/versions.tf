terraform {
  required_version = ">= 1.9, < 2.0"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 5.16"
    }
  }
}
provider "azurerm" {
  features {}
  # AzureRM 5 registers none by default. A new subscription needs these.
  resource_providers_to_register = ["Microsoft.HealthcareApis"]
}
