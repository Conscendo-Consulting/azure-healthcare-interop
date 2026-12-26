mock_provider "azurerm" {
  override_during = plan
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
      object_id = "22222222-2222-2222-2222-222222222222"
    }
  }
  mock_resource "azurerm_healthcare_workspace" {
    defaults = { id = "/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/rg/providers/Microsoft.HealthcareApis/workspaces/csdemo1234" }
  }
  mock_resource "azurerm_healthcare_fhir_service" {
    defaults = { id = "/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/rg/providers/Microsoft.HealthcareApis/workspaces/csdemo1234/fhirServices/partner" }
  }
}
variables {
  name = "csdemo1234"
}
run "scoped_fhir_access" {
  command = plan
  assert {
    condition     = azurerm_role_assignment.operator.scope == azurerm_healthcare_fhir_service.partner.id && azurerm_role_assignment.operator.role_definition_name == "FHIR Data Writer" && azurerm_role_assignment.operator.principal_id == "22222222-2222-2222-2222-222222222222"
    error_message = "Grant only data writer, only on the sandbox FHIR service."
  }
  assert {
    condition     = azurerm_healthcare_fhir_service.partner.authentication[0].audience == output.fhir_origin && endswith(azurerm_healthcare_fhir_service.partner.authentication[0].authority, "/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    error_message = "Tokens must come from this tenant for this service."
  }
}
run "reject_name" {
  command = plan
  variables { name = "Demo" }
  expect_failures = [var.name]
}
