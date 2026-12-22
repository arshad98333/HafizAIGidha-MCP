param location string
param tags object
param token string
param publisherEmail string
param logAnalyticsId string
@allowed([ 'BasicV2', 'StandardV2' ])
param skuName string

resource apim 'Microsoft.ApiManagement/service@2024-05-01' = {
  name: 'apim-mcp-${token}'
  location: location
  tags: tags
  sku: { name: skuName, capacity: 1 }
  identity: { type: 'SystemAssigned' }
  properties: { publisherEmail: publisherEmail, publisherName: 'ghidha-mcp' }
}

// 401, 429 and backend timeouts are decided here, before the server sees the request.
resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: apim
  properties: {
    workspaceId: logAnalyticsId
    logAnalyticsDestinationType: 'Dedicated'
    logs: [ { categoryGroup: 'allLogs', enabled: true } ]
  }
}

output name string = apim.name
output gatewayUrl string = apim.properties.gatewayUrl
