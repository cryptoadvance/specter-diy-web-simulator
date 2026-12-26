# Browser simulator and PR preview service

The browser simulator runs the actual Specter DIY `src/` application under
MicroPython compiled to WebAssembly with Emscripten 3.1.74. This repository
provides the browser shell, simulated peripherals, build scripts, and tests; it
does not contain a second wallet implementation.

```text
specter-diy PR event
  └─ short trusted dispatcher ── workflow_dispatch + exact PR metadata ──┐
                                                                         ▼
                                                     specter-diy-web-simulator
                                                       ├─ validate live PR
                                                       ├─ untrusted runner: firmware + WASM/data + tests
                                                       ├─ fresh restricted runner: base C/tooling + PR src modules → JS glue
                                                       ├─ GitHub App reports firmware status on exact source SHA
                                                       ├─ finalizer: validate and combine artifacts
                                                       ├─ publish immutable Pages preview + trusted state
                                                       └─ machine user updates one marked PR comment
```

The official preview URL for a PR includes its full source commit SHA, for
example `https://cryptoadvance.github.io/specter-diy-web-simulator/pr/45/<sha>-<run-id>-<attempt>/`.
A paired fork uses the matching owner, for example
`https://alice.github.io/specter-diy-web-simulator/pr/12/<sha>-<run-id>-<attempt>/`.

**Experimental development build. Never enter a real seed phrase or use real
funds.** The firmware and browser build are not official releases. A preview
executes code from an untrusted PR in the visitor's browser.

## Manual build

For a one-command build and local server, see
[Run it locally](../README.md#run-it-locally): `run-local.sh` on Linux, Docker
on Windows and macOS. The steps below are the manual equivalent.

Choose both a source repository and its exact full commit SHA. For a contributor
PR, use the contributor's source repository and the PR head SHA; the base
repository still determines which paired Web Simulator receives CI requests.

```sh
git clone https://github.com/bob/specter-diy.git
git -C specter-diy checkout --detach <40-character-source-sha>
git clone https://github.com/cryptoadvance/specter-diy-web-simulator.git
```

Install the native packages used by Specter, Nix, Python 3.11, Node.js 22, Go
1.22, and Emscripten 3.1.74. CI checks out the emsdk installer at the immutable
commit in `.preview-config/emsdk-commit`, then installs Emscripten 3.1.74 from
that pinned installer. From Linux or WSL:

```sh
sudo apt-get install build-essential libffi-dev libgmp-dev libreadline-dev \
  libsdl2-dev pkg-config python3
nix develop -c make disco
```

Build the browser simulator from the same checked-out Specter SHA:

```sh
SPECTER_SRC="$PWD/specter-diy" \
SPECTER_SOURCE_REPOSITORY="bob/specter-diy" \
SIMULATOR_REPOSITORY="cryptoadvance/specter-diy-web-simulator" \
SIMULATOR_COMMIT="$(git -C specter-diy-web-simulator rev-parse HEAD)" \
bash specter-diy-web-simulator/web/browser/build-browser.sh
```

The firmware is written to `specter-diy/bin/`. The browser files are written
under `specter-diy-web-simulator/web/builds/<owner>/<repo>/<source-sha>/` and
the current-build pointer is `web/browser/current.json`. The browser manifest
records the source repository/SHA, simulator repository/SHA, toolchain, and
SHA256 and size for each generated file.

Provenance defaults when the environment variables are not set:

| Value | Default |
| --- | --- |
| Source repository | `SPECTER_SOURCE_REPOSITORY`, else `GITHUB_REPOSITORY`, else the `origin` remote of `SPECTER_SRC` |
| Source commit | `HEAD` of `SPECTER_SRC` |
| Simulator repository | `SIMULATOR_REPOSITORY`, else the `origin` remote of this repository's checkout |
| Simulator commit | `SIMULATOR_COMMIT`, else `HEAD` of this repository's checkout |

Set `SPECTER_SOURCE_REPOSITORY=owner/repo`, `SIMULATOR_REPOSITORY=owner/repo`,
and `SIMULATOR_COMMIT=<full-sha>` when the checkouts have no GitHub `origin`
remote, or when building source and tooling from different repositories. The
simulator values are never taken from the firmware checkout. If the checkout has
uncommitted changes, the recorded commit does not describe them; `run-local.sh`
prints a warning in that case, the manifest does not record it.

Run the firmware and browser tests used by CI:

```sh
python3 -m pip install -r specter-diy/requirements.txt \
  -r specter-diy/test/integration/requirements.txt
python3 specter-diy/test/run_native_tests.py
make -C specter-diy test
npm ci --prefix specter-diy-web-simulator/web
npx --prefix specter-diy-web-simulator/web playwright install chromium
```

Start the static site from the Web Simulator repository and run the browser
checks from another terminal:

```sh
cd specter-diy-web-simulator/web
python3 -m http.server 8765
```

```sh
cd specter-diy-web-simulator/web
CI=true npm run test:browser
npm run test:provenance
node tests/test-network-policy.mjs
python3 tests/test-usb-vcp.py
```

For Virtual Host compatibility, use the exact commit in
`.preview-config/virtual-host-commit`, then run its Go tests and the browser USB
transport test:

```sh
git clone https://github.com/cryptoadvance/specter-virtual-host.git
git -C specter-virtual-host checkout --detach \
  "$(cat specter-diy-web-simulator/.preview-config/virtual-host-commit)"
(cd specter-virtual-host && go test ./...)
(cd specter-virtual-host && go run . --site http://127.0.0.1:8765 --no-open)
```

In another terminal, run `node tests/test-usb-transport.mjs` from the Web
Simulator `web/` directory. The required CI checkouts use the immutable
revision recorded in `.preview-config/virtual-host-commit`; they never use the
moving `main` branch. To update the pin, review a specific Virtual Host commit,
change both the pin file and the workflow's checkout SHA, then run the full
USB VCP and USB transport checks.

### Troubleshooting

| Message or symptom | Cause and fix |
| --- | --- |
| `Emscripten 3.1.74 is required` | `emcc` is not on `PATH`. Run `source /path/to/emsdk/emsdk_env.sh` in the same shell, or set `EMSDK_ENV` to that file. |
| `Expected Emscripten 3.1.74` | Another version is active. Run `emsdk install 3.1.74 && emsdk activate 3.1.74`, then source `emsdk_env.sh` again. |
| `SPECTER_SRC=... is not a Specter-DIY checkout` | `SPECTER_SRC` must point to a clone of `cryptoadvance/specter-diy`. Without it the script looks at this repository. |
| `Invalid source repository` | The firmware checkout has no GitHub `origin` remote. Set `SPECTER_SOURCE_REPOSITORY=owner/repo`. |
| `Cannot determine simulator repository/commit` | This checkout is not a git clone with an `origin` remote. Set `SIMULATOR_REPOSITORY` and `SIMULATOR_COMMIT`. |
| Missing files or errors under `f469-disco/micropython` or `usermods` | The firmware was cloned without submodules. Run `git -C /path/to/specter-diy submodule update --init --recursive` (the build script also runs this). |
| Compilation errors after switching firmware commits | Patches from a previous build may remain in the checkout. Use a fresh clone of `specter-diy`. |
| The page shows no simulator or a failed load | Build first, then serve over HTTP (`python3 -m http.server 8765 --directory web`). The page needs `web/browser/current.json` and the files in `web/builds/`. |
| `Missing: ...` from `run-local.sh` | Install the packages it lists with the `apt-get` command it prints. |
| `... is not a git clone` | The simulator was downloaded as a ZIP. Use `git clone` instead. |
| `Cannot tell the GitHub owner/repo of this clone` | The clone's `origin` is not on GitHub (a mirror or local path). Run `SIMULATOR_REPOSITORY=owner/repo ./run-local.sh`. |
| `destination path 'specter-diy-web-simulator' already exists` | An earlier clone is in the current folder. Remove it (`rm -rf specter-diy-web-simulator`) or `cd` into it and run `./run-local.sh`. |
| Strange build errors after an interrupted run | Delete `.browser-work/` and run `./run-local.sh` again. |
| `ports are not available` / `bind: Only one usage of each socket address` (Docker) | Port 8765 is in use. Map another host port: `docker run --rm -p 127.0.0.1:9000:8765 specter-sim`, then open `http://localhost:9000/`. |
| `docker build` fails with `\r` or "No such file or directory" for a script | Line endings were converted on checkout. The repository's `.gitattributes` prevents this for fresh clones; re-clone or run `git add --renormalize .`. |
| `Address already in use` | Another process uses port 8765. Pick another port in the `http.server` command and URL. |

## Set up paired forks

Fork **both** repositories under the same GitHub account or organization:

1. Fork `cryptoadvance/specter-diy`.
2. Fork `cryptoadvance/specter-diy-web-simulator` under the same owner.
3. Enable GitHub Actions in both forks.
4. In the Web Simulator fork, set **Settings → Pages → Build and deployment →
   Source: GitHub Actions**.
5. Create a fine-grained personal access token. Choose the same resource owner,
   grant repository access to **only** `<owner>/specter-diy-web-simulator`, and
   grant **Actions: Read and write**. It does not need Contents, Administration,
   Issues, or Pull requests permissions.
6. Save the token in the Specter DIY fork as the Actions secret
   `WEB_SIMULATOR_DISPATCH_TOKEN`.

The default pairing is `${github.repository_owner}/specter-diy-web-simulator`.
If the paired service uses another repository name, set the Actions variable
`WEB_SIMULATOR_REPOSITORY` in the Specter DIY repository to `owner/repository`.
The PR source repository can still be a contributor fork; the paired service is
selected from the PR's base repository owner.

An organization that prefers GitHub Apps can replace the fine-grained PAT with
an installation token limited to the same single Web Simulator repository and
the ability to dispatch Actions workflows. A custom GitHub App is not required
for the basic setup.

## Request validation and lifecycle

Specter DIY's native `CI` workflow is the approval gate. When a PR
CI run starts (`workflow_run: in_progress`), the trusted dispatcher validates
the exact CI run and current PR head SHA, then sends the same validated
`workflow_dispatch` request as before. First-time contributors may be blocked
by GitHub's `action_required` status. A trusted `pull_request_target`
dispatcher asks this repository's `approval.yml` to verify the blocked CI
run, then posts the direct approval link via the same machine-user comment.
It does not execute or check out PR code. Once CI is approved, the full
firmware + WebAssembly build starts automatically. Closing the PR dispatches
`action=delete` for preview and artifact cleanup.

At most one firmware/browser build and one trusted-runtime build run at a time
across all PRs. GitHub's bounded concurrency queues can reject excess work;
maintainers may retry a preview. Queued requests are revalidated when each job
starts, and drafts cannot start or publish builds. Converting an existing PR to
draft does not remove an already published preview; closing it requests cleanup.

Maintainers may also post exactly `/build` (or `/Build`) on an open PR to
start a new full build from its current head SHA, even after native CI expired;
the dispatcher confirms the comment author has current write permission.
The `Actions → Browser simulator preview → Run workflow` control accepts a PR
number as an alternative. Manual builds do not retroactively change GitHub's
native CI result. The trusted dispatcher has only metadata-read and limited
Web Simulator dispatch rights, while PR-controlled code always runs without
secrets or write access. A dispatched build does not wait on the Specter side.

The early approval notice and final result use the **same** marked bot comment,
updated in place and deduplicated. The approval notice is written only when the
live PR and an actual blocked native CI run match the exact source SHA.
Repository or organization Actions policy must allow the trusted
`pull_request_target` and `workflow_run` events for this to work.

The Web Simulator validates the paired base repository and compares the request
to the live GitHub PR before building. Build requests must match an open PR's
base, head repository, branch, number, and exact SHA. The source checkout is by
SHA, including submodules. The trusted finalizer validates the exact request,
run identity, monotonic state, and live PR again before it reports the result.

The trusted simulator approval reporter or finalizer writes a **single normal PR comment** through a
dedicated, non-collaborator **machine-user account** (for example,
`specter-preview-bot`). The bot must have **only read access** to
`cryptoadvance/specter-diy`: do not add it as a repository collaborator or
organization member with write, triage, or admin permissions. It is a regular
GitHub user, not a GitHub App; therefore GitHub does not display a Bot badge.
Its profile should clearly identify the account as automated.

The finalizer confirms the PAT belongs to the configured GitHub user through
`GET /user`, then revalidates the exact live PR and trusted published state.
It creates a marked comment only if none exists; otherwise it **PATCHes the
existing comment in place**, preserving its ID and avoiding duplicate timeline
entries/notifications. The comment includes the compact `Specter PR Build`
status, collapsed build provenance, browser simulator and matching firmware
links, and a prominent experimental-build safety warning. The reporter only
updates/deletes comments that BOTH belong to the expected bot user AND contain
`<!-- specter-web-simulator-preview -->`. Additional older matching comments
are cleaned up, but other users' comments are not touched. Closing a PR removes
only its own marked comments. Pages capacity eviction updates the existing
comment without linking to a removed preview.

Configure these settings on the **real Web Simulator repository**, not on
Specter DIY and not in the bot's personal account:

- Repository secret `SPECTER_PREVIEW_BOT_TOKEN`: a **production** Personal
  Access Token (classic) created by the dedicated machine user, with only
  `public_repo` scope and a limited expiration. Rotate/revoke this credential
  promptly if exposed. **Do not reuse the fork test PAT.**
- Repository variable `SPECTER_PREVIEW_BOT_LOGIN`: the machine user's exact
  GitHub login, without `@`.

A classic PAT's `public_repo` scope is wider than PR comments, but it never
grants repository permissions beyond the machine user's own. Because this user
has no write access to Specter DIY, it cannot edit third-party PR descriptions
or other users' comments. It may still perform ordinary GitHub public-user
actions (such as opening its own issues). The bot token must be kept ONLY in trusted approval/reporting jobs and
the trusted finalizer; untrusted build, verification, and dispatch jobs must
never receive it. Keep `WEB_SIMULATOR_DISPATCH_TOKEN` separately in the
Specter DIY repository: it only dispatches the Web Simulator workflow.

### Required firmware status for Specter DIY

After this workflow change is merged into the production Web Simulator, its
trusted status jobs can report the firmware result to the exact Specter PR head
commit as the commit status `specter/firmware-build`. It is `pending` before
the untrusted build starts. The firmware status confirms that the native tests
and firmware builds completed successfully for the validated PR commit. The
build job checks the expected checkout SHA, verifies that the generated `.bin`
and `.hex` artifacts are present and non-empty, and records their SHA-256
hashes. These hashes identify the generated artifacts but do not constitute
independent build verification or a firmware security attestation. The status
fails if those steps do not complete. Browser runtime tests and Pages publishing
remain part of the preview result/comment; they do not change this firmware-only
status. The status API receives the validated 40-character PR head SHA, never a
branch name or a synthetic merge SHA.

Set up a dedicated GitHub App for this one status integration:

1. An owner of the `cryptoadvance` organization creates an organization-owned
   GitHub App named **Specter Firmware Status**. No webhook URL or subscribed
   events are needed; disable the webhook.
2. Under **Repository permissions**, grant only **Commit statuses: Read and
   write**. Leave organization and account permissions unset, and keep the
   default read-only Metadata permission. The workflow mints a short-lived
   installation token restricted again to `cryptoadvance/specter-diy` and
   `statuses: write`.
3. Install the App on the `cryptoadvance` organization and select **Only select
   repositories → specter-diy**. Do not install it on the Web Simulator or on
   contributor forks.
4. Generate an App private key. In the production Web Simulator repository,
   create **Settings → Environments → New environment** named
   `firmware-status`. Set deployment branches and tags to **Selected branches
   and tags**, with only the Web Simulator default branch (`main`) allowed. Do
   not add required reviewers, so automatic status updates do not pause for
   manual approval.
   Add the private key as the environment secret
   `SPECTER_FIRMWARE_STATUS_APP_PRIVATE_KEY`. Do not save this key as a
   repository-wide secret.
5. In the production Web Simulator repository's **Settings → Secrets and
   variables → Actions → Variables**, add
   `SPECTER_FIRMWARE_STATUS_APP_CLIENT_ID` with the App's Client ID. Set
   `SPECTER_FIRMWARE_STATUS_ENABLED` to the exact value `true` only after the
   App is installed and the environment secret and branch restriction are in
   place.
6. After one production preview has reported the status, configure protection
   for `master` in `cryptoadvance/specter-diy` (**Settings → Branches**, or its
   repository ruleset). Enable **Require status checks to pass before merging**;
   add `specter/firmware-build` and choose **Specter Firmware Status** as the
   expected source App. Keep the repository's existing native CI checks
   required as well.

The branch rule belongs on Specter DIY, while the App key and variables belong
in the Web Simulator. Once required, a missing, pending, or failed status blocks
merging. If the final reporter cannot update GitHub, the missing or pending
status remains and blocks the PR. Disabling `SPECTER_FIRMWARE_STATUS_ENABLED`
stops future reports but does not erase a success already recorded for the same
SHA; a new SHA without its own successful status remains blocked. This
integration reports a commit status rather than a Check Run because the check
only needs to represent the exact-SHA firmware result.

### Auto-mode catch-up

A PR head or base can change while a `/build-auto` approval is being saved. The
`catch-up` job in `auto-mode.yml` then dispatches the preview for the new
revision, after checking that the approver still has write access to Specter
DIY. The machine user cannot query that permission, so the job uses a second,
read-only GitHub App. Do not reuse the Specter Firmware Status App: its key can
write commit statuses.

1. An owner of the `cryptoadvance` organization creates an organization-owned
   GitHub App named **Specter Permission Reader** with the webhook disabled.
   Under **Repository permissions**, grant only **Metadata: Read-only**.
2. Install the App on the `cryptoadvance` organization and select **Only select
   repositories → specter-diy**.
3. In the production Web Simulator repository, create an environment named
   `permission-reader` and allow deployments from `main` only, without required
   reviewers. Add the App's private key as the environment secret
   `SPECTER_PERMISSION_APP_PRIVATE_KEY`, not as a repository-wide secret.
4. Only then add the repository variable `SPECTER_PERMISSION_APP_CLIENT_ID`
   with the App's Client ID. It switches the catch-up on.

The job runs with `contents: read` and `actions: write` and mints a short-lived
token restricted to `cryptoadvance/specter-diy` and `metadata: read`. While the
variable is unset, the job is skipped, the `update` job shows a warning, and a
maintainer can comment `/build` to build the new revision.

### Production merge prerequisite: protect `main`

An organization administrator must configure branch protection or a repository
ruleset for `cryptoadvance/specter-diy-web-simulator` targeting `main` before
the service is deployed as the trusted preview publisher:

- Require a maintainer PR review and the `checks` CI status before merging.
- Prevent direct pushes and force pushes, and avoid broad bypass exceptions.
- Treat changes to `.github/workflows/` and `web/tools/` as security-sensitive;
  require review from maintainers who understand the preview trust boundary.
- Verify the actual branch/ruleset enforcement in GitHub Settings, not just a
  documented policy or a green status badge.

The `main` branch must be protected because its workflow code can publish
browser content and, once the machine-user token is configured, manage the
machine user's marked comments on Specter PRs. Repository Actions secrets,
variables, branch protection and organization policy require an administrator.

The trusted finalizer's `GITHUB_TOKEN` has `Actions: write` **only** in
the Web Simulator repository to delete superseded firmware artifacts. The
machine-user PAT is used separately to manage its own marked comments on
`cryptoadvance/specter-diy`. PR-controlled build jobs never receive either
privileged token.

External contributors targeting `cryptoadvance/specter-diy` are supported.
Paired Web Simulator forks can build previews separately without receiving
the **production** bot credential. Their own tests require a different
fork-scoped machine-user token and explicit fork-only repository guards.

The service uses its workflow token with `pull-requests: read` to validate the
live PR. Published PR pages receive a stricter copy of the trusted shell's
Content Security Policy: `connect-src 'self'`. This blocks external network
requests and the local Virtual Host WebSocket from PR previews. The stable
simulator keeps the local Virtual Host allowance. Browser tests exercise both
policies.

The main simulator page has an expandable **Virtual USB Connection** panel
with a link to the latest Specter Virtual Host release, setup steps, and live
local bridge status. The release link follows GitHub's latest-release redirect
instead of pinning a version or asset filename. It opens the localhost WebSocket
only when the visitor expands the panel (or explicitly enables
`?virtual-host=1`). PR previews keep the panel visible but explain that the local
connection is disabled there; their stricter CSP remains in force.

Successful PR previews use immutable build-attempt paths `/pr/<N>/<full-head-sha>-<run-id>-<attempt>/`.
Each rebuild has a distinct URL, even for the same source commit; the simulator revision remains in the verified provenance. No legacy preview adoption is needed before rollout. After a newer preview has been built successfully, the trusted publisher removes
the older browser pages for that PR, so only its latest successful preview URL
remains online. A failed or cancelled build keeps the last successful page.
The publisher retains its provenance and firmware link in
`.preview-state/pr/<N>.json` on the persistent `gh-pages` branch. Each PR has
one current firmware artifact after a successful publication, retained for up
to 90 days. After a newer preview is published and its PR report succeeds, the
finalizer deletes the replaced firmware artifacts for that PR.

Before deployment, the workflow measures the public Pages files. It does not
remove pages for other PRs during normal publishing. If the public tree exceeds
its 950 MB safety budget, it evicts previews from the least recently updated
PRs until the tree is under budget, while protecting the PR currently being
published. Evicted PR comments are updated to explain that their browser page
was removed for Pages capacity; their firmware artifact remains available. If
older PR pages cannot bring the tree under budget, publication stops instead
of deleting the current PR's new preview. Closing a PR removes every public
preview under `/pr/<N>/`, deletes the firmware artifacts recorded for the PR,
clears its success history, and leaves a minimal tombstone to reject delayed
requests. The state is excluded from public Pages output.
The firmware download ZIP is named `specter-firmware_PR-440_47e6588891f3.zip`
(PR number and the first 12 characters of its exact source commit). Inside the
ZIP, the files use the same base name with `.bin` and `.hex` extensions;
`source.json` continues to carry full-source-SHA, hashes and provenance.
On a GitHub Actions rerun (attempt 2+), only the ZIP artifact name adds
`_attempt-2` etc. This avoids collisions with an earlier artifact from the
same workflow run without overwriting the previous firmware.

The untrusted job builds firmware and WebAssembly from the exact PR head SHA.
Its browser archive contains only `micropython.wasm` and `micropython.data`;
the PR-generated `micropython.js` is checked locally during that job but is
never included in the artifact. A separate fresh runner checks out the exact
live PR base SHA, the trusted Web Simulator tooling, and only the PR's `src/`
Python modules that MicroPython freezes into the browser build. A trusted helper
copies those regular `.py` files into the base checkout, regenerates
`src/git_info.py` with the base commit's generator and the validated PR SHA, and
records a hash of the resulting frozen source tree. It does not import or run
PR Python, Makefiles, C code, or submodules. The pinned build then generates
JavaScript using the base C sources and build system with the same frozen Python
inputs as the PR WebAssembly. Runtime provenance records both the base build
source and the PR frozen-source SHA/tree hash; the finalizer verifies both
before composing the browser artifacts. Only `src/` comes from the PR head;
other Specter source and build inputs remain at the base SHA. PRs that change
browser-relevant files outside `src/` need corresponding source selection before
their previews can represent those changes accurately.

The trusted finalizer checks both artifacts, binds them to the live base/head
SHAs, then combines the generated JavaScript with the validated PR
WebAssembly/data. It checks exact file allowlists, paths, file types, hashes,
manifests, and provenance; safe extraction rejects traversal, absolute paths,
symlinks, executables, malformed archives, and unexpected files. Artifact
contents are never executed during publication. The final JavaScript and
WebAssembly are loaded by the visitor's browser as the preview.

## Security boundary and trade-off

The untrusted build job assumes the Specter PR controls all source, Makefiles,
Python, submodules, tests, generated files, and build artifacts. It has only
`contents: read`, no repository secrets, no Pages or Contents write permission,
and no `id-token: write`. PR-controlled code cannot read the dispatch token or
the Specter PR-comment token.

The trusted runtime job uses a separate fresh runner and has only `contents: read`.
It checks out the validated PR head with sparse checkout limited to `src/`; it
does not check out PR build files, Makefiles, C modules, or submodules. A helper
from the pinned Web Simulator checkout treats the Python files as build data
and copies them into the exact base checkout before invoking the base's trusted
metadata generator and the pinned browser build. It executes no PR-controlled
build script. Provenance binds the generated
JavaScript to both the base build source and the PR frozen-source tree. The
finalizer alone receives `contents: write`, `pages: write`, and `id-token: write`,
plus read access to the workflow artifacts and PR metadata. It parses both
artifacts as files and publishes only the allowlisted WASM/data and compatible
generated JavaScript with the default-branch shell. It does not run scripts,
Python, or JavaScript from an artifact. The `gh-pages` branch is the persistent
complete tree; GitHub Pages deploys it from a Pages artifact created by the
trusted finalizer.

This makes the Web Simulator default branch a stronger trust root: a malicious
change merged there could publish deceptive previews, serve malicious browser
code, or misuse the machine-user token held by the trusted finalizer. The
machine user has no Specter repository write access, and GitHub enforces
ownership on edits/deletes to existing comments. The PAT can still perform
ordinary public-user actions; it is not a comment-only API permission.
Never grant the bot repository write permissions. Review changes to the
Web Simulator default branch, reporter, and workflows accordingly.

The preview workflow pins third-party actions to immutable commit SHAs. Existing
general-purpose repository checks continue their established version-tag
convention. There is no custom server, database, callback workflow, or second
wallet logic implementation.

## Developer Options

The optional **Developer Options** panel inspects browser simulator state, flash
and peripheral files, and the WebAssembly memory buffer. At normal startup its
firmware hook only retains the active device reference; it creates no inspector
task and performs no memory or filesystem reads. Enabling Developer Options
starts the inspector task, and disabling it cancels that task and clears pending
requests and displayed state. Firmware metadata reports only whether
`keystore.mnemonic` is present. It does not tokenize or encode the phrase; the
mnemonic value is read and transferred only after the explicit **Read mnemonic
from RAM** action. Closing the sensitive-values panel or disabling Developer
Options clears the displayed value and its temporary worker-side copy. This is a
debugging view into the browser build, not hardware RAM, and it must only be used
with public test phrases.

CI runs both the mocked inspector UI test and an integration test that builds the
current Specter-DIY WebAssembly runtime from source, then verifies inspection
activation, shutdown, request-ID-safe baseline comparison, and normal restart
with real firmware.

## Browser compatibility

GitHub Pages does not provide COOP/COEP response headers. This build does not
require SharedArrayBuffer. The DIY display has a Canvas pixel bridge for
browsers without transferable OffscreenCanvas. Chromium is covered by CI;
Firefox and WebKit should be checked when changing the display bridge. Test
on physical mobile devices and hardware before any release claim.

### Persistent comment index

Trusted publishing, approval and auto-mode jobs share the existing `gh-pages`
`.preview-state/pr/<number>.json` record. Its `comment_state` stores the managed
card ID and the original approval command ID, timestamp and active flag. The
record is a pointer, not an authorization; the source dispatcher must recheck
current command text, repository/PR identity, maintainer permission and open epoch.
The state is excluded from the deployed site but is readable in this public Git
repository; do not put credentials in it. All writers must use the publishing
concurrency group and non-force pushes. Restrict writes to the trusted branch
and trusted workflows, and drain old runs before rollout. Legacy cards without
an ID are discovered with at most three pages; if not found, a new card may be
created. Existing auto approvals need to be reissued after migration.

The reuse check shares the Pages publishing lock and verifies the public PR
status, preview pointer and build provenance without sending credentials to
Pages. When firmware reporting is enabled, the latest exact-SHA status must be
successful, originate from the firmware status App's bot and link to the reused
successful workflow run. Set `SPECTER_FIRMWARE_STATUS_BOT_LOGIN` only if the App
slug differs from `specter-firmware-status[bot]`. Uncertainty triggers a rebuild.

Approval and auto-mode jobs read public state without a Git credential and set
`GH_TOKEN` only for persistence. The auto-mode `catch-up` job uses it only to
dispatch a preview and cannot write repository contents. The writer restricts
changed paths to the current PR (or evictions by the publisher) and pushes only to the official
`gh-pages` branch. The job-level `contents: write` permission remains repository
wide; enforce the actual authorization boundary with branch/ruleset protection.
