// The MCP endpoint behind API Management. To share GHIDHA's instance, deploy this module against it.
param apimName string
param appUrl string
param entraClientId string
param publicMcpUrl string
param callsPerMinutePerUser int = 60

resource apim 'Microsoft.ApiManagement/service@2024-05-01' existing = { name: apimName }

var url = split(replace(publicMcpUrl, 'https://', ''), '/')
var metadataUrl = 'https://${url[0]}/.well-known/oauth-protected-resource/${join(skip(url, 1), '/')}'
var values = {
  'mcp-tenant-id': tenant().tenantId
  'mcp-client-id': entraClientId
  'mcp-metadata-url': metadataUrl
  'mcp-calls-per-minute': string(callsPerMinutePerUser)
}

resource nv 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = [for v in items(values): {
  parent: apim
  name: v.key
  properties: { displayName: v.key, value: v.value }
}]

resource api 'Microsoft.ApiManagement/service/apis@2024-05-01' = {
  parent: apim
  name: 'ghidha-mcp'
  properties: {
    displayName: 'ghidha-mcp'
    path: 'ghidha-mcp'
    protocols: [ 'https' ]
    subscriptionRequired: false // callers present Entra tokens, checked in the policy and again by the server
    serviceUrl: appUrl
  }

  resource ops 'operations' = [for m in [ 'POST', 'GET', 'DELETE' ]: {
    name: 'mcp-${toLower(m)}'
    properties: { displayName: '${m} /mcp', method: m, urlTemplate: '/mcp' }
  }]

  resource policy 'policies' = {
    name: 'policy'
    properties: { format: 'rawxml', value: loadTextContent('../policies/mcp.xml') }
    dependsOn: [ nv ]
  }
}

// Sign-in discovery (RFC 9728) lives at the root of the host and must work without a token.
resource metadata 'Microsoft.ApiManagement/service/apis@2024-05-01' = {
  parent: apim
  name: 'ghidha-mcp-metadata'
  properties: {
    displayName: 'ghidha-mcp sign-in discovery'
    path: '.well-known/oauth-protected-resource/ghidha-mcp'
    protocols: [ 'https' ]
    subscriptionRequired: false
    serviceUrl: '${appUrl}/.well-known/oauth-protected-resource/ghidha-mcp'
  }

  resource get 'operations' = {
    name: 'get'
    properties: { displayName: 'Protected resource metadata', method: 'GET', urlTemplate: '/mcp' }
  }
}
