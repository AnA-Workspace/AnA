"""Fail closed on drift before publishing a modified standalone installation."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess

import pytest


spec = importlib.util.spec_from_file_location(
    "storage_patch", Path(__file__).resolve().parents[1] / "patch-code-server-storage.py"
)
storage_patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage_patch)


@pytest.fixture
def installation(tmp_path):
    (tmp_path / "package.json").write_text('{"version":"4.100.0"}')
    bundle = tmp_path / "lib/vscode/out/vs/code/browser/workbench/workbench.js"
    bundle.parent.mkdir(parents=True)
    source = '"use strict";' + ";".join(
        target for target, (_, count) in storage_patch.REPLACEMENTS.items() for _ in range(count)
    )
    bundle.write_text(source)
    return tmp_path, bundle, source


@pytest.mark.parametrize("failure", ["version", "missing", "duplicate", "bootstrap"])
def test_patch_mismatch_preserves_original(installation, failure):
    root, bundle, source = installation
    if failure == "version":
        (root / "package.json").write_text('{"version":"4.101.0"}')
    elif failure == "missing":
        source = source.replace('"vscode-web-db"', '"unknown-db"')
    elif failure == "duplicate":
        source += ';"vscode-web-db"'
    else:
        source = "// unexpected bootstrap\n" + source
    bundle.write_text(source)
    with pytest.raises(ValueError):
        storage_patch.patch(root)
    assert bundle.read_text() == source


def test_patch_is_complete_and_repeated_application_is_rejected(installation):
    root, bundle, _ = installation
    storage_patch.patch(root)
    patched = bundle.read_text()
    assert storage_patch.HELPER in patched
    for _, (replacement, count) in storage_patch.REPLACEMENTS.items():
        assert patched.count(replacement) == count
    with pytest.raises(ValueError, match="already applied"):
        storage_patch.patch(root)
    assert bundle.read_text() == patched


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed for browser helper execution")
def test_storage_identity_uses_only_stable_user_data_path(tmp_path):
    script = tmp_path / "check.cjs"
    script.write_text('''
const vm = require("node:vm"), assert = require("node:assert/strict");
const helper = ''' + json.dumps(storage_patch.HELPER) + ''';
function key(path, name) {
  const document = {getElementById: () => ({getAttribute: () => JSON.stringify({userDataPath:path})})};
  return vm.runInNewContext(helper + `__anaWorkspaceStorageKey(${JSON.stringify(name)})`, {document});
}
for (const name of ["vscode-web-state-db-global", "global-profile", "monaco-parts-splash", "userDataProfiles"]) {
  assert.notEqual(key("/state/first/user-data", name), key("/state/second/user-data", name));
  assert.equal(key("/state/first/user-data", name), key("/state/first/user-data", name));
}
assert.throws(() => key(undefined, "global"), /requires userDataPath/);
assert.throws(() => key("", "global"), /requires userDataPath/);
''')
    subprocess.run(["node", str(script)], check=True, capture_output=True, timeout=10)
