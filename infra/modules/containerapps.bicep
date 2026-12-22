// The server (ca-mcp-*) and the daily watcher job, from one image.
param location string
param tags object
param token string
param image string
param identityId string
param registryServer string
param logAnalyticsId string
@description('At least 1 once the real image runs: watch runs are processed in the background of the server.')
param minReplicas int
param watchCron string
param publicMcpUrl string
param gatewayUrl string
param env array

resource cae 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-mcp-${token}'
  location: location
  tags: tags
  properties: { appLogsConfiguration: { destination: 'azure-monitor' } }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: cae
  properties: { workspaceId: logAnalyticsId, logs: [ { categoryGroup: 'allLogs', enabled: true } ] }
}

var appName = 'ca-mcp-${token}'
var host = '${appName}.${cae.properties.defaultDomain}'
var mcpUrl = !empty(publicMcpUrl) ? publicMcpUrl : empty(gatewayUrl) ? 'https://${host}/mcp' : '${gatewayUrl}/ghidha-mcp/mcp'
var identities = { type: 'UserAssigned', userAssignedIdentities: { '${identityId}': {} } }
var registries = [ { server: registryServer, identity: identityId } ]
var fullEnv = concat(env, [
  { name: 'MCP_HTTP_HOST', value: '0.0.0.0' }
  { name: 'MCP_PUBLIC_URL', value: mcpUrl }
  { name: 'MCP_ALLOWED_HOSTS', value: host } // API Management calls the app by this name too
])

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: appName
  location: location
  tags: union(tags, { 'azd-service-name': 'mcp' })
  identity: identities
  properties: {
    managedEnvironmentId: cae.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 8000, transport: 'http', allowInsecure: false }
      registries: registries
    }
    template: {
      terminationGracePeriodSeconds: 40
      containers: [ {
        name: 'mcp'
        image: image
        resources: { cpu: json('0.5'), memory: '1Gi' }
        env: fullEnv
        probes: [
          { type: 'Startup', httpGet: { path: '/health', port: 8000 }, periodSeconds: 5, failureThreshold: 24 }
          { type: 'Liveness', httpGet: { path: '/health', port: 8000 }, periodSeconds: 10 }
          { type: 'Readiness', httpGet: { path: '/ready', port: 8000 }, periodSeconds: 5 }
        ]
      } ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: 5
        rules: [ { name: 'http', http: { metadata: { concurrentRequests: '30' } } } ]
      }
    }
  }
}

resource watcher 'Microsoft.App/jobs@2024-03-01' = {
  name: 'caj-watch-${token}'
  location: location
  tags: tags
  identity: identities
  properties: {
    environmentId: cae.id
    configuration: {
      triggerType: 'Schedule'
      scheduleTriggerConfig: { cronExpression: watchCron, parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 3600
      replicaRetryLimit: 1
      registries: registries
    }
    template: {
      containers: [ {
        name: 'watcher'
        image: image // kept in step with the server by infra/scripts/postdeploy.py
        command: [ 'ghidha-mcp' ]
        args: [ 'watch', '--report' ]
        resources: { cpu: json('0.5'), memory: '1Gi' }
        env: fullEnv
      } ]
    }
  }
}

output appId string = app.id
output appUrl string = 'https://${host}'
output mcpUrl string = mcpUrl
output jobId string = watcher.id
