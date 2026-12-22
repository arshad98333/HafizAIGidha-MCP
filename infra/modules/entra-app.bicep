// The API registration of this server: who may call it and with which permissions.
extension microsoftGraphV1

param token string
param publicMcpUrl string
param preauthorizedClientIds array
param ghidhaApiPrincipalId string
@description('Dev and staging: the deploying user gets every role, to run the live tests.')
param testerPrincipalId string

var defaultUri = 'api://${tenant().tenantId}/ghidha-mcp-${token}'
var permissions = [
  { scope: 'web.read', role: 'McpWeb.Read', text: 'Search and read official regulator pages' }
  { scope: 'web.watch', role: 'McpWeb.Watch', text: 'Start a check of watched pages' }
  { scope: 'web.report', role: 'McpWeb.Report', text: 'Send a detected change to GHIDHA for review' }
]

resource app 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: 'ghidha-mcp-${token}'
  displayName: 'ghidha-mcp (${token})'
  signInAudience: 'AzureADMyOrg'
  identifierUris: empty(publicMcpUrl) ? [ defaultUri ] : [ defaultUri, publicMcpUrl ]
  api: {
    requestedAccessTokenVersion: 2
    oauth2PermissionScopes: [for p in permissions: {
      id: guid(token, 'scope', p.scope)
      value: p.scope
      type: p.scope == 'web.read' ? 'User' : 'Admin'
      isEnabled: true
      adminConsentDisplayName: p.text
      adminConsentDescription: '${p.text}, as the signed-in user and within their role.'
      userConsentDisplayName: p.text
      userConsentDescription: '${p.text}.'
    }]
    preAuthorizedApplications: [for c in preauthorizedClientIds: {
      appId: c
      delegatedPermissionIds: map(permissions, p => guid(token, 'scope', p.scope))
    }]
  }
  // Assign these to Entra groups (people) or managed identities (services).
  appRoles: [for p in permissions: {
    id: guid(token, 'role', p.role)
    value: p.role
    displayName: p.role
    description: p.text
    isEnabled: true
    allowedMemberTypes: [ 'User', 'Application' ]
  }]
}

resource sp 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: app.appId
}

resource ghidhaReads 'Microsoft.Graph/appRoleAssignedTo@v1.0' = if (!empty(ghidhaApiPrincipalId)) {
  appRoleId: guid(token, 'role', 'McpWeb.Read')
  principalId: ghidhaApiPrincipalId
  resourceId: sp.id
}

resource tester 'Microsoft.Graph/appRoleAssignedTo@v1.0' = [for p in permissions: if (!empty(testerPrincipalId)) {
  appRoleId: guid(token, 'role', p.role)
  principalId: testerPrincipalId
  resourceId: sp.id
}]

output clientId string = app.appId
output scopePrefix string = empty(publicMcpUrl) ? defaultUri : publicMcpUrl
