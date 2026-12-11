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
4. **Feeds.** `temp` (expires), `perm` (never expires, needs a confirmation tick in the page), `isolation` (expires; has two `targets`, inbound and outbound, each its own file; the request must tick at least one). Isolation `exempt`s the organization's own ranges so internal hosts can be listed there and nowhere else. Exemption is by exact match of a protected entry's CIDR, not by containment.
5. **The ledger** (`edl-ledger.json`) records every entry: who, when, reason, expiry, originating request and, for Isolation, directions. Expiry is driven by the ledger, never by parsing the feed file.
6. **Hand-added lines are respected.** A line someone put in a feed file by hand has no ledger record: it shows as `manual` in the viewer, is never removed by expiry, and can be removed in the viewer even if it is a protected address. Giving it a reason in the viewer adopts it with no expiry.
7. **Feed files that must already exist are never created by a request** (Temporary and Permanent in the cloud editions), so a mistyped name fails instead of writing to a file the firewall never reads. Isolation target files are created on first use.
8. **Writes are read-modify-write guarded by a version check** (blob ETag or file hash) and retried, so concurrent requests never lose entries.
9. **Request bodies are untrusted input.** They are parsed as JSON and validated field by field; they are never interpolated into a shell or a path.
10. **The page has a strict Content-Security-Policy**: no inline scripts or styles, same-origin connections only. New UI must work inside it (no inline `style=`, no inline handlers, build DOM with `textContent`, never `innerHTML` with data).
11. **Removing an entry is always allowed; adding one is always validated.** Viewer removals skip the never-block check; viewer additions do not. Rows cannot be added to Isolation from the viewer because they would have no direction.

## The page

`index.html`, `app.js`, `app.css`, `theme.js`, `validate.js`. No framework, no build step, no dependencies.

- Request form: feed, duration, category, source, ticket, reason, a textarea of indicators. Pasted text is tokenized and de-fanged (`[.]`, `(.)`, `[dot]`, `[:]`).
- Live results list under the textarea: accepted, rejected with the reason, duplicates.
- Never-block policy panel: every protected entry as a chip, grouped. Chips exempt for the selected feed are green (`chip--exempt`). **A chip glows red (`chip--hit`) while an entered indicator is refused because of it**: `validate()` returns `match` (the policy entry's `cidr`) on a `protected` failure and `runValidation()` toggles the class.
- IOC viewer dialog: one tab per feed, editable table, filter, CSV download, Save sends one `edit` request.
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
| `app/function_app.py` | Azure Functions entry point: one HTTP function for the page and API, one timer (minute 7 of every hour) for expiry. |
| `app/edl/core.py` | Validation, feed blobs, ledger, expiry. Storage classes: `AzureStore` (managed identity) and `LocalStore` (tests and the dev server). |
| `app/edl/api.py` | `handle(method, path, headers, body)`: sign-in header parsing, authorization, routes, audit. Independent of the hosting framework. |
| `app/policy.json`, `app/access.json` | Never-block policy; which app roles (or named users) may view, use each feed, and purge. |
| `app/web/` | The page. |
| `infra/main.bicep` | Every Azure resource. `infra/app-roles.json` holds the two app roles, `EDL.Operator` and `EDL.Admin`. |
| `dev_server.py` | Local test server on `http://localhost:8766` with a fixed test user and `.dev-store/` in place of blob storage. Not used in Azure. |
| `tests/` | `test_edl.py`, `test_validate.js`, `vectors.json`. |

### How it works

- **Sign-in** is done by App Service Authentication in front of the Function App, with a Microsoft Entra app registration. The code reads the `X-MS-CLIENT-PRINCIPAL` header and accepts it only if the tenant and audience match `EDL_TENANT_ID` and `EDL_AUTH_CLIENT_ID`. It fails closed. Never turn platform authentication off; the code trusts that header.
- **No client secret.** The app registration trusts the Function App's user-assigned managed identity through a federated credential.
- **Authorization** is by app role, in `access.json`. A feed or action missing from the file admits nobody. A line may also list sign-in names under `users`.
- **Storage** is reached with the user-assigned managed identity, which has Storage Blob Data Contributor on the feed container and the ledger container only. Shared-key access is not used anywhere.
- **Audit.** Besides the ledger there is one immutable record per request under `audit/<year>/<month>/<request id>.json` in the ledger container, including refused and failed requests. The **Request log** button shows the latest 50. Object IDs are stored but not shown.
- **Cross-site protection.** State-changing calls need the `X-EDL-Console: 1` header, a JSON content type, and an `Origin` that matches the host.
- **Network path to storage.** The Function App is in the storage account's region, where address rules do not apply, so the template adds a perimeter rule that admits callers presenting a managed identity from the subscription. That rule is subscription-wide at the network layer; the role assignment is what actually limits access.
- **Who can open the console** is limited by Function App access restrictions (`allowedSourceCidrs`), which also apply to code deployment.

### Edition-specific rules

- Anything under `app/` is deployed as a zip; `policy.json` and `access.json` changes need a redeploy.
- Keep `api.handle()` free of Azure imports so the dev server and the tests can drive it.
- The Bicep template does not create a Log Analytics workspace (some subscriptions block that); Application Insights is only wired up when `logWorkspaceId` is passed.
- Organization ranges in `policy.json` are the documentation ranges `198.51.100.0/24` and `203.0.113.0/24`, labelled as examples.

### Tests and local run

```bash
python3 tests/test_edl.py
```

```bash
node tests/test_validate.js
```

```bash
python3 dev_server.py
```

`test_edl.py` drives `api.handle()` with forged sign-in headers against a temporary directory and prints one expected traceback before `py: all passed`.

### What has and has not been verified

- Verified: both test suites; the page against the dev server in a browser; the Function App entry point loads; `infra/main.bicep` compiles.
- **Nothing has been deployed.** The sign-in flow with the federated credential, the perimeter rule admitting the Function App, code deployment to Flex Consumption, and the access restrictions are untested until someone runs the README's setup steps. Treat the README's "Verification status" section as the source of truth and update it when that changes.

## Ideas that were considered and left out

Do not add these unprompted; ask first.

- Per-user accounts or role management inside the local edition (it has one administrator plus SAML operators by design).
- Restricting SAML sign-in by group or attribute inside the console (assignment at the identity provider does this).
- A password on the local feed listener (firewalls can use one, but it was not asked for).
- Creating Azure storage, perimeters or Log Analytics workspaces from the templates and guides (they assume existing ones).
