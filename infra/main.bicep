param location string
param storageAccountName string
param storageContainerName string
param openAiName string
param searchServiceName string
param cosmosAccountName string
param appServicePlanName string
param appServiceName string
param entraClientId string
param entraTenantId string
param githubActionPrincipalId string

@description('Deploy Azure AI Content Safety and turn on Prompt Shields in the app.')
param enablePromptShields bool = true

@description('Name (and subdomain) of the Content Safety resource. Must be globally unique.')
param contentSafetyName string = '${openAiName}-safety'

@description('Deploy Azure AI Language so the app also masks people\'s names and addresses (emails, phone numbers and ID numbers are masked by rules either way).')
param enablePiiDetection bool = true

@description('Name (and subdomain) of the Azure AI Language resource. Must be globally unique.')
param languageName string = '${openAiName}-language'

@description('Container for original files with client data (masked copies go to storageContainerName).')
param rawContainerName string = 'documents-raw'

@description('Allow screenshots, pasted pictures and file attachments in the chat. Off by default: they reach the AI unmasked. Turn on only in dev.')
param allowAttachments bool = false

@description('Days chat history is kept in Cosmos DB before it is deleted automatically. -1 keeps it forever.')
param historyRetentionDays int = 90

@description('Semantic ranker plan for AI Search: disabled, free (1,000 queries/month) or standard.')
@allowed([
  'disabled'
  'free'
  'standard'
])
param semanticSearch string = 'standard'

module contentSafety 'modules/contentsafety.bicep' = if (enablePromptShields) {
  name: 'contentSafetyDeploy'
  params: {
    location: location
    contentSafetyName: contentSafetyName
  }
}

module language 'modules/language.bicep' = if (enablePiiDetection) {
  name: 'languageDeploy'
  params: {
    location: location
    languageName: languageName
  }
}

module storage 'modules/storage.bicep' = {
  name: 'storageDeploy'
  params: {
    location: location
    storageAccountName: storageAccountName
    storageContainerName: storageContainerName
    rawContainerName: rawContainerName
  }
}

module openai 'modules/openai.bicep' = {
  name: 'openaiDeploy'
  params: {
    location: location
    openAiName: openAiName
  }
}

module search 'modules/search.bicep' = {
  name: 'searchDeploy'
  params: {
    location: location
    searchServiceName: searchServiceName
    semanticSearch: semanticSearch
  }
}

module cosmos 'modules/cosmos.bicep' = {
  name: 'cosmosDeploy'
  params: {
    location: location
    cosmosAccountName: cosmosAccountName
    historyRetentionDays: historyRetentionDays
  }
}

module appService 'modules/appservice.bicep' = {
  name: 'appServiceDeploy'
  params: {
    location: location
    appServicePlanName: appServicePlanName
    appServiceName: appServiceName
    entraClientId: entraClientId
    entraTenantId: entraTenantId
    openAiEndpoint: openai.outputs.endpoint
    chatDeployment: 'chat'
    fastDeployment: 'chat-mini'
    embeddingDeployment: 'embedding'
    searchEndpoint: search.outputs.endpoint
    cosmosEndpoint: cosmos.outputs.endpoint
    cosmosDbName: 'chatdb'
    cosmosContainer: 'history'
    contentSafetyEndpoint: enablePromptShields ? contentSafety!.outputs.endpoint : ''
    languageEndpoint: enablePiiDetection ? language!.outputs.endpoint : ''
    allowAttachments: allowAttachments
    // setup_search.py points the indexer at the 'documents' container
    storageAccountUrl: 'https://${storageAccountName}.blob.${environment().suffixes.storage}'
    storageContainerName: 'documents'
  }
}

module roles 'modules/roles.bicep' = {
  name: 'rolesDeploy'
  params: {
    appPrincipalId: appService.outputs.principalId
    searchPrincipalId: search.outputs.principalId
    githubActionPrincipalId: githubActionPrincipalId
    storageAccountId: storage.outputs.id
    openAiAccountId: openai.outputs.id
    searchAccountId: search.outputs.id
    cosmosAccountId: cosmos.outputs.id
    contentSafetyAccountId: enablePromptShields ? contentSafety!.outputs.id : ''
    languageAccountId: enablePiiDetection ? language!.outputs.id : ''
    rawContainerName: storage.outputs.rawContainerName
  }
}
