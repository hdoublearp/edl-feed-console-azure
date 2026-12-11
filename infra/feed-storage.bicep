// Feed storage and its network security perimeter, for a setup that starts from nothing.
// Deployed by main.bicep when createFeedStorage or createPerimeter is true. A setup that
// already has these leaves both false and main.bicep refers to the existing resources.

param location string
param feedStorageAccount string
param feedContainer string
param ledgerContainer string

@description('Create the storage account and its two containers.')
param createFeedStorage bool

@description('Let the firewall read the feed container without credentials. The ledger container stays private.')
param anonymousFeedRead bool

@description('Create the network security perimeter and put the storage account inside it.')
param createPerimeter bool
param perimeterName string
param perimeterProfile string

@description('Public address ranges allowed to reach the storage account: the firewall that reads the feeds, and anyone who manages the blobs directly.')
param feedReaderCidrs array

@description('Enforced: only the perimeter rules admit traffic. Learning: rules are evaluated and logged, and the storage account\'s own network settings still apply.')
@allowed(['Enforced', 'Learning'])
param perimeterAccessMode string

// ---------------------------------------------------------------- storage

resource account 'Microsoft.Storage/storageAccounts@2023-05-01' = if (createFeedStorage) {
  name: feedStorageAccount
  location: location
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    accessTier: 'Hot'
    allowSharedKeyAccess: false          // no account keys or SAS: Entra identities only
    defaultToOAuthAuthentication: true
    allowBlobPublicAccess: anonymousFeedRead
    allowCrossTenantReplication: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = if (createFeedStorage) {
  parent: account
  name: 'default'
  properties: {
    deleteRetentionPolicy: { enabled: true, days: 7 }           // a deleted feed blob can be restored for a week
    containerDeleteRetentionPolicy: { enabled: true, days: 7 }
  }
}

resource feeds 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = if (createFeedStorage) {
  parent: blobService
  name: feedContainer
  properties: {
    publicAccess: anonymousFeedRead ? 'Blob' : 'None'           // 'Blob': read a blob by URL; listing stays closed
  }
}

resource ledger 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = if (createFeedStorage) {
  parent: blobService
  name: ledgerContainer
  properties: {
    publicAccess: 'None'                                        // names and reasons: never public
  }
}

// ---------------------------------------------------------------- perimeter

resource perimeter 'Microsoft.Network/networkSecurityPerimeters@2024-07-01' = if (createPerimeter) {
  name: perimeterName
  location: location
}

resource profile 'Microsoft.Network/networkSecurityPerimeters/profiles@2024-07-01' = if (createPerimeter) {
  parent: perimeter
  name: perimeterProfile
  location: location
}

resource readers 'Microsoft.Network/networkSecurityPerimeters/profiles/accessRules@2024-07-01' = if (createPerimeter && !empty(feedReaderCidrs)) {
  parent: profile
  name: 'AllowFeedReaders'
  location: location
  properties: {
    direction: 'Inbound'
    addressPrefixes: feedReaderCidrs
  }
}

resource association 'Microsoft.Network/networkSecurityPerimeters/resourceAssociations@2024-07-01' = if (createPerimeter) {
  parent: perimeter
  name: '${feedStorageAccount}-assoc'
  location: location
  properties: {
    privateLinkResource: {
      id: resourceId('Microsoft.Storage/storageAccounts', feedStorageAccount)
    }
    profile: {
      id: profile.id
    }
    accessMode: perimeterAccessMode
  }
  dependsOn: [
    account
    readers
  ]
}
