/*
  infra/modules/language.bicep

  Azure AI Language, used by the app (src/app/pii.py) to find personal data the masking rules
  can't: people's names and postal addresses. Emails, phone numbers, card, Aadhaar and PAN
  numbers are masked by rules in the app even without this resource.

  Keys are disabled; the App Service calls it with its managed identity
  (Cognitive Services User role, assigned in roles.bicep).
  S is billed per 1,000 text records (1,000 characters each); F0 is free with a monthly limit.
*/

param location string
param languageName string

@allowed([
  'F0'
  'S'
])
param sku string = 'S'

resource language 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: languageName
  location: location
  kind: 'TextAnalytics'
  sku: {
    name: sku
  }
  properties: {
    customSubDomainName: languageName // required for Entra ID authentication
    publicNetworkAccess: 'Enabled'
    disableLocalAuth: true
  }
}

output id string = language.id
output name string = language.name
output endpoint string = language.properties.endpoint
