// Private network for the chatbot.
// - snet-app: the App Service connects into the network here (VNet integration) to reach the services
//   below over private IPs.
// - snet-pe: one private endpoint per service (storage, AI Search, Azure OpenAI, Cosmos DB).
// - Private DNS zones make the normal service names (e.g. <name>.openai.azure.com) resolve to those
//   private IPs inside the network, so the app's settings and code don't change.

param location string
param vnetName string
@description('Address space of the virtual network.')
param addressPrefix string = '10.20.0.0/16'
param appSubnetPrefix string = '10.20.1.0/26'
param privateEndpointSubnetPrefix string = '10.20.2.0/27'

var dnsZoneNames = [
  'privatelink.blob.${environment().suffixes.storage}'
  'privatelink.search.windows.net'
  'privatelink.openai.azure.com'
  'privatelink.documents.azure.com'
]

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: vnetName
  location: location
  properties: {
    addressSpace: {
      addressPrefixes: [
        addressPrefix
      ]
    }
    subnets: [
      {
        name: 'snet-app'
        properties: {
          addressPrefix: appSubnetPrefix
          delegations: [
            {
              name: 'appservice'
              properties: {
                serviceName: 'Microsoft.Web/serverFarms'
              }
            }
          ]
        }
      }
      {
        name: 'snet-pe'
        properties: {
          addressPrefix: privateEndpointSubnetPrefix
          privateEndpointNetworkPolicies: 'Disabled'
        }
      }
    ]
  }
}

resource dnsZones 'Microsoft.Network/privateDnsZones@2024-06-01' = [for zone in dnsZoneNames: {
  name: zone
  location: 'global'
}]

resource dnsLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = [for (zone, i) in dnsZoneNames: {
  parent: dnsZones[i]
  name: '${vnetName}-link'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: vnet.id
    }
  }
}]

output vnetId string = vnet.id
output appSubnetId string = '${vnet.id}/subnets/snet-app'
output privateEndpointSubnetId string = '${vnet.id}/subnets/snet-pe'
output blobDnsZoneId string = dnsZones[0].id
output searchDnsZoneId string = dnsZones[1].id
output openAiDnsZoneId string = dnsZones[2].id
output cosmosDnsZoneId string = dnsZones[3].id
