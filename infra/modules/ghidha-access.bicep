// What ghidha-mcp may do in GHIDHA's resource group: read the search index and use the embedding model.
// Nothing else: no storage, database, Key Vault or write access.
param principalId string
param searchName string
param aiName string

var searchIndexDataReader = '1407120a-92aa-4202-b7e9-c0e197c71c8f'
var openAiUser = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'

resource search 'Microsoft.Search/searchServices@2024-06-01-preview' existing = { name: searchName }
resource ai 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = { name: aiName }

resource readIndex 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: search
  name: guid(search.id, principalId, searchIndexDataReader)
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', searchIndexDataReader)
  }
}
resource embed 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: ai
  name: guid(ai.id, principalId, openAiUser)
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', openAiUser)
  }
}
