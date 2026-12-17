param location string
param openAiName string

@description('Embedding throughput in thousands of tokens per minute. The nightly indexer embeds every changed ticket; 50 was too low and runs timed out. Billing is per token, so a higher limit costs nothing extra. Must fit within your quota.')
param embeddingCapacity int = 325

@description('Public IP ranges (CIDR) of your office or VPN that may reach this service directly, e.g. to upload tickets or run Cosmos DB queries. Empty: nothing public, private network only.')
param adminIpRanges array = []

resource openAiAccount 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: openAiName
  location: location
  sku: {
    name: 'S0'
  }
  kind: 'OpenAI'
  properties: {
    customSubDomainName: openAiName
    // Closed to the internet: the app calls it through its private endpoint. AI Search (indexer
    // embeddings and query vectorizer) gets in as a trusted Azure service with its managed identity.
    publicNetworkAccess: 'Enabled'
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'AzureServices'
      ipRules: [for ip in adminIpRanges: {
        value: ip
      }]
    }
    // API keys off: only Microsoft Entra ID (managed identity / RBAC) can call the models
    disableLocalAuth: true
  }
}

resource embeddingDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: openAiAccount
  name: 'embedding'
  sku: {
    name: 'GlobalStandard'
    capacity: embeddingCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'text-embedding-3-large'
      version: '1'
    }
  }
}

@description('false (today): the app uses gpt-4.1 (chat) and gpt-4.1-mini (chat-mini). true: also deploys the new models (chat-v2, chat-mini-v2) and the app uses them. Switch BEFORE 14 April 2027, when gpt-4.1 retires.')
param useNewModels bool = false

@description('New answer model, used when useNewModels is true.')
param chatModelName string = 'gpt-6.2-sol'
param chatModelVersion string = '2026-11-17'
@description('Main model throughput in thousands of tokens per minute. Must fit within your quota.')
param chatCapacity int = 50

@description('Helper-task model (follow-up rewriting, summaries, data-question check).')
param fastModelName string = 'gpt-5.4-mini'
param fastModelVersion string = '2026-03-17'
param fastCapacity int = 50

@description('After switching (useNewModels true): keep the old gpt-4.1 deployments for instant rollback until they retire on 14 April 2027. Ignored while useNewModels is false (the old models are always deployed then).')
param keepOldModels bool = true

// Current models: gpt-4.1 and gpt-4.1-mini. In use while useNewModels is false; after the switch they are
// kept (keepOldModels) so the app can be pointed back at them until they retire.
resource chatDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (!useNewModels || keepOldModels) {
  parent: openAiAccount
  name: 'chat'
  sku: {
    name: 'GlobalStandard'
    capacity: 50
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'gpt-4.1'
      version: '2025-04-14'
    }
  }
  dependsOn: [
    embeddingDeployment
  ]
}

resource fastDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (!useNewModels || keepOldModels) {
  parent: openAiAccount
  name: 'chat-mini'
  sku: {
    name: 'GlobalStandard'
    capacity: 50
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'gpt-4.1-mini'
      version: '2025-04-14'
    }
  }
  dependsOn: [
    chatDeployment
  ]
}

// New models, deployed only when useNewModels is true. Separate deployments, so switching back is an
// app-setting change. Azure deploys one model at a time per account, hence the dependsOn chain.
resource chatV2Deployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (useNewModels) {
  parent: openAiAccount
  name: 'chat-v2'
  sku: {
    name: 'GlobalStandard'
    capacity: chatCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: chatModelName
      version: chatModelVersion
    }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  dependsOn: [
    embeddingDeployment
    fastDeployment
  ]
}

resource fastV2Deployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (useNewModels) {
  parent: openAiAccount
  name: 'chat-mini-v2'
  sku: {
    name: 'GlobalStandard'
    capacity: fastCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: fastModelName
      version: fastModelVersion
    }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  dependsOn: [
    chatV2Deployment
  ]
}

output id string = openAiAccount.id
output name string = openAiAccount.name
output endpoint string = openAiAccount.properties.endpoint
output chatDeploymentName string = useNewModels ? 'chat-v2' : 'chat'
output fastDeploymentName string = useNewModels ? 'chat-mini-v2' : 'chat-mini'
