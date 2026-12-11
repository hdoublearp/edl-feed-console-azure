#!/usr/bin/env bash
# EDL Feed Console (Azure): interactive deployment.
#
#   ./deploy.sh              ask for the names, show the plan, deploy
#   ./deploy.sh --dry-run    ask for the names and print every command without running any
#   ./deploy.sh --yes        do not stop for the final confirmation (answers still come from
#                            the prompts, EDL_* environment variables or .deploy.env)
#
# Creates the resource group and everything in it: the feed storage account with its
# containers and empty feed blobs, the network security perimeter, the Function App with its
# managed identity, and the Entra app registration people sign in through. Then deploys the
# code. Safe to run again: it reuses what exists and asks with your previous answers as
# defaults (kept in .deploy.env, which holds names only, no secrets).
#
# Needs: Azure CLI signed in (az login), zip, and rights to create resources, role
# assignments and an app registration.

set -euo pipefail
cd "$(dirname "$0")"

DRY_RUN=0
ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --yes|-y) ASSUME_YES=1 ;;
    -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

ANSWERS=.deploy.env
# shellcheck disable=SC1090
[ -f "$ANSWERS" ] && . "./$ANSWERS"

bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
die() { printf '\nError: %s\n' "$*" >&2; exit 1; }

# run CMD...: print the command; execute it unless this is a dry run.
run() {
  printf '  $'; printf ' %q' "$@"; printf '\n'
  [ "$DRY_RUN" = 1 ] || "$@"
}

# ask VAR "Question" "default" [validator]: keeps a value already set (environment or .deploy.env) as the default.
ask() {
  local var=$1 question=$2 default=${3-} check=${4-} current answer
  current=${!var-}
  [ -n "$current" ] && default=$current
  while true; do
    if [ -n "$default" ]; then printf '%s [%s]: ' "$question" "$default"; else printf '%s: ' "$question"; fi
    IFS= read -r answer || die "No input. Run this in a terminal, or set $var in the environment."
    answer=${answer:-$default}
    answer=$(printf '%s' "$answer" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    if [ -n "$check" ] && ! "$check" "$answer"; then continue; fi
    printf -v "$var" '%s' "$answer"
    return
  done
}

# ask_yes VAR "Question" default(y|n): stores y or n.
ask_yes() {
  local var=$1 question=$2 default=$3 current answer hint
  current=${!var-}
  [ -n "$current" ] && default=$current
  [ "$default" = y ] && hint='Y/n' || hint='y/N'
  while true; do
    printf '%s [%s]: ' "$question" "$hint"
    IFS= read -r answer || die "No input. Run this in a terminal, or set $var in the environment."
    case "$(printf '%s' "${answer:-$default}" | tr 'A-Z' 'a-z')" in
      y|yes) printf -v "$var" y; return ;;
      n|no) printf -v "$var" n; return ;;
      *) note "Answer y or n." ;;
    esac
  done
}

# ---- validators (print why and return 1 to ask again)
need() { [ -n "$1" ] || { note "A value is required."; return 1; }; }
rg_name() { [[ $1 =~ ^[A-Za-z0-9._()-]{1,90}$ && $1 != *. ]] || { note "1 to 90 letters, digits, dots, dashes, underscores or brackets; not ending in a dot."; return 1; }; }
app_name() { [[ $1 =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,58}[A-Za-z0-9])?$ ]] || { note "2 to 60 letters, digits or dashes; it becomes <name>.azurewebsites.net."; return 1; }; }
storage_name() { [[ $1 =~ ^[a-z0-9]{3,24}$ ]] || { note "3 to 24 lower-case letters and digits, nothing else."; return 1; }; }
container_name() { [[ $1 =~ ^[a-z0-9]([a-z0-9-]{1,61}[a-z0-9])$ && $1 != *--* ]] || { note "3 to 63 lower-case letters, digits or single dashes."; return 1; }; }
nsp_name() { [[ $1 =~ ^[A-Za-z0-9]([A-Za-z0-9_.-]{0,78}[A-Za-z0-9_])?$ ]] || { note "Letters, digits, dots, dashes or underscores, up to 80."; return 1; }; }
cidr_list() {
  local item
  [ -n "$1" ] || { note "At least one range is required."; return 1; }
  for item in ${1//,/ }; do
    [[ $item =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}(/([0-9]|[12][0-9]|3[0-2]))?$ ]] || { note "'$item' is not an IPv4 address or CIDR range such as 198.51.100.0/24."; return 1; }
  done
}
cidr_list_or_empty() { [ -z "$1" ] || cidr_list "$1"; }
workspace_id() { [ -z "$1" ] || [[ $1 == /subscriptions/*/providers/Microsoft.OperationalInsights/workspaces/* ]] || { note "Paste the workspace's full resource ID, or leave empty."; return 1; }; }

# "a, b c" -> ["a","b"] ; bare addresses become /32
json_list() {
  local out="" item
  for item in ${1//,/ }; do
    [[ $item == */* ]] || item="$item/32"
    out="$out${out:+,}\"$item\""
  done
  printf '[%s]' "$out"
}

command -v az >/dev/null || die "The Azure CLI (az) is not installed. See https://learn.microsoft.com/cli/azure/install-azure-cli"
command -v zip >/dev/null || die "zip is not installed."
[ -f infra/main.bicep ] && [ -d app ] || die "Run this from the repository (infra/main.bicep and app/ are expected next to it)."

# ------------------------------------------------------------------ questions

bold "EDL Feed Console: Azure deployment"
[ "$DRY_RUN" = 1 ] && note "Dry run: commands are printed, nothing is created."
note "Press Enter to accept the value in [brackets]."

if [ "$DRY_RUN" = 1 ]; then
  CURRENT_SUB=${EDL_SUBSCRIPTION:-00000000-0000-0000-0000-000000000000}
else
  CURRENT_SUB=$(az account show --query id -o tsv 2>/dev/null) || die "Not signed in. Run: az login"
  note "Signed in to: $(az account show --query '[name, user.name]' -o tsv | paste -sd' ' - | sed 's/ / as /')"
fi

bold "Where"
ask EDL_SUBSCRIPTION "Subscription ID" "$CURRENT_SUB" need
ask EDL_LOCATION "Azure region" "eastus" need
ask EDL_RESOURCE_GROUP "Resource group name (created if missing)" "edl-console-rg" rg_name

bold "Console"
ask EDL_APP_NAME "Function App name (becomes https://<name>.azurewebsites.net, must be unique in Azure)" "edl-console" app_name
ask EDL_AUTH_APP_NAME "Display name of the sign-in app registration" "EDL Feed Console" need
note "Who may open the console: public address ranges, separated by commas. Everything else is"
note "refused before sign-in. Include the network you are on now, or the code cannot be deployed."
ask EDL_CONSOLE_CIDRS "Console source ranges" "" cidr_list

bold "Feed storage"
ask_yes EDL_CREATE_STORAGE "Create the feed storage account (n = use one that already exists in this resource group)" y
if [ "$EDL_CREATE_STORAGE" = y ]; then
  ask EDL_STORAGE_ACCOUNT "Storage account name (must be unique in Azure)" "edlfeeds$(printf '%05d' $((RANDOM % 100000)))" storage_name
else
  ask EDL_STORAGE_ACCOUNT "Existing storage account name" "" storage_name
fi
ask EDL_FEED_CONTAINER "Container for the feeds the firewall reads" "ioc" container_name
ask EDL_LEDGER_CONTAINER "Private container for the ledger and audit records" "edl-ledger" container_name
if [ "$EDL_CREATE_STORAGE" = y ]; then
  note "A firewall cannot sign in to Azure, so it reads the feed blobs by URL without credentials."
  note "With a perimeter (next question) only the ranges you list can reach them."
  ask_yes EDL_ANONYMOUS_READ "Allow reading the feed container without credentials" y
else
  EDL_ANONYMOUS_READ=n
fi

bold "Network security perimeter"
note "A perimeter limits who can reach the storage account at all: the ranges you list, and the console."
if [ "$EDL_CREATE_STORAGE" = y ]; then
  ask_yes EDL_CREATE_PERIMETER "Create a network security perimeter around the storage account" y
  EDL_USE_PERIMETER=$EDL_CREATE_PERIMETER
else
  EDL_CREATE_PERIMETER=n
  ask_yes EDL_USE_PERIMETER "Is the existing storage account inside a network security perimeter" y
fi
if [ "$EDL_USE_PERIMETER" = y ]; then
  ask EDL_PERIMETER_NAME "Perimeter name" "edl-console-nsp" nsp_name
  ask EDL_PERIMETER_PROFILE "Perimeter profile name" "edl-console-profile" nsp_name
else
  EDL_PERIMETER_NAME=""
  EDL_PERIMETER_PROFILE="edl-console-profile"
fi
if [ "$EDL_CREATE_PERIMETER" = y ]; then
  note "Who may reach the storage account: the firewall that fetches the feeds, and the network"
  note "you are on now (this script uploads the two empty feed blobs from here)."
  ask EDL_FEED_READER_CIDRS "Storage source ranges" "$EDL_CONSOLE_CIDRS" cidr_list
else
  EDL_FEED_READER_CIDRS=${EDL_FEED_READER_CIDRS-}
fi
if [ "$EDL_ANONYMOUS_READ" = y ] && [ "$EDL_USE_PERIMETER" != y ]; then
  note "WARNING: without a perimeter, anyone on the internet who knows the URL can read the feeds,"
  note "including the Isolation lists, which name your own hosts."
  ask_yes EDL_ACCEPT_PUBLIC_FEEDS "Continue with publicly readable feeds" n
  [ "$EDL_ACCEPT_PUBLIC_FEEDS" = y ] || die "Stopped. Run again and choose a perimeter, or answer n to reading without credentials."
fi

bold "Optional"
ask EDL_LOG_WORKSPACE_ID "Log Analytics workspace resource ID for application logs (empty = none)" "" workspace_id
ask_yes EDL_DEPLOY_CODE "Deploy the console code after the resources" y
ask_yes EDL_GRANT_SELF "Give yourself the EDL.Admin role so you can sign in straight away" y

# Remember the answers for the next run. Names and choices only; nothing secret.
if [ "$DRY_RUN" != 1 ]; then
  {
    echo "# Answers from the last ./deploy.sh run. Names and choices only; safe to delete."
    for v in EDL_SUBSCRIPTION EDL_LOCATION EDL_RESOURCE_GROUP EDL_APP_NAME EDL_AUTH_APP_NAME EDL_CONSOLE_CIDRS \
             EDL_CREATE_STORAGE EDL_STORAGE_ACCOUNT EDL_FEED_CONTAINER EDL_LEDGER_CONTAINER EDL_ANONYMOUS_READ \
             EDL_CREATE_PERIMETER EDL_USE_PERIMETER EDL_PERIMETER_NAME EDL_PERIMETER_PROFILE EDL_FEED_READER_CIDRS \
             EDL_LOG_WORKSPACE_ID EDL_DEPLOY_CODE EDL_GRANT_SELF; do
      printf '%s=%q\n' "$v" "${!v-}"
    done
  } > "$ANSWERS"
fi

SUB=$EDL_SUBSCRIPTION
RG=$EDL_RESOURCE_GROUP
APP=$EDL_APP_NAME
STORAGE=$EDL_STORAGE_ACCOUNT
HOST="$APP.azurewebsites.net"
[ "$EDL_CREATE_STORAGE" = y ] && CREATE_STORAGE=true || CREATE_STORAGE=false
[ "$EDL_CREATE_PERIMETER" = y ] && CREATE_PERIMETER=true || CREATE_PERIMETER=false
[ "$EDL_ANONYMOUS_READ" = y ] && ANONYMOUS=true || ANONYMOUS=false

bold "Plan"
note "Subscription        $SUB"
note "Resource group      $RG ($EDL_LOCATION)"
note "Console             https://$HOST  (Function App $APP, identity $APP-ident)"
note "Sign-in app         $EDL_AUTH_APP_NAME"
note "Console open to     $EDL_CONSOLE_CIDRS"
note "Feed storage        $STORAGE ($([ $CREATE_STORAGE = true ] && echo create || echo existing)), containers $EDL_FEED_CONTAINER and $EDL_LEDGER_CONTAINER"
note "Feeds readable      $([ $ANONYMOUS = true ] && echo 'by URL, without credentials' || echo 'as the storage account is already set up')"
if [ "$EDL_USE_PERIMETER" = y ]; then
  note "Perimeter           $EDL_PERIMETER_NAME / $EDL_PERIMETER_PROFILE ($([ $CREATE_PERIMETER = true ] && echo "create; storage open to $EDL_FEED_READER_CIDRS" || echo existing))"
else
  note "Perimeter           none"
fi
note "Application logs    ${EDL_LOG_WORKSPACE_ID:-none}"
note "Deploy code         $EDL_DEPLOY_CODE      Give yourself EDL.Admin   $EDL_GRANT_SELF"

if [ "$ASSUME_YES" != 1 ] && [ "$DRY_RUN" != 1 ]; then
  GO=""
  ask_yes GO "Create these resources now" n
  [ "$GO" = y ] || { note "Nothing was created. Your answers are saved in $ANSWERS."; exit 0; }
fi

# ------------------------------------------------------------------ deployment

bold "1/7 Subscription and resource group"
run az account set --subscription "$SUB"
run az group create --name "$RG" --location "$EDL_LOCATION" --output none

if [ "$CREATE_STORAGE" = true ] && [ "$DRY_RUN" != 1 ]; then
  if ! az storage account show -g "$RG" -n "$STORAGE" --output none 2>/dev/null; then
    [ "$(az storage account check-name --name "$STORAGE" --query nameAvailable -o tsv)" = true ] \
      || die "The storage account name $STORAGE is taken. Run again and choose another."
  fi
fi

bold "2/7 Sign-in app registration"
if [ "$DRY_RUN" = 1 ]; then
  AUTH_CLIENT_ID="<client id>"
  run az ad app create --display-name "$EDL_AUTH_APP_NAME" --sign-in-audience AzureADMyOrg \
    --web-redirect-uris "https://$HOST/.auth/login/aad/callback" --app-roles @infra/app-roles.json
else
  AUTH_CLIENT_ID=$(az ad app list --display-name "$EDL_AUTH_APP_NAME" --query "[?displayName=='$EDL_AUTH_APP_NAME'].appId | [0]" -o tsv)
  if [ -n "$AUTH_CLIENT_ID" ]; then
    note "Using the existing app registration $AUTH_CLIENT_ID."
    run az ad app update --id "$AUTH_CLIENT_ID" --web-redirect-uris "https://$HOST/.auth/login/aad/callback" --app-roles @infra/app-roles.json
  else
    AUTH_CLIENT_ID=$(az ad app create --display-name "$EDL_AUTH_APP_NAME" --sign-in-audience AzureADMyOrg \
      --web-redirect-uris "https://$HOST/.auth/login/aad/callback" --app-roles @infra/app-roles.json --query appId -o tsv)
    note "Created app registration $AUTH_CLIENT_ID."
  fi
  az ad sp show --id "$AUTH_CLIENT_ID" --output none 2>/dev/null || run az ad sp create --id "$AUTH_CLIENT_ID" --output none
fi
# Only people given a role can sign in at all.
run az ad sp update --id "$AUTH_CLIENT_ID" --set appRoleAssignmentRequired=true

bold "3/7 Azure resources"
# Written to a parameters file so lists and empty values reach the template exactly as given.
PARAMS_FILE=.deploy.parameters.json
cat > "$PARAMS_FILE" <<EOF
{
  "\$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
  "contentVersion": "1.0.0.0",
  "parameters": {
    "appName": { "value": "$APP" },
    "authClientId": { "value": "$AUTH_CLIENT_ID" },
    "allowedSourceCidrs": { "value": $(json_list "$EDL_CONSOLE_CIDRS") },
    "feedStorageAccount": { "value": "$STORAGE" },
    "feedContainer": { "value": "$EDL_FEED_CONTAINER" },
    "ledgerContainer": { "value": "$EDL_LEDGER_CONTAINER" },
    "createFeedStorage": { "value": $CREATE_STORAGE },
    "anonymousFeedRead": { "value": $ANONYMOUS },
    "perimeterName": { "value": "$EDL_PERIMETER_NAME" },
    "perimeterProfile": { "value": "$EDL_PERIMETER_PROFILE" },
    "createPerimeter": { "value": $CREATE_PERIMETER },
    "feedReaderCidrs": { "value": $(json_list "$EDL_FEED_READER_CIDRS") },
    "logWorkspaceId": { "value": "$EDL_LOG_WORKSPACE_ID" }
  }
}
EOF
note "Parameters written to $PARAMS_FILE."
run az deployment group create --resource-group "$RG" --name edl-console --template-file infra/main.bicep \
  --parameters "@$PARAMS_FILE" --output none

bold "4/7 Let sign-in use the managed identity"
if [ "$DRY_RUN" = 1 ]; then
  PRINCIPAL="<identity principal id>"; ISSUER="<issuer>"
else
  PRINCIPAL=$(az deployment group show -g "$RG" -n edl-console --query properties.outputs.identityPrincipalId.value -o tsv)
  ISSUER=$(az deployment group show -g "$RG" -n edl-console --query properties.outputs.federatedCredentialIssuer.value -o tsv)
fi
if [ "$DRY_RUN" != 1 ] && [ -n "$(az ad app federated-credential list --id "$AUTH_CLIENT_ID" --query "[?subject=='$PRINCIPAL'].name | [0]" -o tsv)" ]; then
  note "The federated credential is already there."
else
  run az ad app federated-credential create --id "$AUTH_CLIENT_ID" --parameters \
    "{\"name\":\"$APP-function-app\",\"issuer\":\"$ISSUER\",\"subject\":\"$PRINCIPAL\",\"audiences\":[\"api://AzureADTokenExchange\"]}" --output none
fi

bold "5/7 Empty feed blobs"
# The console refuses to create the Temporary and Permanent feeds, so they are created here.
# Shared keys are off, so this signs in as you: you get write access to the feed container
# for as long as it takes and lose it again afterwards.
seed_blobs() {
  local me scope blob tries ok had
  me=$(az ad signed-in-user show --query id -o tsv)
  scope="/subscriptions/$SUB/resourceGroups/$RG/providers/Microsoft.Storage/storageAccounts/$STORAGE/blobServices/default/containers/$EDL_FEED_CONTAINER"
  # If you already hold the role at this scope it is left alone afterwards.
  had=$(az role assignment list --assignee "$me" --role "Storage Blob Data Contributor" --scope "$scope" --query "[?scope=='$scope'] | length(@)" -o tsv 2>/dev/null || echo 0)
  [ "$had" != 0 ] || az role assignment create --assignee-object-id "$me" --assignee-principal-type User \
    --role "Storage Blob Data Contributor" --scope "$scope" --output none
  : > .empty-feed.txt
  ok=1
  for blob in temporary.txt permanent.txt; do
    tries=0
    until [ "$(az storage blob exists --account-name "$STORAGE" -c "$EDL_FEED_CONTAINER" -n "$blob" --auth-mode login --query exists -o tsv 2>/dev/null)" = true ] \
       || az storage blob upload --account-name "$STORAGE" -c "$EDL_FEED_CONTAINER" -n "$blob" -f .empty-feed.txt \
            --content-type "text/plain; charset=utf-8" --auth-mode login --overwrite false --output none 2>/dev/null; do
      tries=$((tries + 1))
      if [ "$tries" -ge 20 ]; then ok=0; break; fi
      note "Waiting for storage to accept the upload of $blob ($tries/20)..."
      sleep 15
    done
    [ "$ok" = 1 ] && note "$blob is in place."
  done
  rm -f .empty-feed.txt
  [ "$had" != 0 ] || az role assignment delete --assignee "$me" --role "Storage Blob Data Contributor" --scope "$scope" --output none 2>/dev/null || true
  [ "$ok" = 1 ]
}
if [ "$DRY_RUN" = 1 ]; then
  note "(would create empty temporary.txt and permanent.txt in $STORAGE/$EDL_FEED_CONTAINER if they are missing)"
elif ! seed_blobs; then
  note "Could not create the empty feed blobs from here. Most likely this machine's address is not in"
  note "the storage source ranges, or the role assignment has not taken effect yet. Run ./deploy.sh"
  note "again from an allowed network, or upload two empty files named temporary.txt and"
  note "permanent.txt to the $EDL_FEED_CONTAINER container. The console cannot add to a feed until they exist."
fi

bold "6/7 Console code"
if [ "$EDL_DEPLOY_CODE" = y ]; then
  run rm -f app.zip
  if [ "$DRY_RUN" = 1 ]; then
    note "\$ (cd app && zip -qr ../app.zip . -x '*__pycache__*' -x '.venv/*')"
  else
    (cd app && zip -qr ../app.zip . -x '*__pycache__*' -x '.venv/*')
  fi
  run az functionapp deployment source config-zip --resource-group "$RG" --name "$APP" --src app.zip --build-remote true --output none
else
  note "Skipped. Deploy it later with the two commands in the README (manual step 5, Deploy the code)."
fi

bold "7/7 Access"
if [ "$EDL_GRANT_SELF" = y ]; then
  if [ "$DRY_RUN" = 1 ]; then
    note "(would assign the EDL.Admin app role to the signed-in user)"
  else
    SP_ID=$(az ad sp show --id "$AUTH_CLIENT_ID" --query id -o tsv)
    ROLE_ID=$(az ad sp show --id "$AUTH_CLIENT_ID" --query "appRoles[?value=='EDL.Admin'].id | [0]" -o tsv)
    ME=$(az ad signed-in-user show --query id -o tsv)
    if [ -n "$(az rest --method GET --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$SP_ID/appRoleAssignedTo" \
               --query "value[?principalId=='$ME' && appRoleId=='$ROLE_ID'].id | [0]" -o tsv)" ]; then
      note "You already have EDL.Admin."
    else
      az rest --method POST --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$SP_ID/appRoleAssignedTo" \
        --body "{\"principalId\":\"$ME\",\"resourceId\":\"$SP_ID\",\"appRoleId\":\"$ROLE_ID\"}" --output none
      note "You now have EDL.Admin."
    fi
  fi
else
  note "Skipped. Assign EDL.Operator or EDL.Admin to people under Enterprise applications (README, manual step 6)."
fi

bold "Done"
note "Console:      https://$HOST   (from one of: $EDL_CONSOLE_CIDRS)"
note "Health check: https://$HOST/api/health"
note "Feed URLs for the firewall's External Dynamic Lists (type IP List):"
for blob in temporary.txt permanent.txt isolationinbound.txt isolationoutbound.txt; do
  note "  https://$STORAGE.blob.core.windows.net/$EDL_FEED_CONTAINER/$blob"
done
note "The two Isolation blobs appear with the first request that uses them."
note "Feeds imported with Feed aggregator, and ASN feeds (as<number>.txt), appear in the same container."
note "Start on the Overview page. With EDL.Admin, point at 'Policy v1 active' in the header to edit the policy."
note "Imported and ASN feeds are refreshed by a timer every 5 minutes; the app needs outbound internet access for that."
note "To remove everything: az group delete --name $RG   and   az ad app delete --id $AUTH_CLIENT_ID"
