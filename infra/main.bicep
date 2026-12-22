// EDL Feed Console: everything it needs, in one resource group.
//
//   ./deploy.sh            asks for the names and runs every step (see README)
//
//   az deployment group create -g edl-console-rg -f infra/main.bicep \
//     -p authClientId=<app registration client id> allowedSourceCidrs='["198.51.100.0/24"]'
//
// By default the feed storage account, its containers and its network security perimeter are
// expected to exist already. Pass createFeedStorage=true and createPerimeter=true to create
// them here instead (deploy.sh does when you ask it to).
//
// Creates a Function App (Flex Consumption, Python) that serves the console and its API, a
// user-assigned managed identity that is the only thing allowed to write the feeds, a small
// storage account for the Function host, and logging. No keys, secrets or connection strings
// with credentials are created or stored: every connection uses the managed identity.

targetScope = 'resourceGroup'

@description('Region. Defaults to the resource group\'s.')
param location string = resourceGroup().location

@description('Function App name. Also the host name: https://<appName>.azurewebsites.net')
param appName string = 'edl-console'

@description('Client ID of the Entra app registration users sign in through (see README).')
param authClientId string

@description('Storage account that holds the feeds. Existing, unless createFeedStorage is true.')
param feedStorageAccount string = 'edlconsolefeeds'

@description('Container with the feed blobs the firewall reads.')
param feedContainer string = 'ioc'

@description('Private container for the ledger and the audit records.')
param ledgerContainer string = 'edl-ledger'

@description('Create the feed storage account and its two containers instead of expecting them to exist.')
param createFeedStorage bool = false

@description('With createFeedStorage: let the firewall read the feed container without credentials (the perimeter still decides who can reach it).')
param anonymousFeedRead bool = false

param blobTemp string = 'temporary.txt'
param blobPerm string = 'permanent.txt'
param blobIsolationInbound string = 'isolationinbound.txt'
param blobIsolationOutbound string = 'isolationoutbound.txt'
param blobPerimeter string = 'perimeter.txt'
param blobIsolationAppException string = 'appexception.txt'

@description('Source ranges allowed to open the console, e.g. your organization\'s public ranges. Everything else is refused before sign-in.')
param allowedSourceCidrs array

@description('Network security perimeter around the feed storage account. Leave empty to skip the perimeter rule.')
param perimeterName string = 'edl-console-nsp'

@description('Perimeter profile the feed storage account is associated with.')
param perimeterProfile string = 'edl-console-profile'

@description('Create the perimeter and its profile, and put the feed storage account inside it, instead of expecting them to exist.')
param createPerimeter bool = false

@description('With createPerimeter: public address ranges allowed to reach the feed storage account (the firewall that reads the feeds, and anyone who manages the blobs directly).')
param feedReaderCidrs array = []

@description('With createPerimeter: Enforced, or Learning to log what the rules would do without blocking.')
@allowed(['Enforced', 'Learning'])
param perimeterAccessMode string = 'Enforced'

@description('Resource ID of an existing Log Analytics workspace for the app\'s logs. Leave empty to deploy without Application Insights.')
param logWorkspaceId string = ''

var suffix = uniqueString(resourceGroup().id, appName)
var hostStorageName = take('edlconsolefn${suffix}', 24)
var deployContainer = 'deployments'

// Built-in role definitions
var roleBlobDataOwner = 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
var roleBlobDataContributor = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
var roleReader = 'acdd72a7-3385-48ef-bd42-f606fba81ae7'
var roleMetricsPublisher = '3913510d-42f4-4e42-8a64-420c390055eb'

// ---------------------------------------------------------------- identity

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${appName}-ident'
  location: location
}

// ---------------------------------------------------------------- feed storage

// Created here only when asked to; otherwise everything below refers to what already exists.
module feedStorage 'feed-storage.bicep' = if (createFeedStorage || (createPerimeter && !empty(perimeterName))) {
  name: 'edl-feed-storage'
  params: {
    location: location
    feedStorageAccount: feedStorageAccount
    feedContainer: feedContainer
    ledgerContainer: ledgerContainer
    createFeedStorage: createFeedStorage
    anonymousFeedRead: anonymousFeedRead
    createPerimeter: createPerimeter && !empty(perimeterName)
    perimeterName: perimeterName
    perimeterProfile: perimeterProfile
    feedReaderCidrs: feedReaderCidrs
    perimeterAccessMode: perimeterAccessMode
  }
}

resource feedAccount 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: feedStorageAccount
}

resource feedBlobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: feedAccount
  name: 'default'
}

resource feeds 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' existing = {
  parent: feedBlobService
  name: feedContainer
}

resource ledger 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' existing = {
  parent: feedBlobService
  name: ledgerContainer
}

// The identity may write these two containers and nothing else in the account.
resource feedsWrite 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: feeds
  name: guid(feeds.id, identity.id, roleBlobDataContributor)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleBlobDataContributor)
  }
  dependsOn: [
    feedStorage
  ]
}

resource ledgerWrite 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: ledger
  name: guid(ledger.id, identity.id, roleBlobDataContributor)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleBlobDataContributor)
  }
  dependsOn: [
    feedStorage
  ]
}

// The identity may also read the account's settings, which lets it ask Azure whether the
// signed-in user holds the Owner role on the account before a policy change is saved.
// Reader gives no access to the blobs themselves.
resource accountRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: feedAccount
  name: guid(feedAccount.id, identity.id, roleReader)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleReader)
  }
  dependsOn: [
    feedStorage
  ]
}

// The Function App is in the storage account's own region, where storage ignores address
// rules, so the perimeter admits it by identity instead: callers that present a managed
// identity from this subscription. The role assignments above still decide what they may do.
resource perimeter 'Microsoft.Network/networkSecurityPerimeters@2024-07-01' existing = if (!empty(perimeterName)) {
  name: perimeterName
}

resource profile 'Microsoft.Network/networkSecurityPerimeters/profiles@2024-07-01' existing = if (!empty(perimeterName)) {
  parent: perimeter
  name: perimeterProfile
}

resource perimeterRule 'Microsoft.Network/networkSecurityPerimeters/profiles/accessRules@2024-07-01' = if (!empty(perimeterName)) {
  parent: profile
  name: 'AllowEdlConsoleIdentity'
  location: location
  properties: {
    direction: 'Inbound'
    subscriptions: [
      {
        id: subscription().id
      }
    ]
  }
  dependsOn: [
    feedStorage
  ]
}

// ---------------------------------------------------------------- Function host storage

resource hostStorage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: hostStorageName
  location: location
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource hostBlobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: hostStorage
  name: 'default'
}

resource hostDeployments 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: hostBlobService
  name: deployContainer
}

resource hostStorageOwner 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: hostStorage
  name: guid(hostStorage.id, identity.id, roleBlobDataOwner)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleBlobDataOwner)
  }
}

// ---------------------------------------------------------------- logging

// Application Insights needs a Log Analytics workspace; some subscriptions' policy does not allow creating
// one, so an existing workspace is passed in.
var withInsights = !empty(logWorkspaceId)

resource insights 'Microsoft.Insights/components@2020-02-02' = if (withInsights) {
  name: '${appName}-insights'
  location: location
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logWorkspaceId
    DisableLocalAuth: true
  }
}

resource insightsPublisher 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (withInsights) {
  scope: insights
  name: guid(insights.id, identity.id, roleMetricsPublisher)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleMetricsPublisher)
  }
}

// ---------------------------------------------------------------- Function App

resource plan 'Microsoft.Web/serverfarms@2024-04-01' = {
  name: '${appName}-plan'
  location: location
  kind: 'functionapp'
  sku: {
    tier: 'FlexConsumption'
    name: 'FC1'
  }
  properties: {
    reserved: true
  }
}

resource site 'Microsoft.Web/sites@2024-04-01' = {
  name: appName
  location: location
  kind: 'functionapp,linux'
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    functionAppConfig: {
      deployment: {
        storage: {
          type: 'blobContainer'
          value: '${hostStorage.properties.primaryEndpoints.blob}${deployContainer}'
          authentication: {
            type: 'UserAssignedIdentity'
            userAssignedIdentityResourceId: identity.id
          }
        }
      }
      scaleAndConcurrency: {
        maximumInstanceCount: 40
        instanceMemoryMB: 2048
      }
      runtime: {
        name: 'python'
        version: '3.11'
      }
    }
    siteConfig: {
      minTlsVersion: '1.2'
      ftpsState: 'Disabled'
      // Only the allowed source ranges reach the app at all; the same rule guards the deployment endpoint.
      ipSecurityRestrictionsDefaultAction: 'Deny'
      ipSecurityRestrictions: [for (cidr, i) in allowedSourceCidrs: {
        name: 'allow-${i}'
        action: 'Allow'
        priority: 100 + i
        ipAddress: cidr
      }]
      scmIpSecurityRestrictionsUseMain: true
      appSettings: concat(withInsights ? [
        { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: insights!.properties.ConnectionString }
        { name: 'APPLICATIONINSIGHTS_AUTHENTICATION_STRING', value: 'ClientId=${identity.properties.clientId};Authorization=AAD' }
      ] : [], [
        { name: 'AzureWebJobsStorage__accountName', value: hostStorage.name }
        { name: 'AzureWebJobsStorage__credential', value: 'managedidentity' }
        { name: 'AzureWebJobsStorage__clientId', value: identity.properties.clientId }
        { name: 'AzureWebJobsDisableHomepage', value: 'true' }
        // Identity the app's own code uses for the feed storage account.
        { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
        // Lets sign-in prove the app's identity to Entra with the managed identity instead of a client secret.
        { name: 'OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID', value: identity.properties.clientId }
        { name: 'EDL_TENANT_ID', value: tenant().tenantId }
        { name: 'EDL_AUTH_CLIENT_ID', value: authClientId }
        { name: 'EDL_STORAGE_ACCOUNT', value: feedStorageAccount }
        { name: 'EDL_STORAGE_RESOURCE_ID', value: feedAccount.id }
        { name: 'EDL_CONTAINER', value: feedContainer }
        { name: 'EDL_LEDGER_CONTAINER', value: ledgerContainer }
        { name: 'EDL_BLOB_TEMP', value: blobTemp }
        { name: 'EDL_BLOB_PERM', value: blobPerm }
        { name: 'EDL_BLOB_ISOLATION_INBOUND', value: blobIsolationInbound }
        { name: 'EDL_BLOB_ISOLATION_OUTBOUND', value: blobIsolationOutbound }
        { name: 'EDL_BLOB_PERIMETER', value: blobPerimeter }
        { name: 'EDL_BLOB_ISOLATION_APPEXCEPTION', value: blobIsolationAppException }
      ])
    }
  }
  dependsOn: [
    hostDeployments
    hostStorageOwner
  ]
}

// Every request must be signed in through Entra before it reaches the app's code.
resource auth 'Microsoft.Web/sites/config@2024-04-01' = {
  parent: site
  name: 'authsettingsV2'
  properties: {
    platform: {
      enabled: true
    }
    globalValidation: {
      requireAuthentication: true
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureactivedirectory'
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: authClientId
          openIdIssuer: '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
          clientSecretSettingName: 'OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID'
        }
        validation: {
          allowedAudiences: [
            authClientId
            'api://${authClientId}'
          ]
        }
      }
    }
    login: {
      tokenStore: {
        enabled: false
      }
    }
  }
}

output consoleUrl string = 'https://${site.properties.defaultHostName}'
output redirectUri string = 'https://${site.properties.defaultHostName}/.auth/login/aad/callback'
output identityName string = identity.name
output identityClientId string = identity.properties.clientId
output identityPrincipalId string = identity.properties.principalId
output federatedCredentialIssuer string = '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
