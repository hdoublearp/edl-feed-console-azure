# EDL Feed Console (Azure)

A web console for adding IP indicators to the Palo Alto external dynamic lists (EDLs) held in Azure Blob Storage. It runs entirely in Azure, in one resource group, using only native Azure resources. One interactive command, `./deploy.sh`, creates the resource group and everything in it.

Users sign in with their organization's Microsoft account. The console validates each entry, writes it to the feed through a managed identity, and records who asked for what. Users never get access to the storage account, and no key, secret or connection string with a credential exists anywhere.

## Feeds

| Feed | Blob (container `ioc` in the feed storage account) | Expiry | Notes |
|---|---|---|---|
| Temporary IOC | `temporary.txt` | Chosen duration, 1 hour to 90 days | |
| Permanent IOC | `permanent.txt` | Never | Needs a confirmation tick. |
| Perimeter | `perimeter.txt` | Never | A permanent inbound block at the perimeter, for hosts that should be reachable over VPN only; the firewall rule that uses the list decides what that means. The organization's own ranges are allowed here, as in Isolation. Needs a confirmation tick. |
| Isolation | `isolationinbound.txt`, `isolationoutbound.txt` | Chosen duration, or permanent | Each request must tick Inbound, Outbound or both. The organization's own ranges are allowed here and in Perimeter, and in no other feed. Choosing **Permanent** as the duration keeps the entry until someone removes it, and asks for a confirmation tick. |

The Isolation form also has an **Allow basic services** checkbox. Ticking it lists the same addresses in `appexception.txt` as well, with the same expiry, reason and requester; they leave that list when the entry expires or is removed. A firewall rule can use the list to keep chosen applications reachable for isolated hosts. The console does not know what that rule allows: the **?** beside the checkbox shows a help text that is a placeholder until you change it in the policy editor, on the **Options** tab.

**One-time policy override.** The private ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) stay on the never-block list, and a request that contains one is refused as before. For Isolation only, the policy also lists them as ranges *one request may override*. When an entry on the Isolation form is refused by one of those ranges and nothing else, a **One-time policy override** checkbox appears under the form; it is not shown otherwise. Ticking it arms the override for that request: the entry is accepted, marked in amber, and the review dialog names it. The override switches itself off when the entries or the feed change and after the request is sent, so the next request starts without it. The server applies the same rule and refuses an override that no entry needs, one on a feed whose policy offers none, and anything on the never-block list that the feed does not list as overridable. An entry added this way is marked in the ledger, the request log and the IOC viewer. Who may use it is the `override` line in `app/access.json`; as shipped, the same roles that can add to the feeds. Which ranges can be overridden, per feed, is edited in the policy editor on the **Feeds** tab; clear the list to switch the override off.

The never-block list (RFC 1918, RFC 6598, the organization's own ranges, public DNS resolvers, 0.0.0.0 and other special ranges) ships in `app/policy.json` and can be changed in the console's [policy editor](#policy-editor). A request containing any protected or malformed entry is refused as a whole.

The console can also keep two more kinds of feed in the same container: lists it [imports](#feed-aggregator) from elsewhere (`<name>.txt`) and feeds it builds for an [AS number](#bgp-asn) (`as<number>.txt`).

## How it works

| Piece | Azure resource | Purpose |
|---|---|---|
| Console and API | Function App `edl-console` (Flex Consumption, Python) | Serves the page, checks and applies requests, removes expired entries every hour, and every 5 minutes refreshes imported and ASN feeds and stores the feed metrics. |
| Sign-in | App Service Authentication with a Microsoft Entra app registration | Every request is signed in before it reaches the code. App roles decide who may do what. |
| Feed storage | Storage account with a feed container and a private ledger container | Holds the feeds the firewall reads, the ledger and the audit records. Created by `deploy.sh`, or an existing one. Shared-key access is disabled on one it creates. |
| Storage access | User-assigned managed identity `edl-console-ident` | The only principal that writes the feeds. Storage Blob Data Contributor on the `ioc` and `edl-ledger` containers only. |
| Network path to storage | Network security perimeter `edl-console-nsp` around the storage account | Admits callers that present a managed identity from this subscription (the console), and the address ranges you list (the firewall). Created by `deploy.sh`, or an existing one, whose other rules are left untouched. |
| Who can open the console | Function App access restrictions | Only the source ranges you pass in `allowedSourceCidrs`; everything else is refused before sign-in. |
| Function host files | Storage account `edlconsolefn…` | Deployment package and timer state. Shared-key access is disabled. |
| Logs | Application Insights on an existing Log Analytics workspace (optional) | Application log. |

Records kept in the private `edl-ledger` container:

- `edl-ledger.json`: every entry with who added it, when, the reason, its expiry and, for Isolation, its directions.
- `audit/<year>/<month>/<request id>.json`: one record per request, including refused and failed ones. The console's **Request log** button shows the latest 50.
- `policy/policy.json` and `policy/history/`: the policy saved from the policy editor, and every earlier version.
- `sources/sources.json`: the imported feeds and AS numbers, with the result of their last update.
- `metrics/feeds.json`: each feed's entry count every 15 minutes, for a week.

## The console

The header has a button for each part of the console.

| Button | What it opens |
|---|---|
| **Overview** | The main page: figures for every feed, a live view of requests, who is using the console, and facts about the app. |
| **Blocking** | The request form: choose a feed and duration, enter indicators and a reason, review and submit. Isolation's duration list ends with **Permanent**. |
| **IOC viewer** | A table for each feed, editable. |
| **Feed aggregator** | Lists published elsewhere that the console imports and keeps up to date. |
| **BGP ASN** | Feeds built from the address blocks registered to an AS number. |
| **Purge stale**, **Request log** | Remove expired entries now; the latest 50 requests. |
| **Policy v*N* active** | The version of the never-block policy in force. Pointing at it turns it into **Edit policy**. Saving a change takes the Azure role Owner on the feed storage account. |

Cards slide into place when you switch between Overview and Blocking. The address ends in `#overview` or `#blocking`, so a reload or a bookmark returns to the same view.

### Overview

- **Tiles:** number of feeds, entries across all of them, entries pending expiration, entries expiring in the next 24 hours, people using the console, and requests in the last minute.
- **Feeds:** one row per feed blob, including imported and ASN feeds, with its entries, how many are pending expiration (and how many are already due and waiting for the hourly timer), the next expiry, when the blob last changed, and a trend line of its entry count.
- **Live requests:** each request the console answers, newest first, with the time, the caller's address, the path, the result and the signed-in user. It updates every 2 seconds while the Overview is on screen; **Pause** freezes the list.
- **Server** and **Sessions:** the Function App, instance, region, storage account and policy version; and the people seen in the last 15 minutes.

What is stored and what is not:

- **Feed metrics are stored.** Every 15 minutes each feed's entry count is added to `metrics/feeds.json` in the ledger container. A week is kept. That is what the trend line shows.
- **Live requests and the session count are not stored.** They are held in memory, at most 250 requests and a few hundred addresses, and cost next to nothing.

> [!NOTE]
> In Azure the live view and the session count are **per instance of the Function App**. The app can run on several instances, and an idle app is scaled away, so what you see is a recent sample from the instance that answered you, not a complete log. For a complete record of console requests use Application Insights. Requests that were refused before sign-in (wrong network, not signed in) never reach the code and are not shown.
>
> Firewalls fetch the feed blobs **from the storage account directly**, not through the app, so those fetches do not appear in the live view and there is no "fetched" count. Use the storage account's own logs for that.
>
> A "session" here is a signed-in person the instance has seen in the last 15 minutes. Sign-in sessions themselves are held by App Service Authentication, which the app cannot count.

### Feed aggregator

Imports a list published somewhere else, such as a threat-intelligence block list, and keeps a copy as a blob in the feed container. The firewall only ever talks to your storage account, and keeps getting the last good copy if the source is down.

1. Select **Feed aggregator**.
2. Enter a name (lower-case letters, digits and hyphens). It becomes the blob name: `my-feed` is stored as `my-feed.txt`.
3. Enter the address of the list (`http://` or `https://`) and choose how often to fetch it.
4. Select **Import**. The list is fetched once straight away, then again whenever the interval has passed.

From each line the console keeps the first thing that is an IP address, a CIDR range or an `a-b` range, and ignores the rest of the line and `#`, `;` and `//` comments. If a fetch fails, or the answer contains nothing that looks like an address, the previous list stays in place. **↻** fetches now, **⧉** copies the blob's address for the firewall, **✕** stops importing and deletes the blob.

Fetching is done by a timer that runs every 5 minutes, so an interval of 5 minutes means "at every run" and the shortest useful interval is 5 minutes.

### BGP ASN

Builds a feed of the address blocks registered to the organization that holds an AS number, stored as `as<number>.txt` in the feed container (for example `as64500.txt`), and rebuilds it every day.

1. Select **BGP ASN**, enter the AS number (`AS64500` or `64500`), optionally a note, and select **Follow**.
2. The blob exists at once, empty. It is filled at the next 5-minute timer run.

The daily rebuild runs at 00:00 UTC. Change the time next to **Rebuild daily at** and select **Set time**; the time is in UTC unless a time zone has been configured on the Function App. **Rebuild all now** asks for a rebuild at the next timer run.

The data comes from the `delegated-extended` statistics files the five regional internet registries (ARIN, RIPE NCC, APNIC, LACNIC and AFRINIC) publish every day; about 45 MB is downloaded per rebuild to the instance's temporary disk. If a registry's own server cannot be reached, the copy another registry mirrors is used.

> [!NOTE]
> This is registration data, not the routing table. A feed does not include blocks the organization holds under a different registry account, or blocks it announces that are registered to someone else.

Both dialogs have a tick box, on by default: **Leave out anything that touches the never-block policy**. The limit on how wide a range may be does not apply to these feeds. The aggregator refuses addresses on the app's own machine and link-local addresses (where the platform's identity and metadata services are), including after a redirect.

The Function App needs outbound internet access to fetch lists and registry files. A Flex Consumption app has it unless you have integrated it with a virtual network that blocks it.

### Policy editor

The never-block list, the limits, the block durations, the categories and sources on the request form, the feed names, and the name and help text of the **Allow basic services** checkbox (the **Options** tab) can be changed in the console, but only by **a signed-in user who holds the Azure role Owner on the feed storage account**. The app roles do not decide this: an `EDL.Admin` who is not an owner cannot save, and an `EDL.Operator` who is an owner can. For everyone else the header shows the version without **Edit policy**, selecting it says why they cannot edit, and the server refuses a save. The never-block list itself stays visible to everyone in the Blocking view.

What counts as an owner:

- The built-in **Owner** role, assigned to the person or to a group they are in, on the storage account itself or inherited from its resource group, subscription or a management group.
- Nothing else. **Storage Blob Data Owner**, Contributor and custom roles do not count, and neither does Owner on a single container or on another resource group.

On each save the console asks Azure Resource Manager for the user's role assignments at the storage account, using its managed identity (which has the Reader role on the account for this, and the account's resource ID in the app setting `EDL_STORAGE_RESOURCE_ID`). An answer is remembered for two minutes, so a role that was just granted or removed takes up to two minutes to show. If Azure cannot be asked, or the setting is missing, nobody can save; selecting **Policy v*N* active** says why. To make someone an owner:

```bash
az role assignment create --assignee someone@example.edu --role Owner --scope $(az storage account show -g $RG -n <storage account> --query id -o tsv)
```

Owner on a storage account is a strong role: it also lets that person change the account and who has access to it. That is the point of the rule, since such a person could replace the saved policy blob anyway.

1. Point at **Policy v*N* active** in the header; it becomes **Edit policy v*N***. Select it. (The never-block card in the Blocking view has an **Edit policy** button too.)
2. Edit in place, as in the IOC viewer: one row per range, **Add row**, **✕** to remove, **Filter** to find. The tabs hold the other parts of the policy.
3. Select **Save**. The policy becomes version *N*+1, the header shows the new version, and the request form and the server-side check use it at once.

Every saved version is kept. The **Versions** tab lists them with who saved each; **Load into editor** puts an earlier version in the editor, and saving it makes it the newest version. Saves and refused saves are in the request log.

The editor does not add or remove feeds, because blobs and the ledger are tied to them; that is still done in `app/policy.json`.

The saved policy is the blob `policy/policy.json` in the ledger container, with earlier versions under `policy/history/`. **Once a policy has been saved from the console, the packaged `app/policy.json` is no longer read**, except for which feeds exist at the moment of each save. Each instance re-reads the saved policy at most every 15 seconds, so another instance can apply the previous version for up to 15 seconds after a save.

## Repository layout

| Path | Contents |
|---|---|
| `app/` | The Function App: `function_app.py` (entry point), `edl/core.py` (validation, feeds, ledger, expiry), `edl/api.py` (sign-in, authorization, routes, audit), `edl/sources.py` (feed aggregator and ASN feeds), `edl/live.py` and `edl/metrics.py` (overview), `edl/policy_edit.py` (policy editor), `policy.json`, `access.json`, `web/` (the page). |
| `deploy.sh` | Interactive deployment: asks for the names, then creates everything and deploys the code. |
| `infra/main.bicep` | The Azure resources. `infra/feed-storage.bicep` is the part that creates the feed storage account and its perimeter when asked to. |
| `infra/app-roles.json` | The two app roles for the Entra app registration. |
| `tests/` | Validator vectors, an end-to-end test of the API against a local directory, and tests of the aggregator, ASN feeds, overview and policy editor that fetch nothing from the network. |
| `dev_server.py` | Local test server; not used in Azure. |

## Setup

There are two ways. **`./deploy.sh`** asks you for the names and does everything, including creating the resource group, the feed storage account and its network security perimeter. Run on top of an existing deployment it updates it instead: see [Update an existing deployment](#update-an-existing-deployment). The **manual steps** after it do the same by hand, for when you want to see each command.

You need, for either:

- Azure CLI, signed in (`az login`) to your tenant, and `zip`.
- Owner, or Contributor plus User Access Administrator, on the subscription (to create the resource group) or on an existing resource group. The deployment assigns roles.
- Permission to register an application in Microsoft Entra ID. If app registration is restricted, ask the identity team to register it (manual steps 2 and 4) and give you the client ID.
- To be on a network inside the console source ranges you choose: the Function App refuses other source addresses, including for code deployment.

### Deploy with one command

```bash
./deploy.sh
```

It asks these questions, each with a default you accept by pressing Enter, then shows the plan and waits for a yes before creating anything:

| Question | Default | Notes |
|---|---|---|
| Subscription ID | The one `az` is using | |
| Resource group name | `edl-console-rg` | Created if missing. If it holds an earlier deployment, that deployment's values become the defaults for the rest. |
| Azure region | `eastus`, or the resource group's | |
| Function App name | `edl-console` | Becomes `https://<name>.azurewebsites.net`; must be unique across Azure. |
| Sign-in app registration name | `EDL Feed Console` | Reused if it exists (the one the last deployment used, else one with this name). Redirect addresses already on it are kept. |
| Console source ranges | none; required | Public ranges allowed to open the console, comma-separated. Include the network you are on. |
| Create the feed storage account | yes | Answer no to use an existing account in the resource group. An account that exists and was not created by this script is always used as it is, whatever the answer. |
| Storage account name | `edlfeeds` + 5 digits | Must be unique across Azure. |
| Feed container, ledger container | `ioc`, `edl-ledger` | |
| Allow reading the feed container without credentials | yes | A firewall cannot sign in to Azure, so it reads the feed blobs by URL. Only the feed container; the ledger stays private. |
| Create a network security perimeter | yes | Limits who can reach the storage account to the ranges below and the console. |
| Perimeter name, profile name | `edl-console-nsp`, `edl-console-profile` | |
| Storage source ranges | Same as the console ranges | The firewall that fetches the feeds. Add the network you are deploying from if the script should put the empty feed blobs in place itself. |
| Log Analytics workspace resource ID | empty | Optional; gives you Application Insights logging. |
| Deploy the console code | yes | |
| Give yourself the EDL.Admin role | yes | So you can sign in straight away. |

What it then does, in order:

1. Selects the subscription and creates the resource group if it is not there. In a storage account that is used as it is, creates the feed or ledger container if one is missing (private).
2. Registers the sign-in application (or reuses it) and requires role assignment to sign in.
3. Deploys `infra/main.bicep`: managed identity and its role assignments (write on the two containers, Reader on the storage account), feed storage account and containers, perimeter with its rules, Function App, host storage, sign-in configuration.
4. Adds the federated credential that lets sign-in use the managed identity, so no client secret exists.
5. On a first deployment, creates the four feed blobs, empty, so the feed URLs answer at once. To do this it gives you write access to the feed container and removes it again afterwards. If that fails, or the storage account was already there, nothing is lost: the console creates any missing feed blob itself (see [Feed blobs](#feed-blobs)).
6. Zips `app/` and deploys it.
7. Assigns you EDL.Admin if you asked for it, and tells you whether you hold the Owner role on the storage account, which is what [editing the policy](#policy-editor) takes. It never grants that role.

At the end it prints the console address, the health check address and the four feed URLs to enter on the firewall.

Things to know:

- **Run it again any time.** It reuses what exists, and your previous answers are the defaults. They are kept in `.deploy.env` (names and choices only, not committed). The values passed to the template are in `.deploy.parameters.json`.
- **See the commands first** with `./deploy.sh --dry-run`: it asks the same questions and prints every command without running any; it reads nothing from Azure either, so it cannot tell what already exists. `./deploy.sh --yes` skips the final confirmation.
- **Answers can come from the environment** instead of the keyboard: every question has an `EDL_...` variable (see `.deploy.env` after a run), which becomes that question's default.
- **Feeds without credentials and without a perimeter** would be readable by anyone on the internet who knows the URL, including the Isolation lists. The script warns and stops unless you confirm.
- **To remove everything**, delete the resource group and the app registration; the script prints both commands when it finishes.

Then go to [step 7, Test](#7-test).

### Update an existing deployment

To bring a deployment up to date with this repository (new code, new template, new app settings and role assignments), run the script on top of it:

```bash
./deploy.sh --update
```

It asks nothing, shows the plan and goes ahead. The names come from `.deploy.env`. On a machine that has no `.deploy.env`, name the resource group and the script reads everything else from the last deployment there (the template parameters Azure keeps for the deployment named `edl-console`):

```bash
./deploy.sh --update --resource-group edl-console-rg
```

Plain `./deploy.sh` does the same lookup after you answer the resource group question, and offers what it finds as the defaults, so you can change an answer (the console source ranges, say) while updating.

What an update does and does not touch:

| Thing | On an update |
|---|---|
| Resource group, app registration, enterprise application, federated credential | Looked up first; used if there. The app registration keeps its redirect addresses and gets the app roles from `infra/app-roles.json`. |
| Function App, identity, host storage, sign-in settings, app settings | Brought in line with the template. This is how an older deployment gets `EDL_STORAGE_RESOURCE_ID` and the identity's Reader role, which the policy editor needs. |
| Console code | Deployed again from `app/`. |
| Storage account and perimeter **this script created** | Brought in line with the template and your saved answers (same settings as before unless you changed an answer). |
| Storage account or perimeter **you brought** | Used as they are. Network rules, anonymous access and perimeter rules are not changed, even if a saved answer says "create". Only a missing feed or ledger container is added, private. The console's own inbound rule is added to the perimeter profile, as on a first deployment. |
| Feed blobs, ledger, audit records, saved policy, imported and ASN feeds | Never touched. Missing feed blobs are created empty by the console. |
| App role assignments | Left alone (`--update` does not give anyone EDL.Admin unless your saved answers say so). |
| Owner role on the storage account | Reported, never granted. |

The script decides that it created a storage account or perimeter from the previous deployment's parameters (`createFeedStorage` or `createPerimeter` true, for the same name). If there is no previous deployment named `edl-console` in the resource group, an account that exists is treated as yours.

### Feed blobs

The managed identity holds **Storage Blob Data Contributor** on the feed and ledger containers; the template assigns it. That role covers everything the console does to blobs: read, write and delete. Delete is used by one action only, removing an imported feed or an AS number, which removes that feed's blob. To check what the identity holds:

```bash
az role assignment list --assignee-object-id "$(az identity show -g edl-console-rg -n edl-console-ident --query principalId -o tsv)" --all --query "[].{role:roleDefinitionName, scope:scope}" -o table
```

If you replace the role with a custom one, it must include `Microsoft.Storage/storageAccounts/blobServices/containers/blobs/delete` as well as `read` and `write`; without delete, removing an imported or ASN feed fails with `AuthorizationPermissionMismatch` and the blob stays. With blob soft delete on, a removed feed's blob is kept, hidden, for the retention period. An immutability policy or legal hold on the feed container refuses deletes and overwrites, and the console cannot work on such a container.

The console creates, empty, every feed blob that does not exist yet: the six fixed feeds (`temporary.txt`, `permanent.txt`, `perimeter.txt`, `isolationinbound.txt`, `isolationoutbound.txt`, `appexception.txt`, or the names in the `EDL_BLOB_...` settings; a deployment made before `perimeter.txt` and `appexception.txt` existed uses those two names without any new setting). It does so when the hourly and 5-minute timers run, when someone opens the health check (`/api/health`), and when a request adds to a feed whose blob is missing. A blob that exists is never replaced or emptied by this. So a new deployment needs no blobs uploaded, and a feed blob deleted by mistake comes back empty within five minutes. Its entries are not put back automatically: restore the deleted blob from the storage account's soft delete (7 days in an account `deploy.sh` created) if you need them.

Because a missing blob is now created rather than refused, a mistyped `EDL_BLOB_...` setting no longer fails: it creates a blob under the mistyped name, which the firewall does not read. The health check lists what it created under `created`, and the Overview lists every feed blob with its name.

### Manual steps

These assume the feed storage account, its two containers and (if you use one) the network security perimeter already exist in the resource group. To have the template create the storage account and perimeter here too, add `createFeedStorage=true createPerimeter=true feedReaderCidrs='["198.51.100.0/24"]'` to the deployment in step 3. The feed blobs need not exist: the console creates them, empty.

Run the commands from the repository root.

#### 1. Set names

```bash
SUB=<subscription id>
RG=edl-console-rg
APP=edl-console
SOURCES='["198.51.100.0/24","203.0.113.0/24"]'
az account set --subscription $SUB
```

`SOURCES` is the list of source ranges allowed to open the console; replace the example ranges with your organization's. `APP` becomes the host name `https://edl-console.azurewebsites.net`. It must be unique across Azure; pick another if the deployment says it is taken, and use it everywhere below.

#### 2. Register the sign-in application

```bash
az ad app create --display-name "EDL Feed Console" --sign-in-audience AzureADMyOrg --web-redirect-uris "https://$APP.azurewebsites.net/.auth/login/aad/callback" --app-roles @infra/app-roles.json --query appId -o tsv
```

Keep the client ID it prints:

```bash
AUTH_CLIENT_ID=<the id printed above>
```

Create its enterprise application and require assignment, so only people given a role can sign in at all:

```bash
az ad sp create --id $AUTH_CLIENT_ID
```

```bash
az ad sp update --id $AUTH_CLIENT_ID --set appRoleAssignmentRequired=true
```

No client secret is created. Step 4 lets the Function App prove itself with its managed identity instead.

#### 3. Deploy the Azure resources

Preview first; this changes nothing:

```bash
az deployment group what-if -g $RG -f infra/main.bicep -p appName=$APP authClientId=$AUTH_CLIENT_ID allowedSourceCidrs="$SOURCES"
```

Then deploy:

```bash
az deployment group create -g $RG -n edl-console -f infra/main.bicep -p appName=$APP authClientId=$AUTH_CLIENT_ID allowedSourceCidrs="$SOURCES"
```

Parameters you may want to add after `-p`:

| Parameter | Default | Use |
|---|---|---|
| `logWorkspaceId` | empty | Resource ID of an existing Log Analytics workspace, to get Application Insights logging. Some subscriptions' policy blocks creating a workspace, so the template does not create one. Without it the app runs with no Application Insights. |
| `feedStorageAccount` | `edlconsolefeeds` | Name of the storage account that holds the feeds. |
| `createFeedStorage`, `anonymousFeedRead` | `false`, `false` | Create the storage account and its two containers; let the feed container be read without credentials. |
| `createPerimeter`, `feedReaderCidrs`, `perimeterAccessMode` | `false`, `[]`, `Enforced` | Create the perimeter and put the storage account in it; the ranges allowed to reach storage; `Learning` logs what the rules would do without blocking. |
| `perimeterName`, `perimeterProfile` | `edl-console-nsp`, `edl-console-profile` | The perimeter rule is added to this profile. Pass `perimeterName=''` to skip it. |
| `feedContainer`, `ledgerContainer`, `blob…` | `ioc`, `edl-ledger`, the blob names above | Only if your storage layout differs. Both containers must already exist. |

Existing workspaces in the subscription can be listed with:

```bash
az monitor log-analytics workspace list --query "[].id" -o tsv
```

#### 4. Let sign-in use the managed identity

Read the identity's object ID and the issuer from the deployment:

```bash
az deployment group show -g $RG -n edl-console --query "properties.outputs.{principal:identityPrincipalId.value, issuer:federatedCredentialIssuer.value}" -o json
```

Add them to the app registration as a federated credential (replace the two placeholders):

```bash
az ad app federated-credential create --id $AUTH_CLIENT_ID --parameters '{"name":"edl-console-function-app","issuer":"<issuer>","subject":"<principal>","audiences":["api://AzureADTokenExchange"]}'
```

#### 5. Deploy the code

```bash
(cd app && zip -qr ../app.zip . -x '*__pycache__*' -x '.venv/*')
```

```bash
az functionapp deployment source config-zip -g $RG -n $APP --src app.zip --build-remote true
```

Repeat these two commands whenever anything under `app/` changes, including `policy.json` and `access.json`. If the command is refused for a Flex Consumption app with your CLI version, update the Azure CLI, or use Azure Functions Core Tools from inside `app/`: `func azure functionapp publish $APP`.

#### 6. Give people access

Roles are assigned on the enterprise application, to users or to groups:

- Portal: Microsoft Entra ID → Enterprise applications → EDL Feed Console → Users and groups → Add user/group → pick the person or group and the role.

Or with the CLI, for one user:

```bash
SP_ID=$(az ad sp show --id $AUTH_CLIENT_ID --query id -o tsv)
```

```bash
ROLE_ID=$(az ad sp show --id $AUTH_CLIENT_ID --query "appRoles[?value=='EDL.Operator'].id | [0]" -o tsv)
```

```bash
USER_ID=$(az ad user show --id someone@example.edu --query id -o tsv)
```

```bash
az rest --method POST --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$SP_ID/appRoleAssignedTo" --body "{\"principalId\":\"$USER_ID\",\"resourceId\":\"$SP_ID\",\"appRoleId\":\"$ROLE_ID\"}"
```

What each role may do is set in `app/access.json`. As shipped, `EDL.Operator` and `EDL.Admin` can both view, add to every feed, edit, purge, manage imported and ASN feeds (the `sources` line), and use the one-time policy override (the `override` line; remove a role from it to keep the override from that role). Changing the policy is not in this file: it takes the Azure role Owner on the feed storage account (see [Policy editor](#policy-editor)), which you assign in Azure, not here. The template gives the app's identity the Reader role on the storage account so it can check. To reserve a feed, remove `EDL.Operator` from its line and redeploy the code. A feed or action missing from the file admits nobody. A line can also list sign-in names under `"users"` to admit individuals without a role.

#### 7. Test

1. From an allowed network, open `https://edl-console.azurewebsites.net`. You should be sent to Microsoft sign-in and then see the console with your name in the header.
2. Open `https://edl-console.azurewebsites.net/api/health`. `"ok": true` means the managed identity can reach both containers. If it reports that storage refused the network path, see "Network path to storage" below.
3. Submit one test indicator to the Temporary IOC feed with a 1 hour duration. The result dialog should show it applied; `temporary.txt` should contain it, and **IOC viewer** and **Request log** should show it.
4. Remove it again in the IOC viewer, or let it expire.
5. The **Overview** should list the feeds with their entry counts and show your own requests arriving under **Live requests**. Pointing at **Policy v1 active** should offer **Edit policy**; saving there should work if you hold the Owner role on the storage account and be refused with an explanation if you do not.

## Operating it

- **Changing the rules:** use the [policy editor](#policy-editor) (needs the Azure role Owner on the feed storage account).
- **Updating the deployment:** `./deploy.sh --update` (see [Update an existing deployment](#update-an-existing-deployment)).
- **Changing feeds or access:** edit `app/policy.json` (which feeds exist) or `app/access.json` and repeat step 5. Once a policy has been saved from the console, changes to anything else in `app/policy.json` have no effect.
- **Imported and ASN feeds:** a second timer runs every 5 minutes. It fetches imported lists whose interval has passed, rebuilds ASN feeds at their daily time, and stores the feed metrics.
- **Expiry:** a timer in the Function App runs at minute 7 of every hour and removes entries past their duration. **Purge stale** does the same immediately. Permanent entries and lines added to a blob by hand are never removed by it.
- **Viewer:** reads the blobs live. Rows can be removed and reasons edited. Rows can be added to the Temporary and Permanent feeds there; Isolation entries are added from the request form, where the direction is chosen.
- **Logs:** request history is in the Request log and the `audit/` blobs. Application errors are in Application Insights if `logWorkspaceId` was given, otherwise use Log stream on the Function App.
- **Sign-out:** the link next to your name.

## Network path to storage

The feed storage account sits in a network security perimeter (`edl-console-nsp`) that admits only the ranges you list: your organization's and the firewall's. `deploy.sh` creates it with one inbound rule, `AllowFeedReaders`, for those ranges; an existing perimeter keeps its own rules. The Function App is in the same Azure region as the storage account, and storage ignores address-based rules for callers in its own region, so an address rule cannot admit it. The template instead adds an inbound rule named `AllowEdlConsoleIdentity` that admits callers presenting a managed identity from this subscription. Two things to know about it:

- It is subscription-wide: any managed identity in the subscription passes the network check. Passing it grants nothing by itself; the caller still needs a role on the container, and only `edl-console-ident` has one.
- It has not been exercised against a real storage account yet. `/api/health` in step 7 is the test.

If the health check still reports a network refusal, the alternative that stays inside the resource group is a private endpoint for the storage account's blob service on a virtual network, with the Function App integrated into that network. That adds a virtual network, a private endpoint and a private DNS zone to the template.

## Security notes

- **Trust in the platform sign-in.** The code identifies the user from the header App Service Authentication adds, and accepts it only for this tenant and this app registration. Do not turn authentication off on the Function App, and keep the access restrictions in place.
- **Cross-site requests.** Changes are accepted only from the console page itself (same origin, JSON, a console-only header).
- **Who can change the rules.** Only a signed-in user who holds the Azure role Owner on the feed storage account can change the policy in the console; the check is made by the server against Azure on every save, fails closed, and every save and refusal is versioned and audited. The app's identity holds Reader on the storage account to make that check, which lets it read the account's configuration and role assignments but not its blobs or keys. Anyone who can deploy code to the Function App can change `policy.json` and `access.json`, and anyone who can write to the ledger container can replace the saved policy. Limit the Owner role, Contributor rights on the resource group, and access to that container accordingly.
- **Imported lists.** An imported feed is someone else's list. The console leaves out anything that touches the never-block policy unless you untick that, but it cannot judge the rest. Import only lists you would be willing to block on.
- **Outbound fetching.** Anyone who may manage imported feeds can make the app fetch an address of their choosing. The app refuses its own machine and link-local addresses, and keeps only lines that are addresses, so the answer cannot be read back; private addresses on a virtual network the app is integrated with are reachable.
- **Feed container.** When `deploy.sh` creates the storage account with reading without credentials switched on, anyone who can reach the account can read a feed blob by its URL; the perimeter's `AllowFeedReaders` rule is what limits that to your firewall and your own ranges. Keep the perimeter enforced, and do not put anything but feeds in that container.
- **Ledger container.** It holds names and reasons, the saved policy, the list of imported feeds and the metrics; keep it private, and keep it separate from the feed container (the template always does).
- **Timing.** A temporary entry can outlive its duration by up to an hour, until the next timer run.

## Tests and local run

```bash
python3 tests/test_edl.py
```

```bash
python3 tests/test_sources.py
```

```bash
python3 tests/test_console.py
```

```bash
node tests/test_validate.js
```

To try the console without Azure:

```bash
python3 dev_server.py
```

It serves `http://localhost:8766` (or the port you pass) with a fixed test user who has `EDL.Admin` and is treated as an owner of the storage account, a local folder (`.dev-store/`) in place of blob storage, and a loop every 20 seconds in place of the 5-minute timer. Set `EDL_DEV_STORAGE_OWNER=0` to see the policy editor refuse to save, and `EDL_DEV_ROLES=EDL.Operator` to see the console as an operator. `EDL_DEV_STORAGE_OWNER` is only honoured by the local test server, never in Azure.

## Verification status

- Verified locally: the test suite passes; the console was exercised in a browser against the local test server (add, Isolation with both lists, purge, viewer edit, request log); the Function App entry point loads and answers with the Azure Functions library.
- Verified locally for the overview, feed aggregator, BGP ASN and policy editor: their tests pass; in a browser against the local test server, an imported feed, an ASN feed built from the real registry files, the overview figures and live request list, switching between Overview and Blocking, and saving a policy version that the request form and the server check then applied.
- Verified without deploying: `infra/main.bicep` compiles, and an `az deployment group what-if` dry run of an earlier revision succeeded.
- Verified without deploying: `deploy.sh` was run with `--dry-run` through each combination of answers, and the parameters it writes match the compiled template. The update path (`--update`, with and without `.deploy.env`, on a deployment the script made and on a storage account it did not make) and a first-time run were exercised under bash 3.2 against a stand-in `az` that answers from a script and changes nothing.
- One-time policy override: the tests and the vectors cover it in both validators, including its own permission. The page change is the same code as the local edition, where it was exercised in a browser; it was not opened in a browser in this edition.
- Perimeter and "Allow basic services": the tests cover them (the feed, the optional list written and removed with its entry, the editor changing only the option's name and help text). The page change is the same code as the local edition, where it was exercised in a browser; it was not opened in a browser in this edition, and the default blob names were not exercised in Azure.
- Permanent option on Isolation: the tests cover it (accepted with `ttl_hours: null`, refused when the duration is left out, refused for Temporary). The form change is the same code as the local edition, where it was exercised in a browser; it was not opened in a browser in this edition.
- Verified locally for the owner rule and blob creation: the tests cover who may save (Owner direct, inherited, wrong role, wrong scope, lookup failure, missing setting) against a stand-in for Azure Resource Manager, and that missing feed blobs are created empty while existing ones are left alone.
- Not yet verified in Azure for those: the role-assignment lookup as the managed identity (`$filter=assignedTo(...)` with the Reader role), including group membership and inherited assignments; reading an earlier deployment's parameters with the real CLI; and `az storage container-rm` on an existing account.
- Not yet verified for the new parts: the 5-minute timer trigger, blob deletion and blob last-modified times through the managed identity, the caller address the platform passes (`X-Forwarded-For`), outbound fetching from the Function App, and the live view across several instances have only run against the local stand-ins.
- Not yet verified: nothing has been deployed. `deploy.sh` has never run against a subscription, and the new storage account, perimeter and association in `infra/feed-storage.bicep` have only been compiled. The sign-in flow with a federated credential, the perimeter rule admitting the Function App, code deployment to Flex Consumption, and the access restrictions are untested until the setup steps are run.

## License

[MIT](LICENSE)
