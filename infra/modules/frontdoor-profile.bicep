// Azure Front Door profile (Standard). Created before the App Service so the App Service can be locked
// to this profile's unique ID (X-Azure-FDID header). Endpoint, route and WAF are in frontdoor.bicep.

param profileName string

@description('Seconds Front Door waits for the app to answer. Answers stream for up to a minute or more, so this is high.')
param originResponseTimeoutSeconds int = 240

resource profile 'Microsoft.Cdn/profiles@2024-02-01' = {
  name: profileName
  location: 'global'
  sku: {
    // Standard: custom WAF rules. Microsoft's managed Default Rule Set and bot protection need
    // Premium_AzureFrontDoor (about $330/month); the profile can be upgraded later without downtime.
    name: 'Standard_AzureFrontDoor'
  }
  properties: {
    originResponseTimeoutSeconds: originResponseTimeoutSeconds
  }
}

output name string = profile.name
output frontDoorId string = profile.properties.frontDoorId
