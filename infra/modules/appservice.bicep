/*
  infra/modules/appservice.bicep

  REQUIRED RBAC ROLES:
  1. Deployment Principal (GitHub Actions Service Principal) — Resource Group Scope (Manual Prerequisite):
     - Contributor: Provisions and updates all Azure resources.
     - User Access Administrator (or Role Based Access Control Administrator):
       Grants Microsoft.Authorization/roleAssignments/write so infra/modules/roles.bicep
       can assign Managed Identity permissions without AuthorizationFailed errors.

  2. App Service System-Assigned Managed Identity — Assigned Automatically via roles.bicep / cosmos.bicep:
     - Cognitive Services OpenAI User (on Azure OpenAI)
     - Search Index Data Reader (on Azure AI Search)
     - Cosmos DB Built-in Data Contributor (on Azure Cosmos DB, Role ID: 00000000-0000-0000-0000-000000000002)
*/

param location string = resourceGroup().location
param appServicePlanName string
param appServiceName string
param openAiEndpoint string
param chatDeployment string = 'chat'
@description('Fast model deployment for follow-up rewriting and conversation summaries.')
param fastDeployment string = 'chat-mini'
param embeddingDeployment string = 'embedding'
@description('Reasoning effort for the main model (see src/app/models.py).')
param chatReasoningEffort string = 'low'
@description('Reasoning effort for the helper model (see src/app/models.py).')
param fastReasoningEffort string = 'none'
param searchEndpoint string
param cosmosEndpoint string
param cosmosDbName string = 'chatdb'
param cosmosContainer string = 'history'
param entraClientId string
param entraTenantId string

@description('Azure AI Content Safety endpoint for Prompt Shields. Empty turns Prompt Shields off.')
param contentSafetyEndpoint string = ''

@description('Allow attachments and pasted pictures in the chat (dev only).')
param allowAttachments bool = false


@description('Blob endpoint of the storage account that holds the source documents, e.g. https://<name>.blob.core.windows.net')
param storageAccountUrl string

@description('Container the indexer reads; references open files from here.')
param storageContainerName string = 'documents'

@description('Subnet the App Service joins (VNet integration) to reach the private endpoints.')
param appSubnetId string

@description('Front Door profile ID (X-Azure-FDID). Only requests from this Front Door reach the app.')
param frontDoorId string

@description('Microsoft Learn MCP for general guidance: fallback, always or off (see src/app/learnmcp.py).')
param learnMcpMode string = 'fallback'

param rateLimitPerMinute int = 20
param rateLimitPerDay int = 500

resource appServicePlan 'Microsoft.Web/serverfarms@2022-09-01' = {
  name: appServicePlanName
  location: location
  sku: {
    name: 'B1'
    tier: 'Basic'
  }
  kind: 'linux'
  properties: {
    reserved: true
  }
}

resource appServiceApp 'Microsoft.Web/sites@2022-09-01' = {
  name: appServiceName
  location: location
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    serverFarmId: appServicePlan.id
    httpsOnly: true
    // Joins the private network so Azure OpenAI, AI Search, Cosmos DB and storage are reached over their
    // private endpoints. Only private-address traffic goes through it (Route All off), so calls to the
    // public Microsoft Learn MCP server still leave through the app's normal outbound addresses.
    virtualNetworkSubnetId: appSubnetId
    siteConfig: {
      vnetRouteAllEnabled: false
      // Only our Front Door may reach the site: Front Door's service tag AND this profile's unique ID.
      // Everything else, including the old azurewebsites.net address in a browser, gets 403.
      ipSecurityRestrictionsDefaultAction: 'Deny'
      ipSecurityRestrictions: [
        {
          name: 'AllowOurFrontDoor'
          action: 'Allow'
          tag: 'ServiceTag'
          ipAddress: 'AzureFrontDoor.Backend'
          priority: 100
          headers: {
            'x-azure-fdid': [
              frontDoorId
            ]
          }
        }
      ]
      // The deployment site (Kudu/SCM) keeps its own rules: GitHub Actions deploys to it with Entra ID
      // (OIDC). Username/password publishing is off (basicPublishingCredentialsPolicies below).
      scmIpSecurityRestrictionsUseMain: false
      scmIpSecurityRestrictionsDefaultAction: 'Allow'
      linuxFxVersion: 'PYTHON|3.13'
      ftpsState: 'Disabled'
      alwaysOn: true
      minTlsVersion: '1.2'
      scmMinTlsVersion: '1.2'
      http20Enabled: true
      remoteDebuggingEnabled: false
      appSettings: [
        {
          name: 'AZURE_CONTENT_SAFETY_ENDPOINT'
          value: contentSafetyEndpoint
        }
        {
          name: 'ALLOW_ATTACHMENTS'
          value: allowAttachments ? 'true' : 'false'
        }
        {
          name: 'AZURE_STORAGE_ACCOUNT_URL'
          value: storageAccountUrl
        }
        {
          name: 'AZURE_STORAGE_CONTAINER'
          value: storageContainerName
        }
        {
          name: 'LEARN_MCP_MODE'
          value: learnMcpMode
        }
        {
          name: 'RATE_LIMIT_PER_MINUTE'
          value: string(rateLimitPerMinute)
        }
        {
          name: 'RATE_LIMIT_PER_DAY'
          value: string(rateLimitPerDay)
        }
        // Ensures Azure Oryx runs `pip install -r requirements.txt` during zip deployments.
        // Do NOT set WEBSITE_RUN_FROM_PACKAGE = '1' alongside this setting.
        {
          name: 'SCM_DO_BUILD_DURING_DEPLOYMENT'
          value: 'true'
        }
        {
          name: 'AZURE_OPENAI_ENDPOINT'
          value: openAiEndpoint
        }
        {
          name: 'AZURE_OPENAI_CHAT_DEPLOYMENT'
          value: chatDeployment
        }
        {
          name: 'AZURE_OPENAI_FAST_DEPLOYMENT'
          value: fastDeployment
        }
        {
          name: 'AZURE_OPENAI_EMBEDDING_DEPLOYMENT'
          value: embeddingDeployment
        }
        {
          name: 'AZURE_OPENAI_API_VERSION'
          value: 'v1'
        }
        {
          name: 'AZURE_OPENAI_CHAT_REASONING_EFFORT'
          value: chatReasoningEffort
        }
        {
          name: 'AZURE_OPENAI_FAST_REASONING_EFFORT'
          value: fastReasoningEffort
        }
        {
          name: 'AZURE_SEARCH_ENDPOINT'
          value: searchEndpoint
        }
        {
          name: 'AZURE_SEARCH_INDEX'
          value: 'documents-index'
        }
        {
          name: 'AZURE_COSMOS_ENDPOINT'
          value: cosmosEndpoint
        }
        {
          name: 'AZURE_COSMOS_DB_NAME'
          value: cosmosDbName
        }
        {
          name: 'AZURE_COSMOS_CONTAINER_NAME'
          value: cosmosContainer
        }
      ]
    }
  }
}

// Turn off FTP and Kudu (SCM) username/password publishing credentials.
// GitHub Actions deploys with OIDC (azure/login) and is unaffected.
resource ftpBasicAuth 'Microsoft.Web/sites/basicPublishingCredentialsPolicies@2022-09-01' = {
  parent: appServiceApp
  name: 'ftp'
  properties: {
    allow: false
  }
}

resource scmBasicAuth 'Microsoft.Web/sites/basicPublishingCredentialsPolicies@2022-09-01' = {
  parent: appServiceApp
  name: 'scm'
  properties: {
    allow: false
  }
}

resource authSettings 'Microsoft.Web/sites/config@2022-09-01' = {
  name: 'authsettingsV2'
  parent: appServiceApp
  properties: {
    platform: {
      enabled: true
    }
    // Behind Front Door: build sign-in redirects from the X-Forwarded-Host header, so users return to the
    // Front Door address, not azurewebsites.net (which now refuses direct visits).
    httpSettings: {
      forwardProxy: {
        convention: 'Standard'
      }
    }
    globalValidation: {
      requireAuthentication: true
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureActiveDirectory'
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: entraClientId
          openIdIssuer: uri(environment().authentication.loginEndpoint, '${entraTenantId}/v2.0')
        }
      }
    }
  }
}

output appServiceId string = appServiceApp.id
output appServiceName string = appServiceApp.name
output appServiceUrl string = 'https://${appServiceApp.properties.defaultHostName}'
output defaultHostName string = appServiceApp.properties.defaultHostName
output principalId string = appServiceApp.identity.principalId
