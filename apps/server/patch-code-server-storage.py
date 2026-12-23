"""Build-time patch for the SHA-pinned code-server 4.100.0 standalone bundle.

Do not run against a live installation. A second application is an error.
"""
import json
from pathlib import Path
import sys
import tempfile


HELPER = '''
// ANA workspace browser storage, code-server 4.100.0 only.
const __anaWorkspaceStorageKey = (() => {
    const element = document.getElementById("vscode-workbench-web-configuration");
    const configuration = JSON.parse(element.getAttribute("data-settings"));
    if (typeof configuration.userDataPath !== "string" || !configuration.userDataPath) {
        throw new Error("ANA workspace storage requires userDataPath");
    }
    const suffix = ":ana-workspace:" + encodeURIComponent(configuration.userDataPath);
    return key => key + suffix;
})();
'''

# Exact targets/counts in both pinned Linux bundles. DB names also name their
# BroadcastChannels (including the localStorage fallback). Profiles use their
# storage key for their own change channel. Keep auth callback keys unchanged:
# callback.html has no workspace configuration and uses unique request IDs.
REPLACEMENTS = {
    '"vscode-web-state-db-"': ('__anaWorkspaceStorageKey("vscode-web-state-db-")', 1),
    '"vscode-web-db"': ('__anaWorkspaceStorageKey("vscode-web-db")', 1),
    '`vscode.indexedDB.${i}.changes`': ('__anaWorkspaceStorageKey(`vscode.indexedDB.${i}.changes`)', 1),
    'this.b="userDataProfiles"': ('this.b=__anaWorkspaceStorageKey("userDataProfiles")', 1),
    '"profileAssociations"': ('__anaWorkspaceStorageKey("profileAssociations")', 1),
    '"DefaultOverridesCacheExists"': ('__anaWorkspaceStorageKey("DefaultOverridesCacheExists")', 1),
    '"monaco-parts-splash"': ('__anaWorkspaceStorageKey("monaco-parts-splash")', 2),
    '"secrets.provider"': ('__anaWorkspaceStorageKey("secrets.provider")', 1),
}


def patch(root: Path) -> None:
    if json.loads((root / "package.json").read_text()).get("version") != "4.100.0":
        raise ValueError("Storage patch requires code-server 4.100.0")
    bundle = root / "lib/vscode/out/vs/code/browser/workbench/workbench.js"
    original = bundle.read_text()
    if "__anaWorkspaceStorageKey" in original:
        raise ValueError("Storage patch already applied; use a fresh verified archive")
    for target, (_, count) in REPLACEMENTS.items():
        if original.count(target) != count:
            raise ValueError(f"Storage patch target mismatch: {target}")
    if not original.startswith('"use strict";'):
        raise ValueError("Storage patch bootstrap mismatch")
    patched = original
    for target, (replacement, _) in REPLACEMENTS.items():
        patched = patched.replace(target, replacement)
    patched = patched.replace('"use strict";', '"use strict";' + HELPER, 1)
    with tempfile.NamedTemporaryFile(dir=bundle.parent, delete=False) as temporary:
        pending = Path(temporary.name)
        try:
            temporary.write(patched.encode())
            temporary.close()
            pending.chmod(bundle.stat().st_mode)
            pending.replace(bundle)
        finally:
            pending.unlink(missing_ok=True)


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
