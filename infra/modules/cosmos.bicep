param location string
param cosmosAccountName string

@description('Days chat history is kept before Cosmos DB deletes it automatically (time to live). -1 keeps it forever.')
param historyRetentionDays int = 90

@description('Public IP ranges (CIDR) of your office or VPN that may reach this service directly, e.g. to upload tickets or run Cosmos DB queries. Empty: nothing public, private network only.')
param adminIpRanges array = []

resource cosmosAccount 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: cosmosAccountName
  location: location
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    locations: [
      {
        locationName: location
        failoverPriority: 0
        isZoneRedundant: false
      }
    ]
    capabilities: [
      {
        name: 'EnableServerless'
      }
    ]
    // Account keys off: data access only through Entra ID data-plane roles
    disableLocalAuth: true
    // Databases/containers can only be changed through Azure Resource Manager (Bicep), not with keys
    disableKeyBasedMetadataWriteAccess: true
    minimalTlsVersion: 'Tls12'
    // Closed to the internet: the app reads and writes history through its private endpoint. With admin
    // IP ranges set, only those can reach it directly (e.g. Data Explorer queries); with none, public
    // access is off.
    publicNetworkAccess: empty(adminIpRanges) ? 'Disabled' : 'Enabled'
    ipRules: [for ip in adminIpRanges: {
      ipAddressOrRange: ip
    }]
  }
}

resource sqlDatabase 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: cosmosAccount
  name: 'chatdb'
  properties: {
    resource: {
      id: 'chatdb'
    }
  }
}

resource sqlContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: sqlDatabase
  name: 'history'
  properties: {
    resource: {
      id: 'history'
      partitionKey: {
        paths: [
          '/sessionId'
        ]
        kind: 'Hash'
      }
      // Chat history (questions, answers, summaries) expires automatically. This also applies to
      // existing items: anything older than the limit is deleted shortly after this is deployed.
      defaultTtl: historyRetentionDays > 0 ? historyRetentionDays * 86400 : -1
    }
  }
}

output id string = cosmosAccount.id
output name string = cosmosAccount.name
output endpoint string = cosmosAccount.properties.documentEndpoint
