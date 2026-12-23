# Workspace editor isolation evidence — 2026-12-23 UTC

Base: `4f51e701b8566cb02065d04c0fffa752031e2c10`, isolated branch
`fix/project-editor-settings-isolation`. No Docker commands, builds, deployment,
global installation, push, or merge were performed.

## Cause and source evidence

- `workspace_code_server.py::_directories` previously passed the same
  `code-server/extensions` to every workspace; user-data was already separate.
  The existing launch test explicitly required shared extensions. Conversation
  requests intentionally resolve to their owning project; branches retain their
  own workspace ID and checkout.
- Pinned code-server revision:
  [`d0e20d514d247470f110d48573d15604b141b81b`](https://github.com/coder/code-server/tree/d0e20d514d247470f110d48573d15604b141b81b).
  Its [local-storage patch](https://github.com/coder/code-server/blob/d0e20d514d247470f110d48573d15604b141b81b/patches/local-storage.diff)
  moves settings onto the server, but leaves IndexedDB state in the browser.
  Its [unique-db patch](https://github.com/coder/code-server/blob/d0e20d514d247470f110d48573d15604b141b81b/patches/unique-db.diff)
  scopes workspace DBs by browser pathname, but leaves global/profile DBs shared
  within an origin. ANA reuses editor ports after eviction/restart.
- In `lib/vscode/out/vs/code/browser/workbench/workbench.js`, application storage
  uses `id:"global"`, named-profile storage uses ``id:`global-${e.id}``;
  `this.name` names both the IndexedDB database and its BroadcastChannel.
  localStorage keys include `userDataProfiles`, `profileAssociations`,
  `DefaultOverridesCacheExists`, `monaco-parts-splash`, and `secrets.provider`.
  These are now scoped by the stable server-provided userDataPath. Callback
  request IDs remain unchanged for compatibility with callback.html.
- Theme configuration files were not demonstrated to be overwritten. Shared
  theme-extension files and browser theme/enablement state are separate paths
  for cross-project effects. The change does not touch the ANA website theme.

## Completed verification

`python -m pytest -q -m 'not db' apps/server/tests/test_workspace_code_server.py apps/server/tests/test_code_server_install.py apps/server/tests/test_code_server_storage_patch.py apps/server/tests/test_workspace_development.py`

Result: **44 passed, 1 deselected**. Existing pytest-asyncio and Starlette
deprecation warnings remain. Coverage includes independent copies of symlink
contents (including targets outside the legacy directory), different file
inodes, install/remove isolation, settings/profile preservation, URI cache
rebasing, empty-directory authority, failed-copy retry, manager restart, patch
version/anchor/count/bootstrap rejection, and repeated-application rejection.
`git diff --check`, shell syntax and Python compile checks passed.

Final real-browser run:

```bash
python -m apps.server.tests.smoke_code_server_isolation \
  --source /usr/local/lib/code-server-4.100.0 \
  --artifacts /tmp/ana-editor-probe-20261223T140456Z
```

The source installation was unmodified. The probe copied it, patched only the
private copy, used a private HOME/state/browser directory and loopback listener,
installed a synthetic offline `ana.fixture` VSIX, and stopped its own children.
It reused one origin for A/B/A/B, including complete editor process restarts.

| Iteration | Workspace | Actual UI theme | Global extension disabled list |
| --- | --- | --- | --- |
| 0 | A | Light+ (`vs`) | `[{"id":"ana.fixture"}]` |
| 1 | B | Dark Modern (`vs-dark`) | empty |
| 2 | A reopened | Light+ (`vs`) | `[{"id":"ana.fixture"}]` |
| 3 | B reopened | Dark Modern (`vs-dark`) | empty |

- Three same-origin browser frames tested both global/profile BroadcastChannel
  names and profile-list channels: the second A received A's message, B did not.
  The localStorage storage-event fallback showed the same result.
- Seeded legacy `vscode-web-state-db-global` and `monaco-parts-splash` sentinels
  survived all four launches. The legacy disabled-extension list did not disable
  B's extension. No ambiguous legacy browser state was assigned to a project.
- Real offline uninstall/reinstall in A succeeded. B continued listing
  `ana.fixture`; the legacy seed extension and metadata remained intact.
- Earlier completed runs at `140200Z`, `140239Z`, and `140407Z` also passed.
  Initial probe attempts failed because of fixture-parent creation, keyboard
  event setup, command-selection timing and a default-theme assertion; they
  were automation pilots, not successful editor-isolation checks.

Raw logs, DB/localStorage snapshots, bundle hashes and channel results are only
in `/tmp/ana-editor-probe-20261223T140456Z` in this execution environment, not
published or included in Git. This file preserves the key results for handoff;
the committed probe allows reproduction using a fresh unpatched official asset.

## Architecture and artifact checks

Both official amd64 and arm64 `workbench.js` files have SHA-256:
`d705b90609b5318a1daeb7fadf26c529055468ee36ec1fd9176ef2886938b4db`.
The patched file has SHA-256:
`a9937b4424bbdf8baf04ced33c89259aa5976e9eced6e6bc19815316c38ace33`.

The arm64 archive was downloaded separately and matched the existing pin
`cb91eaf6f830afdbcb004c4434dda10e0a7b564372000afe5b043cf15b82dd4d`.
All patch targets/counts matched the extracted arm64 bundle. Raw static-check
files are only at `/tmp/ana-arm64-storage-patch-fytu0gim` and the archive at
`/tmp/ana-code-server-4.100.0-arm64-isolation.tar.gz`. arm64 execution was not
tested. The installed amd64 source bundle retained its original hash.

## Limits and operator handoff

No implementation blocker remains. Lead review/integration and operator rollout
remain separate. Docker image build, a deployed endpoint, actual user data and
named-profile UI selection were not exercised. Named-profile extension manifests
were covered by synthetic filesystem regression tests.

Existing settings/profile files and the legacy extension seed are retained.
Ambiguous browser-only profile selection or extension enablement may require
one-time reselection. Browser state persists in the same browser/origin; this
does not add synchronization across browsers or changing ports. First-use
extension copies require additional disk space and initialization time. Updating
code-server requires reviewing the pinned build patch; target drift fails closed.

After integration, the operator can save active work and run:

```bash
docker compose build server
docker compose up -d --no-deps server
curl -fsS http://127.0.0.1:8100/healthz
docker compose exec server code-server --version
```

Then reopen VS Code from ANA and check A/B theme, install/remove/enablement and
reopening behavior. No `down`, volume deletion, web rebuild or database migration
is required. See `docs/workspace-development.md` for initialization policy.
