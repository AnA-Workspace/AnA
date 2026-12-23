"""Installer failure paths: no network, Docker, or real installation required."""
import os
from pathlib import Path
import subprocess

import pytest


INSTALLER = Path(__file__).resolve().parents[1] / "install-code-server.sh"


@pytest.mark.parametrize("arch", ["amd64", "arm64", "riscv64"])
def test_download_failure_or_unsupported_arch_does_not_install(tmp_path, arch):
    result, prefix, scratch, calls = run_installer(tmp_path, arch, "exit 22")
    assert result.returncode != 0
    assert not prefix.exists()
    assert list(scratch.iterdir()) == []
    if arch == "riscv64":
        assert "Unsupported code-server architecture: riscv64" in result.stderr
        assert not calls.exists()
    else:
        assert f"/v4.100.0/code-server-4.100.0-linux-{arch}.tar.gz" in calls.read_text()


def test_checksum_failure_rejects_archive_before_extraction(tmp_path):
    result, prefix, scratch, _ = run_installer(
        tmp_path, "amd64", 'while [ "$1" != "-o" ]; do shift; done; printf corrupt > "$2"'
    )
    assert result.returncode != 0
    assert "FAILED" in result.stdout
    assert not prefix.exists()
    assert list(scratch.iterdir()) == []


def run_installer(root, arch, download):
    binaries, scratch, prefix, calls = (root / name for name in ("bin", "tmp", "prefix", "calls"))
    binaries.mkdir()
    scratch.mkdir()
    for name, body in {
        "dpkg": f"echo {arch}",
        "curl": f'printf "%s\\n" "$@" > "{calls}"\n{download}',
    }.items():
        command = binaries / name
        command.write_text(f"#!/bin/sh\nset -eu\n{body}\n")
        command.chmod(0o755)
    result = subprocess.run(
        ["sh", str(INSTALLER), str(prefix)],
        env={**os.environ, "PATH": f"{binaries}:{os.environ['PATH']}", "TMPDIR": str(scratch)},
        text=True, capture_output=True, timeout=10,
    )
    return result, prefix, scratch, calls
