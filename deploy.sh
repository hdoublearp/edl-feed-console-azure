#!/usr/bin/env bash
# EDL Feed Console (Azure): deployment, first time or on top of an existing one.
#
#   ./deploy.sh              ask for the names, show the plan, deploy
#   ./deploy.sh --update     update an existing deployment without asking anything: the names
#                            come from .deploy.env, or from the last deployment in the resource
#                            group when that file is not there
#   ./deploy.sh --update --resource-group NAME
#                            the same, from a machine that has no .deploy.env
#   ./deploy.sh --dry-run    print every command without running any (nothing is read from
#                            Azure either)
#   ./deploy.sh --yes        do not stop for the final confirmation
#
# The first run creates the resource group and everything in it: the feed storage account
# with its containers, the network security perimeter, the Function App with its managed
# identity, and the Entra app registration people sign in through. Then it deploys the code.
#
# Every later run updates what is there. Nothing is created twice: the resource group, the
# app registration, its federated credential, role assignments and feed blobs are looked up
# first, and a storage account or perimeter this script did not create is used as it is,
# never reconfigured. Answers are kept in .deploy.env (names only, no secrets).
#
# Needs: Azure CLI signed in (az login), zip, and rights to create resources, role
# assignments and an app registration.

set -euo pipefail
cd "$(dirname "$0")"

DRY_RUN=0
ASSUME_YES=0
UPDATE=0
RG_ARG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --yes|-y) ASSUME_YES=1 ;;
    --update) UPDATE=1; ASSUME_YES=1 ;;
    --resource-group|-g) [ $# -ge 2 ] || { echo "$1 needs a name" >&2; exit 2; }; RG_ARG=$2; shift ;;
    --resource-group=*) RG_ARG=${1#*=} ;;
    -h|--help) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done

ANSWERS=.deploy.env
# shellcheck disable=SC1090
HAVE_ANSWERS=0
if [ -f "$ANSWERS" ]; then . "./$ANSWERS"; HAVE_ANSWERS=1; fi
[ -z "$RG_ARG" ] || EDL_RESOURCE_GROUP=$RG_ARG

bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
section() { [ "$UPDATE" = 1 ] || bold "$*"; }
hint() { [ "$UPDATE" = 1 ] || note "$*"; }      # explains a question; not shown when nothing is asked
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
  if [ "$UPDATE" = 1 ]; then      # no questions: the saved or looked-up value, or the default
    if [ -n "$check" ] && ! "$check" "$default" >/dev/null; then
      die "$var is not known ('$default'). Set it in the environment, or run ./deploy.sh without --update."
    fi
    printf -v "$var" '%s' "$default"
    return
  fi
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
  if [ "$UPDATE" = 1 ]; then printf -v "$var" '%s' "$default"; return; fi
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

# set_if_unset VAR VALUE: environment and .deploy.env win over what Azure reports.
set_if_unset() { [ -n "${!1-}" ] || [ -z "$2" ] || [ "$2" = None ] || printf -v "$1" '%s' "$2"; }
yn() { [ "$1" = true ] && echo y || echo n; }

# What the last run of this script (or of the template by hand) deployed to the resource
# group. Fills in every answer that is not already set, so an update needs no .deploy.env.
PREV_FOUND=0 PREV_AUTH_CLIENT_ID="" PREV_STORAGE="" PREV_CREATED_STORAGE=false PREV_PERIMETER="" PREV_CREATED_PERIMETER=false
load_from_deployment() {
  local out line i=0 f
  out=$(az deployment group show --subscription "$EDL_SUBSCRIPTION" -g "$EDL_RESOURCE_GROUP" -n edl-console -o tsv --query "[
      properties.parameters.appName.value, properties.parameters.authClientId.value,
      join(', ', properties.parameters.allowedSourceCidrs.value || \`[]\`),
      properties.parameters.feedStorageAccount.value, properties.parameters.feedContainer.value,
      properties.parameters.ledgerContainer.value, to_string(properties.parameters.createFeedStorage.value),
      to_string(properties.parameters.anonymousFeedRead.value), properties.parameters.perimeterName.value,
      properties.parameters.perimeterProfile.value, to_string(properties.parameters.createPerimeter.value),
      join(', ', properties.parameters.feedReaderCidrs.value || \`[]\`), properties.parameters.logWorkspaceId.value, 'end']" 2>/dev/null) || return 1
  f=()
  while IFS= read -r line; do f[$i]=$line; i=$((i + 1)); done <<EOF
$out
EOF
  [ "$i" -ge 14 ] && [ "${f[13]}" = end ] || return 1
  PREV_FOUND=1
  PREV_AUTH_CLIENT_ID=${f[1]}; [ "$PREV_AUTH_CLIENT_ID" != None ] || PREV_AUTH_CLIENT_ID=""
  PREV_STORAGE=${f[3]}; PREV_CREATED_STORAGE=${f[6]}
  PREV_PERIMETER=${f[8]}; [ "$PREV_PERIMETER" != None ] || PREV_PERIMETER=""
  PREV_CREATED_PERIMETER=${f[10]}
  set_if_unset EDL_APP_NAME "${f[0]}"
  set_if_unset EDL_CONSOLE_CIDRS "${f[2]}"
  set_if_unset EDL_STORAGE_ACCOUNT "${f[3]}"
  set_if_unset EDL_FEED_CONTAINER "${f[4]}"
  set_if_unset EDL_LEDGER_CONTAINER "${f[5]}"
  set_if_unset EDL_CREATE_STORAGE "$(yn "${f[6]}")"
  set_if_unset EDL_ANONYMOUS_READ "$(yn "${f[7]}")"
  set_if_unset EDL_CREATE_PERIMETER "$(yn "${f[10]}")"
  if [ -n "$PREV_PERIMETER" ]; then
    set_if_unset EDL_USE_PERIMETER y
    set_if_unset EDL_PERIMETER_NAME "$PREV_PERIMETER"
    set_if_unset EDL_PERIMETER_PROFILE "${f[9]}"
  else
    set_if_unset EDL_USE_PERIMETER n
  fi
  set_if_unset EDL_FEED_READER_CIDRS "${f[11]}"
  set_if_unset EDL_LOG_WORKSPACE_ID "${f[12]}"
  if [ -n "$PREV_AUTH_CLIENT_ID" ]; then
    set_if_unset EDL_AUTH_APP_NAME "$(az ad app show --id "$PREV_AUTH_CLIENT_ID" --query displayName -o tsv 2>/dev/null || true)"
  fi
  set_if_unset EDL_LOCATION "$(az group show --subscription "$EDL_SUBSCRIPTION" -n "$EDL_RESOURCE_GROUP" --query location -o tsv 2>/dev/null || true)"
}

command -v az >/dev/null || die "The Azure CLI (az) is not installed. See https://learn.microsoft.com/cli/azure/install-azure-cli"
command -v zip >/dev/null || die "zip is not installed."
[ -f infra/main.bicep ] && [ -d app ] || die "Run this from the repository (infra/main.bicep and app/ are expected next to it)."

# ------------------------------------------------------------------ questions

bold "EDL Feed Console: Azure deployment"
[ "$DRY_RUN" = 1 ] && note "Dry run: commands are printed, nothing is created and nothing is read from Azure."
if [ "$UPDATE" = 1 ]; then
  note "Update: nothing is asked. The names come from $([ "$HAVE_ANSWERS" = 1 ] && echo "$ANSWERS" || echo 'the last deployment in the resource group')."
  [ "$HAVE_ANSWERS" = 1 ] || [ -n "${EDL_RESOURCE_GROUP-}" ] \
    || die "There is no $ANSWERS here. Name the deployment to update: ./deploy.sh --update --resource-group NAME"
else
  note "Press Enter to accept the value in [brackets]."
fi

if [ "$DRY_RUN" = 1 ]; then
  CURRENT_SUB=${EDL_SUBSCRIPTION:-00000000-0000-0000-0000-000000000000}
else
  CURRENT_SUB=$(az account show --query id -o tsv 2>/dev/null) || die "Not signed in. Run: az login"
  note "Signed in to: $(az account show --query '[name, user.name]' -o tsv | paste -sd' ' - | sed 's/ / as /')"
fi

section "Where"
ask EDL_SUBSCRIPTION "Subscription ID" "$CURRENT_SUB" need
ask EDL_RESOURCE_GROUP "Resource group name (created if missing)" "edl-console-rg" rg_name
if [ "$DRY_RUN" != 1 ]; then
  if load_from_deployment; then
    note "Found an earlier deployment in $EDL_RESOURCE_GROUP. Its values are used for anything not already answered."
  elif [ "$UPDATE" = 1 ] && [ "$HAVE_ANSWERS" != 1 ]; then
    die "No deployment named edl-console was found in resource group $EDL_RESOURCE_GROUP, so there is nothing to update. Run ./deploy.sh without --update."
  fi
fi
ask EDL_LOCATION "Azure region" "eastus" need

section "Console"
ask EDL_APP_NAME "Function App name (becomes https://<name>.azurewebsites.net, must be unique in Azure)" "edl-console" app_name
ask EDL_AUTH_APP_NAME "Display name of the sign-in app registration" "EDL Feed Console" need
hint "Who may open the console: public address ranges, separated by commas. Everything else is"
hint "refused before sign-in. Include the network you are on now, or the code cannot be deployed."
ask EDL_CONSOLE_CIDRS "Console source ranges" "" cidr_list

section "Feed storage"
ask_yes EDL_CREATE_STORAGE "Create the feed storage account (n = use one that already exists in this resource group)" y
if [ "$EDL_CREATE_STORAGE" = y ]; then
  ask EDL_STORAGE_ACCOUNT "Storage account name (must be unique in Azure; one this script made earlier is updated)" "edlfeeds$(printf '%05d' $((RANDOM % 100000)))" storage_name
else
  ask EDL_STORAGE_ACCOUNT "Existing storage account name" "" storage_name
fi
ask EDL_FEED_CONTAINER "Container for the feeds the firewall reads" "ioc" container_name
ask EDL_LEDGER_CONTAINER "Private container for the ledger and audit records" "edl-ledger" container_name
if [ "$EDL_CREATE_STORAGE" = y ]; then
  hint "A firewall cannot sign in to Azure, so it reads the feed blobs by URL without credentials."
  hint "With a perimeter (next question) only the ranges you list can reach them."
  ask_yes EDL_ANONYMOUS_READ "Allow reading the feed container without credentials" y
else
  EDL_ANONYMOUS_READ=n
fi

section "Network security perimeter"
hint "A perimeter limits who can reach the storage account at all: the ranges you list, and the console."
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
  hint "Who may reach the storage account: the firewall that fetches the feeds, and the network"
  hint "you are on now if you want this script to put the empty feed blobs in place itself."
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

section "Optional"
ask EDL_LOG_WORKSPACE_ID "Log Analytics workspace resource ID for application logs (empty = none)" "" workspace_id
ask_yes EDL_DEPLOY_CODE "Deploy the console code after the resources" y
ask_yes EDL_GRANT_SELF "Give yourself the EDL.Admin role so you can sign in straight away" "$([ "$UPDATE" = 1 ] && echo n || echo y)"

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
STORAGE_ID="/subscriptions/$SUB/resourceGroups/$RG/providers/Microsoft.Storage/storageAccounts/$STORAGE"

# A storage account or perimeter that is already there is only managed by this script if an
# earlier run of it created that same one. Anything else is used as it is: its network
# rules, access settings and perimeter rules are not touched.
STORAGE_EXISTS=0 PERIMETER_EXISTS=0 RG_EXISTS=0
if [ "$DRY_RUN" != 1 ]; then
  [ "$(az group exists --subscription "$SUB" -n "$RG" 2>/dev/null)" = true ] && RG_EXISTS=1
  if [ "$RG_EXISTS" = 1 ]; then
    az storage account show --subscription "$SUB" -g "$RG" -n "$STORAGE" --output none 2>/dev/null && STORAGE_EXISTS=1
    if [ "$EDL_USE_PERIMETER" = y ]; then
      az resource show --subscription "$SUB" -g "$RG" -n "$EDL_PERIMETER_NAME" \
        --resource-type Microsoft.Network/networkSecurityPerimeters --output none 2>/dev/null && PERIMETER_EXISTS=1
    fi
  fi
  if [ "$EDL_CREATE_STORAGE" = y ] && [ "$STORAGE_EXISTS" = 1 ] && ! { [ "$PREV_CREATED_STORAGE" = true ] && [ "$PREV_STORAGE" = "$STORAGE" ]; }; then
    note "The storage account $STORAGE already exists and was not created by this script: it is used as it is."
    EDL_CREATE_STORAGE=n
    EDL_ANONYMOUS_READ=n
    if [ "$EDL_CREATE_PERIMETER" = y ] && [ "$PERIMETER_EXISTS" != 1 ]; then
      note "No perimeter is put around it either."
      EDL_CREATE_PERIMETER=n EDL_USE_PERIMETER=n EDL_PERIMETER_NAME=""
    fi
  fi
  if [ "$EDL_CREATE_PERIMETER" = y ] && [ "$PERIMETER_EXISTS" = 1 ] && ! { [ "$PREV_CREATED_PERIMETER" = true ] && [ "$PREV_PERIMETER" = "$EDL_PERIMETER_NAME" ]; }; then
    note "The perimeter $EDL_PERIMETER_NAME already exists and was not created by this script: it is used as it is."
    EDL_CREATE_PERIMETER=n
  fi
  if [ "$EDL_CREATE_STORAGE" != y ] && [ "$STORAGE_EXISTS" != 1 ]; then
    die "The storage account $STORAGE was not found in resource group $RG. Run again and choose to create it, or give the name of one that is there."
  fi
  if [ "$EDL_CREATE_PERIMETER" != y ] && [ "$EDL_USE_PERIMETER" = y ] && [ "$PERIMETER_EXISTS" != 1 ]; then
    die "The perimeter $EDL_PERIMETER_NAME was not found in resource group $RG."
  fi
fi
[ "$EDL_CREATE_STORAGE" = y ] && CREATE_STORAGE=true || CREATE_STORAGE=false
[ "$EDL_CREATE_PERIMETER" = y ] && CREATE_PERIMETER=true || CREATE_PERIMETER=false
[ "$EDL_ANONYMOUS_READ" = y ] && ANONYMOUS=true || ANONYMOUS=false

bold "Plan"
note "Subscription        $SUB"
note "Resource group      $RG ($EDL_LOCATION$([ "$RG_EXISTS" = 1 ] && echo ', exists'))"
note "Console             https://$HOST  (Function App $APP, identity $APP-ident)"
note "Sign-in app         $EDL_AUTH_APP_NAME"
note "Console open to     $EDL_CONSOLE_CIDRS"
note "Feed storage        $STORAGE ($([ $CREATE_STORAGE != true ] && echo 'existing, used as it is' || { [ "$STORAGE_EXISTS" = 1 ] && echo 'made by this script, updated' || echo create; })), containers $EDL_FEED_CONTAINER and $EDL_LEDGER_CONTAINER"
note "Feeds readable      $([ $ANONYMOUS = true ] && echo 'by URL, without credentials' || echo 'as the storage account is already set up')"
if [ "$EDL_USE_PERIMETER" = y ]; then
  note "Perimeter           $EDL_PERIMETER_NAME / $EDL_PERIMETER_PROFILE ($([ $CREATE_PERIMETER = true ] && echo "$([ "$PERIMETER_EXISTS" = 1 ] && echo update || echo create); storage open to $EDL_FEED_READER_CIDRS" || echo 'existing, used as it is'))"
else
  note "Perimeter           none"
fi
note "Application logs    ${EDL_LOG_WORKSPACE_ID:-none}"
note "Deploy code         $EDL_DEPLOY_CODE      Give yourself EDL.Admin   $EDL_GRANT_SELF"
note "Policy editing      only for people with the Azure role Owner on $STORAGE (not granted by this script)"

if [ "$ASSUME_YES" != 1 ] && [ "$DRY_RUN" != 1 ]; then
  GO=""
  ask_yes GO "$([ "$PREV_FOUND" = 1 ] && echo 'Update this deployment now' || echo 'Create these resources now')" n
  [ "$GO" = y ] || { note "Nothing was changed. Your answers are saved in $ANSWERS."; exit 0; }
fi

# ------------------------------------------------------------------ deployment

bold "1/7 Subscription and resource group"
run az account set --subscription "$SUB"
if [ "$RG_EXISTS" = 1 ]; then
  note "The resource group $RG is already there."
else
  run az group create --name "$RG" --location "$EDL_LOCATION" --output none
fi

if [ "$CREATE_STORAGE" = true ] && [ "$DRY_RUN" != 1 ] && [ "$STORAGE_EXISTS" != 1 ]; then
  [ "$(az storage account check-name --name "$STORAGE" --query nameAvailable -o tsv)" = true ] \
    || die "The storage account name $STORAGE is taken by someone else. Run again and choose another."
fi

# In a storage account that is used as it is, only a missing container is added (private).
if [ "$CREATE_STORAGE" != true ]; then
  for container in "$EDL_FEED_CONTAINER" "$EDL_LEDGER_CONTAINER"; do
    if [ "$DRY_RUN" = 1 ]; then
      note "(would create the container $container in $STORAGE if it is missing)"
    elif [ "$(az storage container-rm exists --storage-account "$STORAGE" -g "$RG" -n "$container" --query exists -o tsv)" = true ]; then
      note "The container $container is already there."
    else
      run az storage container-rm create --storage-account "$STORAGE" -g "$RG" -n "$container" --public-access off --output none
      [ "$container" != "$EDL_FEED_CONTAINER" ] || note "It is private. The firewall needs its own way to read it: see Security notes, Feed container, in the README."
    fi
  done
fi

bold "2/7 Sign-in app registration"
if [ "$DRY_RUN" = 1 ]; then
  AUTH_CLIENT_ID="<client id>"
  run az ad app create --display-name "$EDL_AUTH_APP_NAME" --sign-in-audience AzureADMyOrg \
    --web-redirect-uris "https://$HOST/.auth/login/aad/callback" --app-roles @infra/app-roles.json
else
  # The registration the last deployment used wins over a lookup by name, so renaming it is safe.
  AUTH_CLIENT_ID=""
  if [ -n "$PREV_AUTH_CLIENT_ID" ] && az ad app show --id "$PREV_AUTH_CLIENT_ID" --output none 2>/dev/null; then
    AUTH_CLIENT_ID=$PREV_AUTH_CLIENT_ID
  else
    AUTH_CLIENT_ID=$(az ad app list --display-name "$EDL_AUTH_APP_NAME" --query "[?displayName=='$EDL_AUTH_APP_NAME'].appId | [0]" -o tsv)
  fi
  if [ -n "$AUTH_CLIENT_ID" ]; then
    note "Using the existing app registration $AUTH_CLIENT_ID."
    # Keep every redirect address that is already registered and add this console's if it is missing.
    REDIRECTS=()
    while IFS= read -r uri; do [ -z "$uri" ] || REDIRECTS[${#REDIRECTS[@]}]=$uri; done <<EOF
$(az ad app show --id "$AUTH_CLIENT_ID" --query "web.redirectUris[]" -o tsv)
EOF
    case " ${REDIRECTS[*]-} " in
      *" https://$HOST/.auth/login/aad/callback "*) ;;
      *) REDIRECTS[${#REDIRECTS[@]}]="https://$HOST/.auth/login/aad/callback" ;;
    esac
    run az ad app update --id "$AUTH_CLIENT_ID" --web-redirect-uris "${REDIRECTS[@]}" --app-roles @infra/app-roles.json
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
# The console creates any feed blob that is missing by itself (within five minutes of the
# code being deployed, and whenever it is used), so this step only makes the feed URLs
# answer straight away. Blobs that exist are never touched. Shared keys are off, so this
# signs in as you: you get write access to the feed container for as long as it takes and
# lose it again afterwards.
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
  for blob in temporary.txt permanent.txt perimeter.txt isolationinbound.txt isolationoutbound.txt appexception.txt; do
    tries=0
    until [ "$(az storage blob exists --account-name "$STORAGE" -c "$EDL_FEED_CONTAINER" -n "$blob" --auth-mode login --query exists -o tsv 2>/dev/null)" = true ] \
       || az storage blob upload --account-name "$STORAGE" -c "$EDL_FEED_CONTAINER" -n "$blob" -f .empty-feed.txt \
            --content-type "text/plain; charset=utf-8" --auth-mode login --overwrite false --output none 2>/dev/null; do
      tries=$((tries + 1))
      if [ "$tries" -ge 8 ]; then ok=0; break; fi
      note "Waiting for storage to accept the upload of $blob ($tries/8)..."
      sleep 15
    done
    [ "$ok" = 1 ] || break
    note "$blob is in place."
  done
  rm -f .empty-feed.txt
  [ "$had" != 0 ] || az role assignment delete --assignee "$me" --role "Storage Blob Data Contributor" --scope "$scope" --output none 2>/dev/null || true
  [ "$ok" = 1 ]
}
if [ "$STORAGE_EXISTS" = 1 ] || [ "$CREATE_STORAGE" != true ]; then
  note "The storage account was already there, so this is left to the console: it creates any feed"
  note "blob that is missing, empty, and never touches one that exists."
elif [ "$DRY_RUN" = 1 ]; then
  note "(would create the four feed blobs, empty, in $STORAGE/$EDL_FEED_CONTAINER where they are missing)"
elif ! seed_blobs; then
  note "Could not put the empty feed blobs in place from here (this machine's address is probably not in"
  note "the storage source ranges, or the role assignment has not taken effect yet). Nothing else is"
  note "affected: the console creates them itself within five minutes of the code being deployed."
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

# Changing the policy takes the Azure role Owner on the storage account. It is reported here, never granted.
if [ "$DRY_RUN" = 1 ]; then
  note "(would report whether you hold the Owner role on $STORAGE, which is what editing the policy takes)"
else
  ME=${ME:-$(az ad signed-in-user show --query id -o tsv 2>/dev/null || true)}
  OWNERS=$([ -z "$ME" ] || az role assignment list --assignee "$ME" --scope "$STORAGE_ID" --role Owner \
             --include-inherited --include-groups --query "length(@)" -o tsv 2>/dev/null || true)
  if [ -n "$OWNERS" ] && [ "$OWNERS" != 0 ]; then
    note "You hold the Owner role on $STORAGE, so you can edit the policy."
  else
    note "You do not appear to hold the Owner role on $STORAGE, so the policy editor will be read-only for you."
    note "Someone who may assign roles can run:  az role assignment create --assignee <user> --role Owner --scope $STORAGE_ID"
  fi
fi

bold "Done"
note "Console:      https://$HOST   (from one of: $EDL_CONSOLE_CIDRS)"
note "Health check: https://$HOST/api/health"
note "Feed URLs for the firewall's External Dynamic Lists (type IP List):"
for blob in temporary.txt permanent.txt perimeter.txt isolationinbound.txt isolationoutbound.txt appexception.txt; do
  note "  https://$STORAGE.blob.core.windows.net/$EDL_FEED_CONTAINER/$blob"
done
note "A feed blob that is missing is created empty by the console itself."
note "Feeds imported with Feed aggregator, and ASN feeds (as<number>.txt), appear in the same container."
note "Start on the Overview page. Point at 'Policy v1 active' in the header to see the policy; saving a change"
note "takes the Azure role Owner on the storage account $STORAGE, whatever app role you have."
note "To update this deployment later (new code, new template): ./deploy.sh --update"
note "Imported and ASN feeds are refreshed by a timer every 5 minutes; the app needs outbound internet access for that."
note "To remove everything: az group delete --name $RG   and   az ad app delete --id $AUTH_CLIENT_ID"
