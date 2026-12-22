// Everything that holds data: snapshots (Blob), pages and changes (PostgreSQL), credits (Redis),
// secrets and the webhook signing key (Key Vault), images (ACR). Local auth is off on all of them.
param location string
param tags object
@minLength(13)
param token string
param production bool
param databaseSize string
param principalId string
param principalName string

resource sa 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'stmcp${token}'
  location: location
  tags: tags
  sku: { name: 'Standard_ZRS' }
  kind: 'StorageV2'
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    defaultToOAuthAuthentication: true
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }

  resource blob 'blobServices' = {
    name: 'default'
    properties: { deleteRetentionPolicy: { enabled: true, days: 14 } }

    resource snapshots 'containers' = {
      name: 'snapshots'

      // Write once: a snapshot is evidence of what the site said. Lock the policy when retention is agreed.
      resource immutable 'immutabilityPolicies' = {
        name: 'default'
        properties: { immutabilityPeriodSinceCreationInDays: production ? 2555 : 1, allowProtectedAppendWrites: false }
      }
    }
  }
}

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-mcp-${token}'
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enablePurgeProtection: true
    softDeleteRetentionInDays: 90
  }

  // Signs webhook bodies (ES256). The private key never leaves the vault.
  resource signing 'keys' = {
    name: 'webhook-signing'
    properties: { kty: 'EC', curveName: 'P-256', keyOps: [ 'sign', 'verify' ] }
  }
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'crmcp${token}'
  location: location
  tags: tags
  sku: { name: 'Standard' }
  properties: { adminUserEnabled: false }
}

resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: 'psql-mcp-${token}'
  location: location
  tags: tags
  sku: production ? { name: 'Standard_D2ds_v5', tier: 'GeneralPurpose' } : { name: databaseSize, tier: 'Burstable' }
  properties: {
    version: '16'
    storage: { storageSizeGB: 32, autoGrow: 'Enabled' }
    backup: { backupRetentionDays: production ? 35 : 7, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: production ? 'ZoneRedundant' : 'Disabled' }
    authConfig: { activeDirectoryAuth: 'Enabled', passwordAuth: 'Disabled', tenantId: tenant().tenantId }
    network: { publicNetworkAccess: 'Enabled' }
  }

  // The Container Apps environment has no VNet, so its address is an Azure address. Sign-in still
  // needs an Entra token of the one admitted identity.
  resource allowAzure 'firewallRules' = {
    name: 'AllowAllAzureServicesAndResourcesWithinAzureIps'
    properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
  }

  resource db 'databases' = {
    name: 'ghidha_mcp'
    dependsOn: [ allowAzure ]
  }

  resource admin 'administrators' = {
    name: principalId
    properties: { principalType: 'ServicePrincipal', principalName: principalName, tenantId: tenant().tenantId }
    dependsOn: [ db ] // the server accepts one change at a time
  }
}

resource redis 'Microsoft.Cache/redisEnterprise@2025-04-01' = {
  name: 'amr-mcp-${token}'
  location: location
  tags: tags
  sku: { name: 'Balanced_B0' }
  properties: { minimumTlsVersion: '1.2' }

  resource db 'databases' = {
    name: 'default'
    properties: {
      clientProtocol: 'Encrypted'
      port: 10000
      clusteringPolicy: 'EnterpriseCluster' // one endpoint, so the plain async client works
      evictionPolicy: 'VolatileLRU'
      accessKeysAuthentication: 'Disabled'
    }

    resource access 'accessPolicyAssignments' = {
      name: 'mcp'
      properties: { accessPolicyName: 'default', user: { objectId: principalId } }
    }
  }
}

output storageName string = sa.name
output blobEndpoint string = sa.properties.primaryEndpoints.blob
output keyVaultName string = kv.name
output keyVaultUrl string = kv.properties.vaultUri
output registryName string = acr.name
output registryServer string = acr.properties.loginServer
output postgresHost string = pg.properties.fullyQualifiedDomainName
output redisHost string = redis.properties.hostName
