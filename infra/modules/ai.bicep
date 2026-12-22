// Azure AI Services: Azure OpenAI writes the change brief, Content Safety runs Prompt Shields.
param location string
param tags object
param token string
param model object
param logAnalyticsId string

resource ai 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: 'ais-mcp-${token}'
  location: location
  tags: tags
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: { customSubDomainName: 'ais-mcp-${token}', disableLocalAuth: true, publicNetworkAccess: 'Enabled' }

  resource brief 'deployments' = {
    name: 'brief'
    sku: { name: model.sku, capacity: model.capacity }
    properties: {
      model: { format: 'OpenAI', name: model.name, version: model.version }
      versionUpgradeOption: 'NoAutoUpgrade'
    }
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: ai
  properties: { workspaceId: logAnalyticsId, metrics: [ { category: 'AllMetrics', enabled: true } ] }
}

output name string = ai.name
output endpoint string = ai.properties.endpoint
