# AGENTS.md

Read this before changing anything. It records what this project is, how it was designed, the rules that hold it together, and what has and has not been verified, so you can pick up where the previous work stopped.

## What this is

EDL Feed Console: a web console that lets security staff add IP indicators (addresses and CIDR ranges) to Palo Alto external dynamic list (EDL) feeds. An EDL feed is a plain text file, one entry per line, that a firewall fetches from a URL on a schedule. The console's job is to make adding to those files safe: every entry is validated against a never-block policy, every change is recorded, and temporary entries expire by themselves.

There are three editions of the same console, in three repositories owned by the same person. They share the page, the validator, the policy format, the feed and ledger formats and the test vectors. They differ in where they run, who the user is, and where the files live.

| Edition | Repository | Runs as | Users are identified by | Feeds stored in |
|---|---|---|---|---|
| Pages | `hdoublearp/edl-feed-console-pages` | Static page on GitHub Pages + GitHub Actions workflows | GitHub account (issue author's repository permission) | Azure Blob Storage |
| Azure | `hdoublearp/edl-feed-console-azure` | Azure Function App (Python) | Microsoft Entra ID sign-in, app roles | Azure Blob Storage |
| Local | `hdoublearp/edl-feed-console-local` | One Python program, standard library only | Optional: local administrator with TOTP, optional SAML | Local files |

**This repository is the Azure edition.**

## Rules that apply to all three editions

These are the invariants. Do not break them without the owner asking for it.

1. **Two validators, one truth.** The Python validator is authoritative and runs on the server side. `validate.js` mirrors it in the browser for instant feedback only. Both are tested against the same `tests/vectors.json`. Any change to validation goes into both, plus new vectors, in the same change.
2. **A request is all or nothing.** If any entry is malformed or protected, the whole request is refused and nothing is written.
3. **The never-block list lives in `policy.json`** and is read by both the page and the server. It holds special ranges, RFC 1918, RFC 6598, public DNS resolvers, and the organization's own ranges. Ranges wider than /24 (IPv4) or /64 (IPv6) are refused (`min_prefix`).
4. **Feeds.** `temp` (expires), `perm` (never expires, needs a confirmation tick in the page), `isolation` (expires; has two `targets`, inbound and outbound, each its own file; the request must tick at least one). A feed with `ttl` and `permanent_option` (Isolation, as shipped) also accepts `ttl_hours: null`: the entry is recorded with no expiry, exactly as in `perm`, and the page asks for the same confirmation tick. A request that leaves `ttl_hours` out is still refused, and `temp` never accepts `null`. `perimeter` is a second never-expiring feed with its own file (`perimeter.txt`) and the same exemptions as Isolation; what it means is decided by the firewall rule that reads it. A target marked `optional` (Isolation's `appexception`, shown as "Allow basic services", file `appexception.txt`) is an extra list the same entries can also go to: it is stored in the entry's `directions` like any target, so expiry and removal follow, but it never satisfies the "at least one" rule, and its `label` and `help` are the only things about a feed's targets the policy editor can change. A feed's `override` list names never-block ranges that one request may override there (Isolation: the RFC 1918 ranges). They are not exemptions: `validate(raw, feed)` still refuses them, and only `validate(raw, feed, override=True)` lets them through, in both validators and with vectors for it. A request asks with `"override": true`; the server refuses it when the feed lists nothing, when no entry needs it, and for everything else on the never-block list. Entries that needed it carry `override: true` in the ledger. The page offers the checkbox only when an entry is refused by an overridable range alone, and disarms it whenever the feed or the entries change and after sending: keep it hard to reach and impossible to leave on. Isolation `exempt`s the organization's own ranges so internal hosts can be listed there and nowhere else. Exemption is by exact match of a protected entry's CIDR, not by containment.
5. **The ledger** (`edl-ledger.json`) records every entry: who, when, reason, expiry, originating request and, for Isolation, directions. Expiry is driven by the ledger, never by parsing the feed file.
6. **Hand-added lines are respected.** A line someone put in a feed file by hand has no ledger record: it shows as `manual` in the viewer, is never removed by expiry, and can be removed in the viewer even if it is a protected address. Giving it a reason in the viewer adopts it with no expiry.
7. **A feed blob that is missing is created empty, and one that exists is never replaced by that.** `core.ensure_feed_blobs` runs from both timers and the health check, and `core.update_blob` treats a missing blob as empty. (Earlier versions refused to create Temporary and Permanent; that rule is gone in this edition.) Creation uses a create-only write, so it cannot overwrite a blob that appeared in the meantime.
8. **Writes are read-modify-write guarded by a version check** (blob ETag or file hash) and retried, so concurrent requests never lose entries.
9. **Request bodies are untrusted input.** They are parsed as JSON and validated field by field; they are never interpolated into a shell or a path.
10. **The page has a strict Content-Security-Policy**: no inline scripts or styles, same-origin connections only. New UI must work inside it (no inline `style=`, no inline handlers, build DOM with `textContent`, never `innerHTML` with data).
11. **Removing an entry is always allowed; adding one is always validated.** Viewer removals skip the never-block check; viewer additions do not. Rows cannot be added to Isolation from the viewer because they would have no direction.

## The page

`index.html`, `app.js`, `app.css`, `theme.js`, `validate.js`. No framework, no build step, no dependencies.

- Two views, switched by header buttons and the address hash: **Overview** (`#overview`, the default) and **Blocking** (`#blocking`, the request form and policy panel). Cards in a view animate in (`card-in`); `prefers-reduced-motion` turns that off.
- Overview: tiles, a feeds table with a sparkline of stored entry counts, a live request list (polls `/api/live?since=` every 2 s only while visible), server facts and recent users. `/api/overview` is polled every 10 s.
- Request form: feed, duration, category, source, ticket, reason, a textarea of indicators. Pasted text is tokenized and de-fanged (`[.]`, `(.)`, `[dot]`, `[:]`).
- Live results list under the textarea: accepted, rejected with the reason, duplicates.
- Never-block policy panel: every protected entry as a chip, grouped. Chips exempt for the selected feed are green (`chip--exempt`). **A chip glows red (`chip--hit`) while an entered indicator is refused because of it**: `validate()` returns `match` (the policy entry's `cidr`) on a `protected` failure and `runValidation()` toggles the class.
- IOC viewer dialog: one tab per feed, editable table, filter, CSV download, Save sends one `edit` request.
- Feed aggregator and BGP ASN dialogs: add, refresh, remove; both post to `/api/sources`.
- Policy editor dialog, opened from the header policy pill (which reads **Edit policy v*N*** on hover for those who may edit) or the policy card: tabbed tables edited in place like the IOC viewer, no JSON or markup shown to the user; Save posts the whole policy with `base_version`.
- Purge stale: runs expiry now. Light/dark theme follows the system, with a toggle remembered in `localStorage`.

When you change the page, change it in all three repositories unless the change is edition-specific. `validate.js` and `tests/vectors.json` logic must stay identical across editions (the vectors differ only in which placeholder organization ranges they use).

## Placeholders, and what must never be committed

These repositories are public and were prepared for sharing. They contain no real organization names, tenant or subscription IDs, storage account names, host names, people, or address ranges, and they must stay that way.

- Placeholder naming scheme for Azure resources: `edl-console-rg` (resource group), `edl-console-nsp` (network security perimeter), `edl-console-nsp-profile`, `edl-console-identity`, `<SUBSCRIPTION_ID>`, `YOUR-ORG/edl-console`.
- Organization ranges in `app/policy.json` are placeholders: the documentation ranges `198.51.100.0/24` and `203.0.113.0/24`. The tests use these addresses.
- Never commit a data folder, a ledger, an audit record, a feed with real indicators, a token, a certificate or a key. If the owner gives you real values to test with, keep them out of the repository.
- Commits are authored as `hdoublearp` with that account's GitHub noreply address. Do not put a personal or work email in history.
- License: MIT, copyright `hdoublearp`.

## How to work here

- Run the tests before and after every change (commands below). Add a test for anything you add.
- Prefer verifying in a real browser over reasoning about the page. Say plainly what you could not verify.
- Keep the README accurate in the same change. The READMEs are written for someone setting the console up cold: plain sentences, exact commands, no internal shorthand.
- Do not add dependencies or a build step to the page.
- Commit and push only when the owner asks.

## This edition: Azure Function App

### Layout

| Path | Contents |
|---|---|
| `app/function_app.py` | Azure Functions entry point: one HTTP function for the page and API, one timer (minute 7 of every hour) for expiry, one timer (every 5 minutes) that calls `api.run_refresh()`. |
| `app/edl/core.py` | Validation, feed blobs, ledger, expiry. Storage classes: `AzureStore` (managed identity) and `LocalStore` (tests and the dev server). |
| `app/edl/sources.py` | Feed aggregator and ASN feeds: fetch, parse, screen against the never-block list, write `<name>.txt` / `as<number>.txt`, `run_due()`. |
| `app/edl/live.py`, `app/edl/metrics.py` | In-memory request list and seen users; stored feed entry counts and the overview figures. |
| `app/edl/policy_edit.py` | Checks, saves and versions the policy. |
| `app/edl/api.py` | `handle(method, path, headers, body, client)`: sign-in header parsing, authorization, routes, audit. Independent of the hosting framework. |
| `app/policy.json`, `app/access.json` | Never-block policy; which app roles (or named users) may view, use each feed, purge, manage imported and ASN feeds (`sources`) and edit the policy (`policy`). |
| `app/web/` | The page. |
| `deploy.sh` | Deployment, first time or on top of an existing one (`--update`). Asks for every name, or takes them from `.deploy.env` or the last deployment; creates or reuses the resource group, app registration and resources; deploys the code; assigns the first admin. |
| `infra/main.bicep` | The Azure resources. `infra/feed-storage.bicep` is a module it calls only when asked to create the feed storage account and/or its perimeter. `infra/app-roles.json` holds the two app roles, `EDL.Operator` and `EDL.Admin`. |
| `dev_server.py` | Local test server on `http://localhost:8766` with a fixed test user (`EDL.Admin`, override with `EDL_DEV_ROLES`; treated as a storage owner, override with `EDL_DEV_STORAGE_OWNER=0`), `.dev-store/` in place of blob storage, and a thread that calls `api.run_refresh()` every 20 seconds in place of the timer. Not used in Azure. |
| `tests/` | `test_edl.py`, `test_sources.py`, `test_console.py`, `test_validate.js`, `vectors.json`. |

### How it works

- **Sign-in** is done by App Service Authentication in front of the Function App, with a Microsoft Entra app registration. The code reads the `X-MS-CLIENT-PRINCIPAL` header and accepts it only if the tenant and audience match `EDL_TENANT_ID` and `EDL_AUTH_CLIENT_ID`. It fails closed. Never turn platform authentication off; the code trusts that header.
- **No client secret.** The app registration trusts the Function App's user-assigned managed identity through a federated credential.
- **Authorization** is by app role, in `access.json`. A feed or action missing from the file admits nobody. A line may also list sign-in names under `users`.
- **Storage** is reached with the user-assigned managed identity, which has Storage Blob Data Contributor on the feed container and the ledger container only. Shared-key access is not used anywhere.
- **Audit.** Besides the ledger there is one immutable record per request under `audit/<year>/<month>/<request id>.json` in the ledger container, including refused and failed requests. The **Request log** button shows the latest 50. Object IDs are stored but not shown.
- **Cross-site protection.** State-changing calls need the `X-EDL-Console: 1` header, a JSON content type, and an `Origin` that matches the host.
- **Network path to storage.** The Function App is in the storage account's region, where address rules do not apply, so the template adds a perimeter rule that admits callers presenting a managed identity from the subscription. That rule is subscription-wide at the network layer; the role assignment is what actually limits access.
- **Overview, aggregator, ASN feeds and policy editor** are the same modules as the local edition (`sources.py`, `live.py`, `metrics.py`, `policy_edit.py`), kept as close to it as possible. What differs here:
  - **Where things are stored.** Imported and ASN feeds are blobs in the *feed* container beside the four built-in feeds. `sources/sources.json`, `metrics/feeds.json`, `policy/policy.json` and `policy/history/<n>.json` are in the *ledger* container. The modules ask `core` for `SOURCE_DIRS`, `POLICY_DIR` and `METRICS_DIR`; `core.__getattr__` answers from the environment at the time of use, so tests can change containers.
  - **Saved policy.** `Policy.load()` prefers `policy/policy.json` in the ledger container over the packaged `app/policy.json`, and caches it per instance for `POLICY_CACHE_SECONDS` (15). `save_policy` calls `Policy.forget()` on the instance that saved; other instances catch up within 15 seconds. With `EDL_LOCAL_DIR` there is no cache.
  - **No background thread.** The 5-minute timer calls `api.run_refresh()` (`sources.run_due()` then `metrics.sample()`). Adding or refreshing an import fetches inside the request so the user sees the result; an ASN feed is created empty and built by the timer, because a build downloads about 45 MB of registry files (to `core.cache_dir()`, the instance's temporary disk). `host.json` sets `functionTimeout` to 10 minutes for that.
  - **ASN rebuild time** is in the process's time zone, which is UTC on Azure. `sources_view` sends `clock` and the page prints it; do not hard-code "UTC" or "local time" in the page.
  - **Live requests and sessions are per instance and in memory** (`live.py`). They are a sample, lost on restart or scale-in. The caller's address is taken from `X-Forwarded-For` (first entry, port removed), which App Service sets. A "session" is a signed-in user seen in the last 15 minutes; `sessions_view` says so. Keep the page text and README honest about this.
  - **Feed fetches are not visible.** Firewalls read blobs from storage, not from the app, so `server_view` sends `fetch_stats: false` and the page hides the fetch columns. `feed_base` is the blob URL prefix used for "copy address". `GET /feeds/<file>` exists for viewing a feed while signed in, not for firewalls.
  - **Who may do what.** `sources` (as shipped: both roles) is a key in `access.json`, checked in `api.change_sources`. **Saving the policy is not in `access.json`:** `api.can_edit_policy` allows it only for a signed-in user who holds the built-in Azure role Owner (`8e3af657-...`) on the feed storage account, at the account or inherited from above. `api.is_storage_owner` asks Azure Resource Manager (`roleAssignments?$filter=assignedTo('<oid>')` at `EDL_STORAGE_RESOURCE_ID`) with the managed identity, which holds Reader on the account for it. Keep these properties: Storage Blob Data Owner and other roles do not count; a scope below the account does not count; any failure (no setting, no object ID, Azure unreachable) means nobody may save; answers are cached per object ID for 120 seconds and failures are not cached; the object ID comes only from the platform's principal header; `EDL_DEV_STORAGE_OWNER` is honoured only when `EDL_LOCAL_DIR` is set. Tests replace `api.arm_get`. There is no local administrator, SAML or sign-in page here. Both kinds of change write an audit record.
  - **Fetch restrictions.** `sources.check_destination` refuses loopback and link-local addresses, including after redirects; `EDL_SOURCES_ALLOW_LOCAL=1` lifts that and is set only by `dev_server.py` and the tests.
- **Who can open the console** is limited by Function App access restrictions (`allowedSourceCidrs`), which also apply to code deployment.

### Deployment (`deploy.sh` and the templates)

Two supported shapes, and both must keep working:

- **From nothing:** `deploy.sh` with its defaults. `main.bicep` gets `createFeedStorage=true` and `createPerimeter=true` and calls `feed-storage.bicep`, which creates the storage account (shared keys off, TLS 1.2, 7-day soft delete), the feed and ledger containers, the perimeter, its profile, an `AllowFeedReaders` inbound rule and the association (Enforced by default).
- **Into an existing setup:** both flags false (the template defaults). `main.bicep` refers to the storage account, containers and perimeter with `existing` and only adds role assignments and the `AllowEdlConsoleIdentity` rule. Never change the defaults of those two flags: someone re-running the plain `az deployment group create` from the manual steps must not have a storage account created under them.

How `deploy.sh` is built, and what to preserve:

- Plain `bash` that runs on macOS's bash 3.2: no associative arrays, no `${var,,}`, no `mapfile`. Only `az` and `zip` are required.
- Every question goes through `ask` or `ask_yes`, has a default, a validator and an `EDL_...` variable. Answers are saved to `.deploy.env` and become the defaults next time. Add a new question the same way, add its variable to the save list, and document it in the README table.
- Template parameters are written to `.deploy.parameters.json` and passed as a file, so lists and empty strings arrive intact. If you add a template parameter the script should set, add it there.
- `--dry-run` must never call `az`. It prints each command through `run`. Keep new steps behind `run` or an explicit dry-run branch.
- It is idempotent and must stay safe on top of an existing deployment: it skips creating a resource group that exists, reuses the app registration (the previous deployment's `authClientId` first, then by display name) and keeps its redirect addresses, skips an existing federated credential, and does not re-assign a role you hold.
- **A storage account or perimeter the script did not create is never reconfigured.** After the questions, the script checks what exists; `createFeedStorage`/`createPerimeter` are sent as true only when the resource is missing or the previous `edl-console` deployment created that same name (`load_from_deployment` reads its parameters). Otherwise they are forced to false whatever the saved answer says, and only a missing container is added. Do not weaken this: re-applying the module to someone's own account would change its network and anonymous-access settings.
- `--update` asks nothing (`ask`/`ask_yes` return the saved, looked-up or default value and stop if a required one is unknown), implies `--yes`, and defaults "give yourself EDL.Admin" to no. `--resource-group` names the deployment when there is no `.deploy.env`.
- The script reports whether the signed-in user holds Owner on the storage account and prints the command to grant it. It must never grant it.
- Only when it has just created the storage account, the script uploads the four empty feed blobs as the signed-in user so the feed URLs answer at once (shared keys are off, so it grants that user Storage Blob Data Contributor on the feed container, uploads with a few retries, then removes the grant unless the user already had it). This is a convenience: the console creates missing blobs itself (rule 7), so a failure here is reported and ignored, and the step is skipped when the account already existed.
- **Anonymous read of the feed container is deliberate.** A firewall cannot authenticate to Entra ID and shared keys are off, so there is no SAS; the feed blobs are read by URL and the perimeter is what restricts who can reach them. The ledger container is never public. The script refuses anonymous read without a perimeter unless the user confirms.
- `.deploy.env`, `.deploy.parameters.json` and `app.zip` are ignored by git. They hold names, not secrets, but they are the owner's real names: never commit them.

### Edition-specific rules

- Anything under `app/` is deployed as a zip; `access.json` changes need a redeploy. `policy.json` in the package is only the starting policy: once one is saved from the editor, the package's copy supplies nothing but the list of feeds.
- The editor cannot add or remove feeds; `policy_edit.check` enforces that.
- The managed identity's Storage Blob Data Contributor role on both containers already covers the new blobs and their deletion; no template change was needed for these features.
- Keep `api.handle()` free of Azure imports so the dev server and the tests can drive it.
- The Bicep template does not create a Log Analytics workspace (some subscriptions block that); Application Insights is only wired up when `logWorkspaceId` is passed.
- Organization ranges in `policy.json` are the documentation ranges `198.51.100.0/24` and `203.0.113.0/24`, labelled as examples.

### Tests and local run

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

```bash
python3 dev_server.py
```

`test_edl.py` drives `api.handle()` with forged sign-in headers against a temporary directory and prints one expected traceback before `py: all passed`. `test_sources.py` and `test_console.py` serve their own lists and registry files from a local port and fetch nothing from the internet. Where `node` is missing, the JavaScript vectors can be run on macOS with `osascript -l JavaScript`.

### What has and has not been verified

- Verified: both test suites; the page against the dev server in a browser; the Function App entry point loads; `infra/main.bicep` compiles.
- `deploy.sh`: syntax-checked, dry-run through every answer path under bash 3.2, and its parameters file checked against the compiled template. First-time, `--update` (with and without `.deploy.env`) and bring-your-own-storage runs were exercised against a stand-in `az` that changes nothing; none against real Azure.
- Owner-only policy saves and blob creation: covered by `tests/test_console.py` and `tests/test_edl.py` with a stand-in for Azure Resource Manager. The real lookup as the managed identity is untested. `infra/feed-storage.bicep` compiles (the only warnings are about `location` on perimeter child resources, which the API does take).
- Overview, aggregator, ASN feeds, policy editor: the three Python suites pass; checked in a browser against the dev server (import of a list, an ASN feed built from the real registry files, overview and live list, view switching, saving policy version 2 and seeing it enforced by page and server). Not exercised in Azure: the 5-minute timer, `AzureStore.delete` and `.modified`, `X-Forwarded-For` as App Service sends it, outbound fetches from the app, and behaviour across several instances.
- **Nothing has been deployed.** `deploy.sh` has never run against a subscription; the perimeter association, the `Enforced` mode with anonymous blob read, and the blob seeding are the parts most likely to need adjustment on first real use. The sign-in flow with the federated credential, the perimeter rule admitting the Function App, code deployment to Flex Consumption, and the access restrictions are untested until someone runs the README's setup steps. Treat the README's "Verification status" section as the source of truth and update it when that changes.

## Ideas that were considered and left out

Do not add these unprompted; ask first.

- Per-user accounts or role management inside the local edition (it has one administrator plus SAML operators by design).
- Restricting SAML sign-in by group or attribute inside the console (assignment at the identity provider does this).
- A password on the local feed listener (firewalls can use one, but it was not asked for).
- Creating a Log Analytics workspace from the templates (some subscriptions block it; an existing one can be passed in). The Azure edition's `deploy.sh` does create the feed storage account and perimeter; the Pages edition's guide still assumes existing ones.
