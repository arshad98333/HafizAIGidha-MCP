// ghidha-mcp: one resource group, separate from HAFIZAL-GHIDHA. Every service uses Entra ID;
// the only stored secrets are the Firecrawl key and the request-state key, both in Key Vault.
targetScope = 'subscription'

@minLength(1)
@maxLength(20)
param environmentName string
param location string = 'uaenorth'
@allowed([ 'dev', 'staging', 'prod' ])
param stage string = 'dev'
@description('Container image; azd sets this on deploy.')
param image string = 'mcr.microsoft.com/k8se/quickstart:latest'
@description('Alerts go here. Empty = none.')
param ownerEmail string = ''
@description('For GHIDHA and ghidha-mcp together, in rupees. Only reported here; infra/scripts/cost_cap.py sets the limit.')
param monthlyBudget int = 35000
@description('Deploying user or CI identity: may write the two Key Vault secrets.')
param principalId string = ''

@description('Put API Management in front (token check, rate limits). Off = clients call the container app directly.')
param deployGateway bool = false
@description('Burstable PostgreSQL size outside production')
param databaseSize string = 'Standard_B1ms'
@description('Custom https URL of the MCP endpoint on a domain verified in this tenant, e.g. https://mcp.contoso.com/ghidha-mcp/mcp. Needed for interactive sign-in from AI tools: Entra only accepts a resource URL that matches the scope.')
param publicMcpUrl string = ''
@description('Client IDs that may ask for tokens without a consent prompt. Default: Visual Studio Code, and the Azure CLIs (for live tests).')
param preauthorizedClientIds array = [ 'aebc6443-996d-45c2-90f0-388ff96faa56', '04b07795-8ddb-461a-bbee-02f9e1bf7b46' ]

@description('GHIDHA API base URL. Empty = candidates wait in the queue and the packaged source list is used.')
param ghidhaApiUrl string = ''
@description('GHIDHA API audience, e.g. api://<app id>.')
param ghidhaApiAudience string = ''
@description('Object (principal) ID of the GHIDHA API managed identity; it gets McpWeb.Read.')
param ghidhaApiPrincipalId string = ''

@description('GHIDHA resource group, search service and AI account. Empty = no corpus check.')
param ghidhaResourceGroup string = ''
param ghidhaSearchName string = ''
param ghidhaAiName string = ''

@description('Model for the change brief. GlobalStandard may process the (public) diff text outside the UAE.')
param briefModel object = { name: 'gpt-5.4-mini', version: '2026-03-17', capacity: 20, sku: 'GlobalStandard' }
@description('Hosted Firecrawl, or the address of a self-hosted one.')
param firecrawlBaseUrl string = 'https://api.firecrawl.dev'
param webCreditsDaily string = '500'
param webCreditsMonthly string = '8000'
@description('Daily watch, UTC. 02:07 UTC is 06:07 in the UAE.')
param watchCron string = '7 2 * * *'

var token = toLower(uniqueString(subscription().id, environmentName, location))
var useCorpus = !empty(ghidhaResourceGroup) && !empty(ghidhaSearchName) && !empty(ghidhaAiName)
var tags = { 'azd-env-name': environmentName, app: 'ghidha-mcp', stage: stage, 'data-residency': 'uae' }

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: 'rg-${environmentName}'
  location: location
  tags: tags
}

module identity 'modules/identity.bicep' = {
  scope: rg
  params: { location: location, tags: tags, token: token }
}

module monitoring 'modules/monitoring.bicep' = {
  scope: rg
  params: { location: location, tags: tags, token: token, ownerEmail: ownerEmail }
}

module data 'modules/data.bicep' = {
  scope: rg
  params: {
    location: location
    tags: tags
    token: token
    production: stage == 'prod'
    databaseSize: databaseSize
    principalId: identity.outputs.principalId
    principalName: identity.outputs.name
  }
}

module ai 'modules/ai.bicep' = {
  scope: rg
  params: { location: location, tags: tags, token: token, model: briefModel, logAnalyticsId: monitoring.outputs.logAnalyticsId }
}

module gateway 'modules/apim.bicep' = if (deployGateway) {
  scope: rg
  params: {
    location: location
    tags: tags
    token: token
    publisherEmail: empty(ownerEmail) ? 'noreply@example.com' : ownerEmail
    logAnalyticsId: monitoring.outputs.logAnalyticsId
    skuName: stage == 'prod' ? 'StandardV2' : 'BasicV2'
  }
}

module entra 'modules/entra-app.bicep' = {
  scope: rg
  params: {
    token: token
    publicMcpUrl: publicMcpUrl
    preauthorizedClientIds: preauthorizedClientIds
    ghidhaApiPrincipalId: ghidhaApiPrincipalId
    testerPrincipalId: stage == 'prod' ? '' : principalId
  }
}

module app 'modules/containerapps.bicep' = {
  scope: rg
  params: {
    location: location
    tags: tags
    token: token
    image: image
    identityId: identity.outputs.id
    registryServer: data.outputs.registryServer
    logAnalyticsId: monitoring.outputs.logAnalyticsId
    // The placeholder image of the first provision cannot answer our probes; infra/scripts/deploy.py
    // sets the real minimum once the real image runs.
    minReplicas: contains(image, 'k8se/quickstart') ? 0 : stage == 'prod' ? 2 : 1
    watchCron: watchCron
    publicMcpUrl: publicMcpUrl
    gatewayUrl: deployGateway ? gateway!.outputs.gatewayUrl : ''
    env: [
      { name: 'MCP_ENV', value: 'azure' }
      { name: 'AZURE_CLIENT_ID', value: identity.outputs.clientId }
      { name: 'MCP_KEY_VAULT_URL', value: data.outputs.keyVaultUrl }
      { name: 'MCP_STORAGE_ACCOUNT_URL', value: data.outputs.blobEndpoint }
      { name: 'MCP_POSTGRES_HOST', value: data.outputs.postgresHost }
      { name: 'MCP_POSTGRES_USER', value: identity.outputs.name }
      { name: 'MCP_REDIS_HOST', value: data.outputs.redisHost }
      { name: 'MCP_REDIS_PRINCIPAL_ID', value: identity.outputs.principalId }
      { name: 'MCP_AZURE_OPENAI_ENDPOINT', value: ai.outputs.endpoint }
      { name: 'MCP_AZURE_OPENAI_DEPLOYMENT', value: 'brief' }
      { name: 'MCP_CONTENT_SAFETY_ENDPOINT', value: ai.outputs.endpoint }
      { name: 'MCP_ENTRA_TENANT_ID', value: tenant().tenantId }
      { name: 'MCP_SERVICE_TENANT_ID', value: tenant().tenantId }
      { name: 'MCP_ENTRA_CLIENT_ID', value: entra.outputs.clientId }
      { name: 'MCP_ENTRA_SCOPE_PREFIX', value: entra.outputs.scopePrefix }
      { name: 'MCP_GHIDHA_API_URL', value: ghidhaApiUrl }
      { name: 'MCP_GHIDHA_API_AUDIENCE', value: ghidhaApiAudience }
      { name: 'MCP_SEARCH_ENDPOINT', value: useCorpus ? 'https://${ghidhaSearchName}.search.windows.net' : '' }
      { name: 'MCP_EMBEDDING_ENDPOINT', value: useCorpus ? 'https://${ghidhaAiName}.cognitiveservices.azure.com' : '' }
      { name: 'MCP_FIRECRAWL_BASE_URL', value: firecrawlBaseUrl }
      { name: 'MCP_WEB_CREDITS_DAILY', value: webCreditsDaily }
      { name: 'MCP_WEB_CREDITS_MONTHLY', value: webCreditsMonthly }
      { name: 'MCP_APPLICATIONINSIGHTS_CONNECTION_STRING', value: monitoring.outputs.connectionString }
    ]
  }
}

module gatewayApi 'modules/apim-api.bicep' = if (deployGateway) {
  scope: rg
  params: {
    apimName: gateway!.outputs.name
    appUrl: app.outputs.appUrl
    entraClientId: entra.outputs.clientId
    publicMcpUrl: app.outputs.mcpUrl
  }
}

module ghidhaAccess 'modules/ghidha-access.bicep' = if (useCorpus) {
  scope: resourceGroup(ghidhaResourceGroup)
  params: { principalId: identity.outputs.principalId, searchName: ghidhaSearchName, aiName: ghidhaAiName }
}

module roles 'modules/roles.bicep' = {
  scope: rg
  params: {
    principalId: identity.outputs.principalId
    deployerPrincipalId: principalId
    storageName: data.outputs.storageName
    registryName: data.outputs.registryName
    keyVaultName: data.outputs.keyVaultName
    aiName: ai.outputs.name
    appInsightsName: monitoring.outputs.appInsightsName
  }
}

output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = data.outputs.registryServer
output MCP_SERVER_URL string = app.outputs.mcpUrl
output MCP_VAULT_URL string = data.outputs.keyVaultUrl
output MCP_WATCH_JOB_ID string = app.outputs.jobId
output MCP_APPINSIGHTS_ID string = monitoring.outputs.appInsightsId
output MCP_WORKSPACE_ID string = monitoring.outputs.logAnalyticsId
output MCP_MONTHLY_BUDGET int = monthlyBudget
output MCP_APP_ID string = app.outputs.appId
output MCP_APP_URL string = app.outputs.appUrl
output MCP_SCOPE_PREFIX string = entra.outputs.scopePrefix
output MCP_BRIEF_ENDPOINT string = ai.outputs.endpoint
output MCP_IDENTITY_PRINCIPAL_ID string = identity.outputs.principalId
output MCP_JWKS_URL string = '${app.outputs.appUrl}/.well-known/jwks.json'
