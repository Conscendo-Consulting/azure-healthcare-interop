resource "azurerm_healthcare_workspace" "sandbox" {
  name                = var.name
  resource_group_name = azurerm_resource_group.demo.name
  location            = azurerm_resource_group.demo.location
}

locals {
  origin = "https://${var.name}-partner.fhir.azurehealthcareapis.com"
}

resource "azurerm_healthcare_fhir_service" "partner" {
  name                = "partner"
  location            = azurerm_resource_group.demo.location
  resource_group_name = azurerm_resource_group.demo.name
  workspace_id        = azurerm_healthcare_workspace.sandbox.id
  kind                = "fhir-R4"

  authentication {
    authority = "https://login.microsoftonline.com/${data.azurerm_client_config.current.tenant_id}"
    audience  = local.origin
  }
}

resource "azurerm_role_assignment" "operator" {
  scope                = azurerm_healthcare_fhir_service.partner.id
  role_definition_name = "FHIR Data Writer"
  principal_id         = data.azurerm_client_config.current.object_id
}

output "fhir_origin" {
  value = local.origin
}
