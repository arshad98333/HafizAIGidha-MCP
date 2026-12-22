param location string
param tags object
param token string
param ownerEmail string

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-mcp-${token}'
  location: location
  tags: tags
  properties: { sku: { name: 'PerGB2018' }, retentionInDays: 90 }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-mcp-${token}'
  location: location
  tags: tags
  kind: 'web'
  properties: { Application_Type: 'web', WorkspaceResourceId: logs.id, DisableLocalAuth: true }
}

resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = if (!empty(ownerEmail)) {
  name: 'ag-mcp-${token}'
  location: 'global'
  tags: tags
  properties: {
    groupShortName: 'ghidha-mcp'
    enabled: true
    emailReceivers: [ { name: 'owner', emailAddress: ownerEmail, useCommonAlertSchema: true } ]
  }
}

// Tool failures return HTTP 200, so these look at the server's own metrics, not at status codes.
var alerts = [
  {
    name: 'tool-errors'
    description: 'Over 20% of tool calls failed for reasons other than caller mistakes (docs/runbook.md)'
    severity: 2
    query: 'customMetrics | where name == "tool_calls_total" | extend outcome = tostring(customDimensions.outcome) | summarize total = sum(valueSum), bad = sumif(valueSum, outcome in ("crash", "web_unavailable", "credits_exhausted")) | where total >= 10 and bad / total > 0.2'
  }
  {
    name: 'poisoned-page'
    description: 'An official page contained text aimed at AI models (docs/runbook.md)'
    severity: 1
    query: 'customMetrics | where name == "web_injection_blocked_total" | summarize n = sum(valueSum) | where n > 0'
  }
  {
    name: 'watch-pages-failing'
    description: 'More than a third of watched pages could not be checked (docs/runbook.md)'
    severity: 2
    query: 'customMetrics | where name == "watch_pages_total" | summarize total = sum(valueSum), bad = sumif(valueSum, tostring(customDimensions.outcome) in ("failed", "suspect")) | where total >= 5 and bad / total > 0.33'
  }
  {
    name: 'candidates-not-delivered'
    description: 'GHIDHA is not accepting corpus candidates (docs/runbook.md)'
    severity: 2
    query: 'customMetrics | where name == "candidates_sent_total" | where tostring(customDimensions.result) in ("retry", "rejected") | summarize n = sum(valueSum) | where n >= 3'
  }
  {
    name: 'secret-in-logs'
    description: 'A credential reached a log line and was masked; find where it came from (docs/runbook.md)'
    severity: 1
    query: 'customMetrics | where name == "secrets_scrubbed_total" | summarize n = sum(valueSum) | where n > 0'
  }
]

resource rules 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = [for a in alerts: if (!empty(ownerEmail)) {
  name: 'alert-${a.name}-${token}'
  location: location
  tags: tags
  properties: {
    description: a.description
    severity: a.severity
    enabled: true
    scopes: [ appInsights.id ]
    evaluationFrequency: 'PT15M'
    windowSize: 'PT1H'
    criteria: {
      allOf: [ {
        query: a.query
        timeAggregation: 'Count'
        operator: 'GreaterThan'
        threshold: 0
        failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
      } ]
    }
    actions: { actionGroups: [ actionGroup.id ] }
  }
}]

output logAnalyticsId string = logs.id
output appInsightsName string = appInsights.name
output appInsightsId string = appInsights.id
output connectionString string = appInsights.properties.ConnectionString
