param location string
param storageAccountName string
param storageContainerName string

@description('Container for original (unmasked) files. Only admins and the masking job can read it; the chatbot cannot.')
param rawContainerName string = 'documents-raw'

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

// Originals with client data. The sanitize workflow writes masked copies to the container above.
resource rawContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: rawContainerName
  properties: {
    publicAccess: 'None'
  }
}

output id string = storageAccount.id
output name string = storageAccount.name
output rawContainerName string = rawContainer.name
