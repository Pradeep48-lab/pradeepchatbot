param appPrincipalId string
param searchPrincipalId string
param githubActionPrincipalId string
param storageAccountId string
param openAiAccountId string
param searchAccountId string
param cosmosAccountId string
@description('Content Safety resource ID; empty when Prompt Shields is turned off.')
param contentSafetyAccountId string = ''
@description('Azure AI Language resource ID; empty when PII detection is turned off.')
param languageAccountId string = ''
@description('Container holding the original (unmasked) files.')
param rawContainerName string = 'documents-raw'

var roleCognitiveServicesOpenAIUser = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
var roleCognitiveServicesUser = 'a97b65f3-24c7-4388-baec-2e87135dc908'
var roleSearchIndexDataReader = '1407120a-92aa-4202-b7e9-c0e197c71c8f'
var roleStorageBlobDataReader = '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'
var roleStorageBlobDataContributor = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
var roleStorageBlobDataOwner = 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
var roleSearchServiceContributor = '7ca78c08-252a-4471-8644-bb5ff32d4ba0'
var roleSearchIndexDataContributor = '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
var cosmosDataContributorRoleId = '00000000-0000-0000-0000-000000000002'

resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: last(split(storageAccountId, '/'))

  resource blobService 'blobServices' existing = {
    name: 'default'

    resource documentsContainer 'containers' existing = {
      name: 'documents'
    }

    resource rawContainer 'containers' existing = {
      name: rawContainerName
    }
  }
}
resource openAiAccount 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = {
  name: last(split(openAiAccountId, '/'))
}
resource searchAccount 'Microsoft.Search/searchServices@2023-11-01' existing = {
  name: last(split(searchAccountId, '/'))
}
resource cosmosAccount 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' existing = {
  name: last(split(cosmosAccountId, '/'))
}

resource contentSafetyAccount 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = if (!empty(contentSafetyAccountId)) {
  name: empty(contentSafetyAccountId) ? 'none' : last(split(contentSafetyAccountId, '/'))
}

// 1. APP SERVICE ROLES
// App -> Storage: read-only, and only the 'documents' container, so references can open source files
resource appDocumentsReaderRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appPrincipalId, storageAccountId, 'documents', roleStorageBlobDataReader)
  scope: storageAccount::blobService::documentsContainer
  properties: {
    principalId: appPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleStorageBlobDataReader)
    principalType: 'ServicePrincipal'
  }
}

resource languageAccount 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = if (!empty(languageAccountId)) {
  name: empty(languageAccountId) ? 'none' : last(split(languageAccountId, '/'))
}

// App -> Azure AI Language: mask names and addresses with its managed identity
resource appLanguageRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(languageAccountId)) {
  name: guid(appPrincipalId, languageAccountId, roleCognitiveServicesUser)
  scope: languageAccount
  properties: {
    principalId: appPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleCognitiveServicesUser)
    principalType: 'ServicePrincipal'
  }
}

// App -> Content Safety: call Prompt Shields with its managed identity
resource appContentSafetyRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(contentSafetyAccountId)) {
  name: guid(appPrincipalId, contentSafetyAccountId, roleCognitiveServicesUser)
  scope: contentSafetyAccount
  properties: {
    principalId: appPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleCognitiveServicesUser)
    principalType: 'ServicePrincipal'
  }
}

resource appOpenAiRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appPrincipalId, openAiAccountId, roleCognitiveServicesOpenAIUser)
  scope: openAiAccount
  properties: {
    principalId: appPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleCognitiveServicesOpenAIUser)
    principalType: 'ServicePrincipal'
  }
}
resource appSearchRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appPrincipalId, searchAccountId, roleSearchIndexDataReader)
  scope: searchAccount
  properties: {
    principalId: appPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleSearchIndexDataReader)
    principalType: 'ServicePrincipal'
  }
}
resource cosmosRoleAssignment 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmosAccount
  name: guid(appPrincipalId, cosmosAccountId, cosmosDataContributorRoleId)
  properties: {
    roleDefinitionId: '${cosmosAccountId}/sqlRoleDefinitions/${cosmosDataContributorRoleId}'
    principalId: appPrincipalId
    scope: cosmosAccountId
  }
}

// 2. AI SEARCH ROLES
// Search -> Storage: the indexer reads only the 'documents' container, not the whole account
resource searchStorageRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(searchPrincipalId, storageAccountId, 'documents', roleStorageBlobDataReader)
  scope: storageAccount::blobService::documentsContainer
  properties: {
    principalId: searchPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleStorageBlobDataReader)
    principalType: 'ServicePrincipal'
  }
}
resource searchOpenAiRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(searchPrincipalId, openAiAccountId, roleCognitiveServicesOpenAIUser)
  scope: openAiAccount
  properties: {
    principalId: searchPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleCognitiveServicesOpenAIUser)
    principalType: 'ServicePrincipal'
  }
}

// 3. GITHUB ACTIONS ROLES
// Masking job (sanitize.yml): reads and copies originals in the raw container...
resource githubRawContainerRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(githubActionPrincipalId, storageAccountId, rawContainerName, roleStorageBlobDataContributor)
  scope: storageAccount::blobService::rawContainer
  properties: {
    principalId: githubActionPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleStorageBlobDataContributor)
    principalType: 'ServicePrincipal'
  }
}

// ...and writes masked copies to 'documents'. Owner (not Contributor) because deleting old blob
// versions, which still hold the unmasked text, needs the deleteBlobVersion permission.
resource githubDocumentsContainerRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(githubActionPrincipalId, storageAccountId, 'documents', roleStorageBlobDataOwner)
  scope: storageAccount::blobService::documentsContainer
  properties: {
    principalId: githubActionPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleStorageBlobDataOwner)
    principalType: 'ServicePrincipal'
  }
}

// Masking job -> Azure AI Language: detect names and addresses
resource githubLanguageRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(languageAccountId)) {
  name: guid(githubActionPrincipalId, languageAccountId, roleCognitiveServicesUser)
  scope: languageAccount
  properties: {
    principalId: githubActionPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleCognitiveServicesUser)
    principalType: 'ServicePrincipal'
  }
}

resource githubSearchServiceRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(githubActionPrincipalId, searchAccountId, roleSearchServiceContributor)
  scope: searchAccount
  properties: {
    principalId: githubActionPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleSearchServiceContributor)
    principalType: 'ServicePrincipal'
  }
}
resource githubSearchDataRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(githubActionPrincipalId, searchAccountId, roleSearchIndexDataContributor)
  scope: searchAccount
  properties: {
    principalId: githubActionPrincipalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleSearchIndexDataContributor)
    principalType: 'ServicePrincipal'
  }
}
