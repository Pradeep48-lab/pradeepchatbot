param location string
param searchServiceName string

@description('Semantic ranker plan. "free" = 1,000 semantic queries/month; "standard" = billed per 1,000 queries after the free monthly quota. Basic tier or higher is required.')
@allowed([
  'disabled'
  'free'
  'standard'
])
param semanticSearch string = 'standard'

@description('Public IP ranges (CIDR) of your office or VPN that may reach this service directly, e.g. to upload tickets or run Cosmos DB queries. Empty: nothing public, private network only.')
param adminIpRanges array = []

resource search 'Microsoft.Search/searchServices@2023-11-01' = {
  name: searchServiceName
  location: location
  sku: {
    name: 'basic'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    // RBAC only: admin and query API keys are disabled, so every call must use
    // Microsoft Entra ID (the app, the indexer and GitHub Actions already do).
    // authOptions must be omitted when local auth is disabled.
    disableLocalAuth: true
    // Semantic ranker re-orders hybrid (keyword + vector) results and scores their relevance
    semanticSearch: semanticSearch
    // Closed to the internet: the app queries it through its private endpoint. With admin IP ranges
    // set, only those can reach it directly; with none, public access is off. The deploy pipeline opens
    // its own runner IP for a few minutes while setup_search.py runs (see deploy.yml).
    publicNetworkAccess: empty(adminIpRanges) ? 'disabled' : 'enabled'
    networkRuleSet: {
      ipRules: [for ip in adminIpRanges: {
        value: ip
      }]
    }
  }
}

output id string = search.id
output principalId string = search.identity.principalId
output endpoint string = 'https://${search.name}.search.windows.net'
