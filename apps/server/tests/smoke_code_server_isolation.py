"""Opt-in real Chromium/code-server probe; all writes stay under --artifacts.

python -m apps.server.tests.smoke_code_server_isolation \
  --source /usr/local/lib/code-server-4.100.0 --artifacts /tmp/editor-probe-UTC
Copies the installation before patching. Uses only offline synthetic extensions.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import time
from urllib.request import Request, urlopen
import zipfile

from websockets.sync.client import connect

from apps.server.app.workspace_code_server import WorkspaceCodeServers
from apps.server.app.workspace_processes import process_env


def wait_for(read, accept=bool, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = read()
        if accept(result):
            return result
        time.sleep(0.1)
    raise AssertionError(f"Timed out; last result: {result!r}")


class Page:
    def __init__(self, endpoint, url):
        with urlopen(Request(f"{endpoint}/json/new?{url}", method="PUT"), timeout=5) as response:
            target = json.load(response)
        self.socket = connect(target["webSocketDebuggerUrl"], open_timeout=5)
        self.sequence = 0
        self.call("Page.bringToFront")

    def call(self, method, **params):
        self.sequence += 1
        self.socket.send(json.dumps({"id": self.sequence, "method": method, "params": params}))
        while True:
            response = json.loads(self.socket.recv(timeout=20))
            if response.get("id") == self.sequence:
                if "error" in response:
                    raise RuntimeError(response["error"])
                return response.get("result", {})

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"])
        return result.get("result", {}).get("value")

    def key(self, key, code, modifiers=0):
        virtual = 13 if key == "Enter" else ord(key.upper())
        self.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=code, modifiers=modifiers,
                  windowsVirtualKeyCode=virtual)
        self.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=code, windowsVirtualKeyCode=virtual)

    def choose(self, text, command=False):
        wait_for(lambda: self.evaluate('''(() => {
          const input = document.querySelector('.quick-input-widget input');
          return !!input && input.getBoundingClientRect().height > 0;
        })()'''))
        value = (">" if command else "") + text
        self.evaluate('''(() => {
          const input = document.querySelector('.quick-input-widget input');
          input.focus(); input.value = ''' + json.dumps(value) + ''';
          input.dispatchEvent(new Event('input', {bubbles:true}));
        })()''')
        row = "[...document.querySelectorAll('.quick-input-list .monaco-list-row')].find(row => " \
              + "[...row.querySelectorAll('.label-name')].some(label => label.textContent === " + json.dumps(text) + "))"
        wait_for(lambda: self.evaluate("!!(" + row + ")"))
        self.evaluate("(" + row + ").click()")

    def command(self, text):
        self.key("P", "KeyP", 2 | 8)  # Control+Shift+P
        self.choose(text, command=True)

    def state(self):
        return self.evaluate('''(async () => {
          const result = {};
          for (const info of await indexedDB.databases()) {
            if (!info.name.startsWith('vscode-web-state-db-')) continue;
            const db = await new Promise((resolve, reject) => {
              const request = indexedDB.open(info.name);
              request.onsuccess = () => resolve(request.result);
              request.onerror = () => reject(request.error);
            });
            const items = {};
            await new Promise((resolve, reject) => {
              const transaction = db.transaction('ItemTable');
              const request = transaction.objectStore('ItemTable').openCursor();
              request.onsuccess = () => {
                const cursor = request.result;
                if (cursor) { items[cursor.key] = cursor.value; cursor.continue(); }
              };
              transaction.oncomplete = resolve;
              transaction.onerror = () => reject(transaction.error);
            });
            db.close(); result[info.name] = items;
          }
          return {databases: result, local: Object.fromEntries(Object.entries(localStorage)),
                  theme: document.querySelector('.monaco-workbench').className};
        })()''')

    def close(self):
        self.call("Page.close")
        self.socket.close()


def stop(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)


def check_channels(page, helper, first, second):
    """Three same-origin frames: A communicates with A, never with B."""
    return page.evaluate('''(async () => {
      const paths = ''' + json.dumps([str(first), str(first), str(second)]) + ''';
      const frames = paths.map(path => {
        const frame = document.createElement('iframe'); document.body.appendChild(frame);
        const doc = frame.contentDocument, win = frame.contentWindow;
        const meta = doc.createElement('meta');
        meta.id = 'vscode-workbench-web-configuration';
        meta.setAttribute('data-settings', JSON.stringify({userDataPath:path}));
        doc.head.appendChild(meta);
        win.eval(''' + json.dumps(helper + "\nglobalThis.storageKey = __anaWorkspaceStorageKey;") + ''');
        return {frame, win, received: []};
      });
      const results = {};
      for (const name of ['vscode-web-state-db-global', 'vscode-web-state-db-global-profile', 'userDataProfiles.changes']) {
        for (const context of frames) {
          context.channel = new context.win.BroadcastChannel(context.win.storageKey(name));
          context.channel.onmessage = event => context.received.push(event.data);
        }
        frames[0].channel.postMessage(name);
        await new Promise(resolve => setTimeout(resolve, 200));
        results[name] = {same: frames[1].received.splice(0), other: frames[2].received.splice(0)};
        for (const context of frames) context.channel.close();
      }
      // The browser's storage-event fallback must use the identical scoped key.
      const fallback = frames.map(context => context.win.storageKey('BroadcastDataChannel.profile'));
      frames[1].win.addEventListener('storage', event => { if (event.key === fallback[1]) frames[1].received.push(event.newValue); });
      frames[2].win.addEventListener('storage', event => { if (event.key === fallback[2]) frames[2].received.push(event.newValue); });
      frames[0].win.localStorage.setItem(fallback[0], 'profile-change');
      await new Promise(resolve => setTimeout(resolve, 200));
      results.fallback = {same: frames[1].received, other: frames[2].received};
      frames[0].win.localStorage.removeItem(fallback[0]);
      for (const context of frames) context.frame.remove();
      return results;
    })()''')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    root = args.artifacts.resolve()
    root.mkdir()  # Never reuse or overwrite an existing artifact directory.
    copied = root / "installation"
    shutil.copytree(args.source, copied, symlinks=False)
    spec = importlib.util.spec_from_file_location("storage_patch", Path(__file__).resolve().parents[1] / "patch-code-server-storage.py")
    patcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(patcher)
    bundle = copied / "lib/vscode/out/vs/code/browser/workbench/workbench.js"
    before = hashlib.sha256(bundle.read_bytes()).hexdigest()
    patcher.patch(copied)
    evidence = {"source": str(args.source.resolve()), "source_bundle_sha256": before,
                "patched_bundle_sha256": hashlib.sha256(bundle.read_bytes()).hexdigest()}
    (root / "bundle.json").write_text(json.dumps(evidence, indent=2))
    home = root / "home"
    home.mkdir()
    env = {**process_env(), "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config"),
           "XDG_DATA_HOME": str(home / "share"), "XDG_CACHE_HOME": str(home / "cache"),
           "ANA_STATE_DIR": str(root / "state")}
    os.environ["ANA_STATE_DIR"] = env["ANA_STATE_DIR"]
    config = root / "config.yaml"
    config.write_text("{}\n")
    binary = copied / "bin/code-server"
    manager = WorkspaceCodeServers()
    legacy = manager.root / "extensions"
    legacy.mkdir(parents=True)
    vsix = root / "fixture.vsix"
    manifest = {"name": "fixture", "publisher": "ana", "version": "1.0.0", "engines": {"vscode": "^1.100.0"},
                "displayName": "ANA Isolation Fixture", "contributes": {"themes": [
                    {"label": "ANA Fixture Light", "uiTheme": "vs", "path": "./light.json"}]}}
    with zipfile.ZipFile(vsix, "w") as archive:
        archive.writestr("extension/package.json", json.dumps(manifest))
        archive.writestr("extension/light.json", '{"colors":{"editor.background":"#ffffff"}}')
        archive.writestr("extension.vsixmanifest", '''<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011"><Metadata><Identity Language="en-US" Id="fixture" Version="1.0.0" Publisher="ana"/><DisplayName>ANA Fixture</DisplayName><Description xml:space="preserve">Offline fixture</Description><Categories>Themes</Categories><Properties/></Metadata><Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation><Dependencies/><Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/></Assets></PackageManifest>''')
    cli_base = [str(binary), "--config", str(config), "--user-data-dir", str(root / "seed-data")]
    installed = subprocess.run([*cli_base, "--extensions-dir", str(legacy), "--install-extension", str(vsix)],
                               env=env, capture_output=True, text=True, timeout=30)
    (root / "install.log").write_text(installed.stdout + installed.stderr)
    assert installed.returncode == 0, installed.stderr
    (manager.root / "settings.json").write_text('{"workbench.colorTheme":"Default Dark Modern"}')
    directories = {name: manager._directories(name) for name in ("first", "second")}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (root / "chromium.log").open("w") as log:
        chrome = subprocess.Popen([shutil.which("chromium"), "--headless", "--no-sandbox", "--disable-dev-shm-usage",
                                   "--no-first-run", "--remote-debugging-port=0", f"--user-data-dir={root / 'browser'}", "about:blank"],
                                  env=env, stdout=log, stderr=log, start_new_session=True)
    server = page = None
    try:
        active_port = root / "browser/DevToolsActivePort"
        wait_for(active_port.exists)
        endpoint = f"http://127.0.0.1:{active_port.read_text().splitlines()[0]}"
        for name in ("first", "second", "first", "second"):
            extensions, data, conf = directories[name]
            project = root / name
            project.mkdir(exist_ok=True)
            iteration = len(list(root.glob("state-*.json")))
            with (root / f"server-{iteration}-{name}.log").open("w") as log:
                server = subprocess.Popen([str(binary), "--config", str(conf), "--auth", "none", "--bind-addr", f"127.0.0.1:{port}",
                                           "--disable-telemetry", "--disable-update-check", "--disable-workspace-trust", "--ignore-last-opened",
                                           "--extensions-dir", str(extensions), "--user-data-dir", str(data), str(project)],
                                          env=env, stdout=log, stderr=log, start_new_session=True)

            def ready():
                try:
                    with urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1) as response:
                        return response.status == 200
                except OSError:
                    return False

            wait_for(ready)
            page = Page(endpoint, f"http://127.0.0.1:{port}/")
            wait_for(lambda: page.evaluate("!!document.querySelector('.monaco-workbench')"))
            wait_for(lambda: page.evaluate("!!document.querySelector('.statusbar')"))
            if iteration == 0:
                page.evaluate('''(async () => {
                  // Ambiguous legacy browser state must survive, without being
                  // assigned to either workspace's new storage namespace.
                  const db = await new Promise(resolve => {
                    const request = indexedDB.open('vscode-web-state-db-global');
                    request.onupgradeneeded = () => request.result.createObjectStore('ItemTable');
                    request.onsuccess = () => resolve(request.result);
                  });
                  await new Promise(resolve => {
                    const transaction = db.transaction('ItemTable', 'readwrite');
                    transaction.objectStore('ItemTable').put('preserved', 'legacy-sentinel');
                    transaction.objectStore('ItemTable').put('[{"id":"ana.fixture"}]', 'extensionsIdentifiers/disabled');
                    transaction.oncomplete = resolve;
                  });
                  db.close(); localStorage.setItem('monaco-parts-splash', 'legacy-sentinel');
                })()''')
                channels = check_channels(page, patcher.HELPER, data, directories["second"][1])
                for result in channels.values():
                    assert result["same"] and not result["other"], result
                (root / "channels.json").write_text(json.dumps(channels, indent=2))
                page.command("Preferences: Color Theme")
                page.choose("Light+")
                wait_for(lambda: json.loads((data / "User/settings.json").read_text()).get("workbench.colorTheme"),
                         lambda theme: theme == "Default Light+")
                page.command("Extensions: Disable All Installed Extensions")

            def own_state():
                state = page.state()
                return state, {key: value for db, items in state["databases"].items()
                               if str(data).replace("/", "%2F") in db for key, value in items.items()}

            if name == "first":
                state, own = wait_for(own_state, lambda pair: "ana.fixture" in pair[1].get("extensionsIdentifiers/disabled", ""))
                assert "vs" in state["theme"].split(), state["theme"]
            else:
                state, own = wait_for(own_state, lambda pair: "colorThemeData" in pair[1])
                assert "ana.fixture" not in own.get("extensionsIdentifiers/disabled", "")
                assert "vs-dark" in state["theme"], state["theme"]
            assert state["databases"]["vscode-web-state-db-global"]["legacy-sentinel"] == "preserved"
            assert state["local"]["monaco-parts-splash"] == "legacy-sentinel"
            (root / f"state-{iteration}-{name}.json").write_text(json.dumps(state, indent=2))
            page.close()
            page = None
            stop(server)
            server = None
        # Real offline install/uninstall must leave B and the legacy seed intact.
        first, first_data, _ = directories["first"]
        second, second_data, _ = directories["second"]
        for flags in (["--uninstall-extension", "ana.fixture"], ["--install-extension", str(vsix)]):
            command = [str(binary), "--config", str(config), "--user-data-dir", str(first_data), "--extensions-dir", str(first), *flags]
            result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30, check=True)
            with (root / "extensions.log").open("a") as log:
                log.write(result.stdout + result.stderr)
            listed = subprocess.run([str(binary), "--config", str(config), "--user-data-dir", str(second_data),
                                     "--extensions-dir", str(second), "--list-extensions"], env=env,
                                    capture_output=True, text=True, timeout=30, check=True)
            assert "ana.fixture" in listed.stdout
        assert (legacy / "ana.fixture-1.0.0/package.json").exists()
        (root / "PASS").write_text("Same-origin A/B/A/B: UI theme and global extension disable state isolated and persisted; offline install/uninstall retained B and legacy.\n")
        print(f"PASS: {root}")
    except Exception:
        if page:
            (root / "failure-dom.html").write_text(page.evaluate("document.documentElement.outerHTML"))
            (root / "failure-state.json").write_text(json.dumps(page.state(), indent=2))
            (root / "failure-input.json").write_text(json.dumps(page.evaluate("[...document.querySelectorAll('input')].map(i=>({value:i.value,label:i.getAttribute('aria-label')}))")))
        raise
    finally:
        if server:
            stop(server)
        stop(chrome)


if __name__ == "__main__":
    main()
