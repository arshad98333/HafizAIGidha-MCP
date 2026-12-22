// Least privilege, all inside this resource group. ghidha-mcp has no role on any GHIDHA resource.
param principalId string
param deployerPrincipalId string
param storageName string
param registryName string
param keyVaultName string
param aiName string
param appInsightsName string

var role = {
  blobContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  secretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  secretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  cryptoUser: '12338af0-0e69-4776-bea7-57ae8d297424'
  openAiUser: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
  cognitiveUser: 'a97b65f3-24c7-4388-baec-2e87135dc908'
  metricsPublisher: '3913510d-42f4-4e42-8a64-420c390055eb'
}

resource sa 'Microsoft.Storage/storageAccounts@2023-05-01' existing = { name: storageName }
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = { name: registryName }
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' existing = { name: keyVaultName }
resource ai 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = { name: aiName }
resource appi 'Microsoft.Insights/components@2020-02-02' existing = { name: appInsightsName }

func definition(id string) string => subscriptionResourceId('Microsoft.Authorization/roleDefinitions', id)

resource blob 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: sa
  name: guid(sa.id, principalId, role.blobContributor)
  properties: { principalId: principalId, principalType: 'ServicePrincipal', roleDefinitionId: definition(role.blobContributor) }
}
resource pull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: acr
  name: guid(acr.id, principalId, role.acrPull)
  properties: { principalId: principalId, principalType: 'ServicePrincipal', roleDefinitionId: definition(role.acrPull) }
}
resource vault 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for r in [ role.secretsUser, role.cryptoUser ]: {
  scope: kv
  name: guid(kv.id, principalId, r)
  properties: { principalId: principalId, principalType: 'ServicePrincipal', roleDefinitionId: definition(r) }
}]
resource models 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for r in [ role.openAiUser, role.cognitiveUser ]: {
  scope: ai
  name: guid(ai.id, principalId, r)
  properties: { principalId: principalId, principalType: 'ServicePrincipal', roleDefinitionId: definition(r) }
}]
resource telemetry 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: appi
  name: guid(appi.id, principalId, role.metricsPublisher)
  properties: { principalId: principalId, principalType: 'ServicePrincipal', roleDefinitionId: definition(role.metricsPublisher) }
}
// The deployer runs the live tests from a laptop against the same models.
resource deployerModels 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  scope: ai
  name: guid(ai.id, deployerPrincipalId, role.cognitiveUser)
  properties: { principalId: deployerPrincipalId, roleDefinitionId: definition(role.cognitiveUser) }
}
resource deployer 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  scope: kv
  name: guid(kv.id, deployerPrincipalId, role.secretsOfficer)
  properties: { principalId: deployerPrincipalId, roleDefinitionId: definition(role.secretsOfficer) }
}
