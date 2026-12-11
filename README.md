# EDL Feed Console (Azure)

A web console for adding IP indicators to the Palo Alto external dynamic lists (EDLs) held in Azure Blob Storage. It runs entirely in Azure, in one resource group, using only native Azure resources. One interactive command, `./deploy.sh`, creates the resource group and everything in it.

Users sign in with their organization's Microsoft account. The console validates each entry, writes it to the feed through a managed identity, and records who asked for what. Users never get access to the storage account, and no key, secret or connection string with a credential exists anywhere.

## Feeds

| Feed | Blob (container `ioc` in the feed storage account) | Expiry | Notes |
|---|---|---|---|
| Temporary IOC | `temporary.txt` | Chosen duration, 1 hour to 90 days | Blob must already exist. |
| Permanent IOC | `permanent.txt` | Never | Blob must already exist. Needs a confirmation tick. |
| Isolation | `isolationinbound.txt`, `isolationoutbound.txt` | Chosen duration | Each request must tick Inbound, Outbound or both. The organization's own ranges are allowed here and in no other feed. Each blob is created by the first request that uses it. |

The never-block list (RFC 1918, RFC 6598, the organization's own ranges, public DNS resolvers, 0.0.0.0 and other special ranges) is in `app/policy.json`. A request containing any protected or malformed entry is refused as a whole.

## How it works

| Piece | Azure resource | Purpose |
|---|---|---|
| Console and API | Function App `edl-console` (Flex Consumption, Python) | Serves the page, checks and applies requests, removes expired entries every hour. |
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

## Repository layout

| Path | Contents |
|---|---|
| `app/` | The Function App: `function_app.py` (entry point), `edl/core.py` (validation, feeds, ledger, expiry), `edl/api.py` (sign-in, authorization, routes, audit), `policy.json`, `access.json`, `web/` (the page). |
| `deploy.sh` | Interactive deployment: asks for the names, then creates everything and deploys the code. |
| `infra/main.bicep` | The Azure resources. `infra/feed-storage.bicep` is the part that creates the feed storage account and its perimeter when asked to. |
| `infra/app-roles.json` | The two app roles for the Entra app registration. |
| `tests/` | Validator vectors and an end-to-end test of the API against a local directory. |
| `dev_server.py` | Local test server; not used in Azure. |

## Setup

There are two ways. **`./deploy.sh`** asks you for the names and does everything, including creating the resource group, the feed storage account and its network security perimeter. The **manual steps** after it do the same by hand, and are the way to go when the storage account and perimeter already exist and you want to see each command.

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
| Azure region | `eastus` | |
| Resource group name | `edl-console-rg` | Created if missing. |
| Function App name | `edl-console` | Becomes `https://<name>.azurewebsites.net`; must be unique across Azure. |
| Sign-in app registration name | `EDL Feed Console` | Reused if one with this name exists. |
| Console source ranges | none; required | Public ranges allowed to open the console, comma-separated. Include the network you are on. |
| Create the feed storage account | yes | Answer no to use an existing account in the resource group. |
| Storage account name | `edlfeeds` + 5 digits | Must be unique across Azure. |
| Feed container, ledger container | `ioc`, `edl-ledger` | |
| Allow reading the feed container without credentials | yes | A firewall cannot sign in to Azure, so it reads the feed blobs by URL. Only the feed container; the ledger stays private. |
| Create a network security perimeter | yes | Limits who can reach the storage account to the ranges below and the console. |
| Perimeter name, profile name | `edl-console-nsp`, `edl-console-profile` | |
| Storage source ranges | Same as the console ranges | The firewall that fetches the feeds, and the network you are deploying from. |
| Log Analytics workspace resource ID | empty | Optional; gives you Application Insights logging. |
| Deploy the console code | yes | |
| Give yourself the EDL.Admin role | yes | So you can sign in straight away. |

What it then does, in order:

1. Selects the subscription and creates the resource group.
2. Registers the sign-in application (or reuses it) and requires role assignment to sign in.
3. Deploys `infra/main.bicep`: managed identity, feed storage account and containers, perimeter with its rules, Function App, host storage, sign-in configuration.
4. Adds the federated credential that lets sign-in use the managed identity, so no client secret exists.
5. Creates the two empty feed blobs, `temporary.txt` and `permanent.txt`, which the console refuses to create itself. To do this it gives you write access to the feed container and removes it again afterwards.
6. Zips `app/` and deploys it.
7. Assigns you EDL.Admin.

At the end it prints the console address, the health check address and the four feed URLs to enter on the firewall.

Things to know:

- **Run it again any time.** It reuses what exists, and your previous answers are the defaults. They are kept in `.deploy.env` (names and choices only, not committed). The values passed to the template are in `.deploy.parameters.json`.
- **See the commands first** with `./deploy.sh --dry-run`: it asks the same questions and prints every command without running any. `./deploy.sh --yes` skips the final confirmation.
- **Answers can come from the environment** instead of the keyboard: every question has an `EDL_...` variable (see `.deploy.env` after a run), which becomes that question's default.
- **Feeds without credentials and without a perimeter** would be readable by anyone on the internet who knows the URL, including the Isolation lists. The script warns and stops unless you confirm.
- **To remove everything**, delete the resource group and the app registration; the script prints both commands when it finishes.

Then go to [step 7, Test](#7-test).

### Manual steps

These assume the feed storage account, its two containers, the two empty feed blobs and (if you use one) the network security perimeter already exist in the resource group. To have the template create the storage account and perimeter here too, add `createFeedStorage=true createPerimeter=true feedReaderCidrs='["198.51.100.0/24"]'` to the deployment in step 3; the empty feed blobs still have to be uploaded.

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

What each role may do is set in `app/access.json`. As shipped, `EDL.Operator` and `EDL.Admin` can both view, add to every feed, edit and purge. To reserve a feed, remove `EDL.Operator` from its line and redeploy the code. A feed or action missing from the file admits nobody. A line can also list sign-in names under `"users"` to admit individuals without a role.

#### 7. Test

1. From an allowed network, open `https://edl-console.azurewebsites.net`. You should be sent to Microsoft sign-in and then see the console with your name in the header.
2. Open `https://edl-console.azurewebsites.net/api/health`. `"ok": true` means the managed identity can reach both containers. If it reports that storage refused the network path, see "Network path to storage" below.
3. Submit one test indicator to the Temporary IOC feed with a 1 hour duration. The result dialog should show it applied; `temporary.txt` should contain it, and **IOC viewer** and **Request log** should show it.
4. Remove it again in the IOC viewer, or let it expire.

## Operating it

- **Changing rules, feeds or access:** edit `app/policy.json` or `app/access.json` and repeat step 5.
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
- **Who can change the rules.** Anyone who can deploy code to the Function App can change `policy.json` and `access.json`. Limit Contributor rights on the resource group accordingly.
- **Feed container.** When `deploy.sh` creates the storage account with reading without credentials switched on, anyone who can reach the account can read a feed blob by its URL; the perimeter's `AllowFeedReaders` rule is what limits that to your firewall and your own ranges. Keep the perimeter enforced, and do not put anything but feeds in that container.
- **Ledger container.** It holds names and reasons; keep it private.
- **Timing.** A temporary entry can outlive its duration by up to an hour, until the next timer run.

## Tests and local run

```bash
python3 tests/test_edl.py
```

```bash
node tests/test_validate.js
```

To try the console without Azure:

```bash
python3 dev_server.py
```

It serves `http://localhost:8766` with a fixed test user and a local folder (`.dev-store/`) in place of blob storage.

## Verification status

- Verified locally: the test suite passes; the console was exercised in a browser against the local test server (add, Isolation with both lists, purge, viewer edit, request log); the Function App entry point loads and answers with the Azure Functions library.
- Verified without deploying: `infra/main.bicep` compiles, and an `az deployment group what-if` dry run of an earlier revision succeeded.
- Verified without deploying: `deploy.sh` was run with `--dry-run` through each combination of answers, and the parameters it writes match the compiled template.
- Not yet verified: nothing has been deployed. `deploy.sh` has never run against a subscription, and the new storage account, perimeter and association in `infra/feed-storage.bicep` have only been compiled. The sign-in flow with a federated credential, the perimeter rule admitting the Function App, code deployment to Flex Consumption, and the access restrictions are untested until the setup steps are run.

## License

[MIT](LICENSE)
