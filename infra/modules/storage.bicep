param location string
param storageAccountName string
param storageContainerName string

@description('Public IP ranges (CIDR) of your office or VPN that may reach this service directly, e.g. to upload tickets or run Cosmos DB queries. Empty: nothing public, private network only.')
param adminIpRanges array = []

@description('Resource ID of the AI Search service: its indexer may read the documents through the firewall (resource instance rule).')
param searchServiceId string


resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageAccountName
  location: location
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    // Account keys and SAS tokens off: access only through Entra ID roles.
    // The AI Search indexer already connects with its managed identity (ResourceId=...).
    allowSharedKeyAccess: false
    // Portal uses your Entra sign-in for blob access by default
    defaultToOAuthAuthentication: true
    // Closed to the internet. The app reads blobs through its private endpoint; the AI Search indexer is
    // let in by a resource instance rule (it signs in with its managed identity); only the admin IP
    // ranges can reach it directly (storage IP rules take bare addresses, not /32).
    publicNetworkAccess: 'Enabled'
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'AzureServices'
      ipRules: [for ip in adminIpRanges: {
        value: replace(ip, '/32', '')
        action: 'Allow'
      }]
      resourceAccessRules: [
        {
          tenantId: subscription().tenantId
          resourceId: searchServiceId
        }
      ]
    }
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storageAccount
  name: 'default'
  properties: {
    // Recover documents that are deleted or overwritten by mistake
    deleteRetentionPolicy: {
      enabled: true
      days: 14
    }
    containerDeleteRetentionPolicy: {
      enabled: true
      days: 14
    }
    isVersioningEnabled: true
  }
}

resource container 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: storageContainerName
  properties: {
    publicAccess: 'None'
  }
}


output id string = storageAccount.id
output name string = storageAccount.name
