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
param enablePromptShields bool = false

@description('Name (and subdomain) of the Content Safety resource. Must be globally unique.')
param contentSafetyName string = '${openAiName}-safety'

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

@description('Reasoning effort for the main model: off (gpt-4.1), none, low, medium or high. gpt-6.2-sol does not accept none; low is its cheapest setting.')
param chatReasoningEffort string = 'low'

@description('Reasoning effort for the helper model: off (gpt-4.1-mini), none, low, medium or high.')
param fastReasoningEffort string = 'none'

@description('false in this package: the old gpt-4.1 deployments are not re-deployed, so this works after they retire on 14 April 2027. Deployments that already exist are not deleted (incremental deploy), so before that date you can still switch back.')
param keepOldModels bool = false

@description('true in this package: GPT-6.2 Sol and GPT-5.4 mini. false switches back to gpt-4.1, which only works until it retires on 14 April 2027 (GitHub variable USE_NEW_MODELS).')
param useNewModels bool = true

// ---------------------------------------------------------------------------------------------------
// Network security
// ---------------------------------------------------------------------------------------------------
@description('Office/VPN public IP ranges (CIDR) allowed to reach storage, AI Search, Azure OpenAI and Cosmos DB directly (upload tickets, Data Explorer). Empty: private network only.')
param adminIpRanges array = []

@description('Virtual network for the App Service integration and the private endpoints.')
param vnetName string = '${appServiceName}-vnet'

@description('Front Door (Standard) profile in front of the App Service.')
param frontDoorProfileName string = '${appServiceName}-fd'

@description('Front Door endpoint name; its address is <name>-<random>.z01.azurefd.net.')
param frontDoorEndpointName string = appServiceName

@allowed([
  'Prevention'
  'Detection'
])
param wafMode string = 'Prevention'

@description('Requests per minute one client IP may send through Front Door.')
param wafRateLimitPerMinute int = 300

@description('Two-letter country codes allowed through Front Door, e.g. ["IN"]. Empty: no country filter.')
param allowedCountries array = []

@description('Microsoft Learn MCP for general guidance: always (every question, the default; about $18-41 a month for 20 engineers), fallback (only when our tickets do not cover it; about $2-10) or off.')
@allowed([
  'fallback'
  'always'
  'off'
])
param learnMcpMode string = 'always'

module network 'modules/network.bicep' = {
  name: 'networkDeploy'
  params: {
    location: location
    vnetName: vnetName
  }
}

module frontDoorProfile 'modules/frontdoor-profile.bicep' = {
  name: 'frontDoorProfileDeploy'
  params: {
    profileName: frontDoorProfileName
  }
}

module contentSafety 'modules/contentsafety.bicep' = if (enablePromptShields) {
  name: 'contentSafetyDeploy'
  params: {
    location: location
    contentSafetyName: contentSafetyName
  }
}

module storage 'modules/storage.bicep' = {
  name: 'storageDeploy'
  params: {
    location: location
    storageAccountName: storageAccountName
    storageContainerName: storageContainerName
    adminIpRanges: adminIpRanges
    searchServiceId: resourceId('Microsoft.Search/searchServices', searchServiceName)
  }
}

module openai 'modules/openai.bicep' = {
  name: 'openaiDeploy'
  params: {
    location: location
    openAiName: openAiName
    keepOldModels: keepOldModels
    useNewModels: useNewModels
    adminIpRanges: adminIpRanges
  }
}

module search 'modules/search.bicep' = {
  name: 'searchDeploy'
  params: {
    location: location
    searchServiceName: searchServiceName
    semanticSearch: semanticSearch
    adminIpRanges: adminIpRanges
  }
}

module cosmos 'modules/cosmos.bicep' = {
  name: 'cosmosDeploy'
  params: {
    location: location
    cosmosAccountName: cosmosAccountName
    historyRetentionDays: historyRetentionDays
    adminIpRanges: adminIpRanges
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
    chatDeployment: openai.outputs.chatDeploymentName
    fastDeployment: openai.outputs.fastDeploymentName
    // gpt-4.1 models take no reasoning setting ('off' = temperature only, as before)
    chatReasoningEffort: useNewModels ? chatReasoningEffort : 'off'
    fastReasoningEffort: useNewModels ? fastReasoningEffort : 'off'
    embeddingDeployment: 'embedding'
    searchEndpoint: search.outputs.endpoint
    cosmosEndpoint: cosmos.outputs.endpoint
    cosmosDbName: 'chatdb'
    cosmosContainer: 'history'
    contentSafetyEndpoint: enablePromptShields ? contentSafety!.outputs.endpoint : ''
    allowAttachments: allowAttachments
    // setup_search.py points the indexer at the 'documents' container
    storageAccountUrl: 'https://${storageAccountName}.blob.${environment().suffixes.storage}'
    storageContainerName: 'documents'
    appSubnetId: network.outputs.appSubnetId
    frontDoorId: frontDoorProfile.outputs.frontDoorId
    learnMcpMode: learnMcpMode
  }
}

module frontDoor 'modules/frontdoor.bicep' = {
  name: 'frontDoorDeploy'
  params: {
    profileName: frontDoorProfile.outputs.name
    appHostName: appService.outputs.defaultHostName
    endpointName: frontDoorEndpointName
    wafMode: wafMode
    rateLimitPerMinute: wafRateLimitPerMinute
    allowedCountries: allowedCountries
  }
}

// Private endpoints: the app reaches each service over a private IP in snet-pe.
module peStorage 'modules/privateendpoint.bicep' = {
  name: 'peStorageDeploy'
  params: {
    location: location
    name: 'pe-${storageAccountName}-blob'
    subnetId: network.outputs.privateEndpointSubnetId
    targetResourceId: storage.outputs.id
    groupId: 'blob'
    privateDnsZoneId: network.outputs.blobDnsZoneId
  }
}

module peSearch 'modules/privateendpoint.bicep' = {
  name: 'peSearchDeploy'
  params: {
    location: location
    name: 'pe-${searchServiceName}'
    subnetId: network.outputs.privateEndpointSubnetId
    targetResourceId: search.outputs.id
    groupId: 'searchService'
    privateDnsZoneId: network.outputs.searchDnsZoneId
  }
}

module peOpenAi 'modules/privateendpoint.bicep' = {
  name: 'peOpenAiDeploy'
  params: {
    location: location
    name: 'pe-${openAiName}'
    subnetId: network.outputs.privateEndpointSubnetId
    targetResourceId: openai.outputs.id
    groupId: 'account'
    privateDnsZoneId: network.outputs.openAiDnsZoneId
  }
}

module peCosmos 'modules/privateendpoint.bicep' = {
  name: 'peCosmosDeploy'
  params: {
    location: location
    name: 'pe-${cosmosAccountName}'
    subnetId: network.outputs.privateEndpointSubnetId
    targetResourceId: cosmos.outputs.id
    groupId: 'Sql'
    privateDnsZoneId: network.outputs.cosmosDnsZoneId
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
  }
}

@description('The chatbot address now: open this, not azurewebsites.net.')
output chatbotUrl string = 'https://${frontDoor.outputs.endpointHostName}'

@description('Add this as a Web redirect URI on the Entra app registration, or sign-in fails.')
output signInRedirectUri string = 'https://${frontDoor.outputs.endpointHostName}/.auth/login/aad/callback'
