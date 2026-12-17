// Front Door endpoint, route to the App Service, and the WAF policy (custom rules, Standard tier).
//
// Front Door Standard does not support Microsoft's managed rule sets (Default Rule Set / OWASP), so
// this policy uses custom rules that cover the most common attacks on this app:
//   1. Rate limit per client IP          (stops floods and scripted abuse)
//   2. Block scanner paths              (/.env, /.git, wp-admin, phpmyadmin, ...)
//   3. Block injection in the URL        (script tags, javascript:, SQL "union select", path traversal)
//   4. Optional country allow-list       (block everyone outside the listed countries)
// To get the managed Default Rule Set and bot protection, upgrade the profile to Premium and add
// a managedRules section to this policy.

param profileName string
@description('The App Service default host name, e.g. app-rag-frontend-dev.azurewebsites.net')
param appHostName string
param endpointName string

@allowed([
  'Prevention'
  'Detection'
])
@description('Prevention blocks matching requests; Detection only logs them (use it first if you are unsure).')
param wafMode string = 'Prevention'

@description('Requests one client IP may make per minute before it is blocked for the rest of that minute.')
param rateLimitPerMinute int = 300

@description('Two-letter country codes allowed to use the chatbot, e.g. ["IN","US"]. Empty: no country filter.')
param allowedCountries array = []

resource profile 'Microsoft.Cdn/profiles@2024-02-01' existing = {
  name: profileName
}

resource endpoint 'Microsoft.Cdn/profiles/afdEndpoints@2024-02-01' = {
  parent: profile
  name: endpointName
  location: 'global'
  properties: {
    enabledState: 'Enabled'
  }
}

resource originGroup 'Microsoft.Cdn/profiles/originGroups@2024-02-01' = {
  parent: profile
  name: 'app'
  properties: {
    loadBalancingSettings: {
      sampleSize: 4
      successfulSamplesRequired: 3
      additionalLatencyInMilliseconds: 50
    }
    // One origin only, so no health probe: probes would hit the sign-in redirect and add traffic.
    sessionAffinityState: 'Disabled'
  }
}

resource origin 'Microsoft.Cdn/profiles/originGroups/origins@2024-02-01' = {
  parent: originGroup
  name: 'appservice'
  properties: {
    hostName: appHostName
    originHostHeader: appHostName
    httpPort: 80
    httpsPort: 443
    priority: 1
    weight: 1000
    enabledState: 'Enabled'
    enforceCertificateNameCheck: true
  }
}

resource route 'Microsoft.Cdn/profiles/afdEndpoints/routes@2024-02-01' = {
  parent: endpoint
  name: 'all'
  dependsOn: [
    origin
  ]
  properties: {
    originGroup: {
      id: originGroup.id
    }
    supportedProtocols: [
      'Http'
      'Https'
    ]
    patternsToMatch: [
      '/*'
    ]
    forwardingProtocol: 'HttpsOnly'
    httpsRedirect: 'Enabled'
    linkToDefaultDomain: 'Enabled'
    enabledState: 'Enabled'
    // No caching: every page and answer is per user.
  }
}

var baseRules = [
  {
    name: 'RateLimitPerIp'
    priority: 10
    enabledState: 'Enabled'
    ruleType: 'RateLimitRule'
    rateLimitDurationInMinutes: 1
    rateLimitThreshold: rateLimitPerMinute
    matchConditions: [
      {
        matchVariable: 'RequestUri'
        operator: 'Any'
        matchValue: []
      }
    ]
    action: 'Block'
  }
  {
    name: 'BlockScannerPaths'
    priority: 20
    enabledState: 'Enabled'
    ruleType: 'MatchRule'
    matchConditions: [
      {
        matchVariable: 'RequestUri'
        operator: 'Contains'
        transforms: [
          'UrlDecode'
          'Lowercase'
        ]
        matchValue: [
          '/.env'
          '/.git'
          'wp-admin'
          'wp-login'
          'phpmyadmin'
          'xmlrpc.php'
          '/etc/passwd'
          '/cgi-bin/'
          '/.aws/'
          '/actuator'
        ]
      }
    ]
    action: 'Block'
  }
  {
    name: 'BlockUrlInjection'
    priority: 30
    enabledState: 'Enabled'
    ruleType: 'MatchRule'
    matchConditions: [
      {
        matchVariable: 'RequestUri'
        operator: 'Contains'
        transforms: [
          'UrlDecode'
          'Lowercase'
        ]
        matchValue: [
          '<script'
          'javascript:'
          'onerror='
          'union select'
          'union all select'
          '../'
          '..%2f'
        ]
      }
    ]
    action: 'Block'
  }
]

var countryRule = [
  {
    name: 'AllowListedCountries'
    priority: 40
    enabledState: 'Enabled'
    ruleType: 'MatchRule'
    matchConditions: [
      {
        matchVariable: 'RemoteAddr'
        operator: 'GeoMatch'
        negateCondition: true
        matchValue: allowedCountries
      }
    ]
    action: 'Block'
  }
]

resource wafPolicy 'Microsoft.Network/FrontDoorWebApplicationFirewallPolicies@2024-02-01' = {
  // WAF policy names allow letters and numbers only
  name: take('${replace(replace(profileName, '-', ''), '_', '')}waf', 128)
  location: 'global'
  sku: {
    name: 'Standard_AzureFrontDoor'
  }
  properties: {
    policySettings: {
      enabledState: 'Enabled'
      mode: wafMode
      customBlockResponseStatusCode: 403
    }
    customRules: {
      rules: empty(allowedCountries) ? baseRules : concat(baseRules, countryRule)
    }
  }
}

resource securityPolicy 'Microsoft.Cdn/profiles/securityPolicies@2024-02-01' = {
  parent: profile
  name: 'waf'
  properties: {
    parameters: {
      type: 'WebApplicationFirewall'
      wafPolicy: {
        id: wafPolicy.id
      }
      associations: [
        {
          domains: [
            {
              id: endpoint.id
            }
          ]
          patternsToMatch: [
            '/*'
          ]
        }
      ]
    }
  }
}

output endpointHostName string = endpoint.properties.hostName
output wafPolicyName string = wafPolicy.name
