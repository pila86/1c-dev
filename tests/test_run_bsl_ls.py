"""Tests for docker/agent/scripts/run-bsl-ls.sh."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "docker"
    / "agent"
    / "scripts"
    / "run-bsl-ls.sh"
)
_PAYLOAD = b"bsl-ls-test-jar"
_PAYLOAD_SHA = hashlib.sha256(_PAYLOAD).hexdigest()
_CORE_TOOLS = (
    "sh",
    "mkdir",
    "dirname",
    "rm",
    "mv",
    "awk",
    "tr",
    "sha256sum",
    "cat",
)


def _link_tool(bin_dir: Path, name: str) -> None:
    src = Path("/usr/bin") / name
    if not src.exists():
        src = Path("/bin") / name
    if not src.exists():
        pytest.skip(f"{name} is required for run-bsl-ls tests")
    (bin_dir / name).symlink_to(src)


def _write_java_stub(bin_dir: Path, marker: Path) -> None:
    stub = bin_dir / "java"
    stub.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" > '{marker}'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)


def _prepare_path(
    tmp_path: Path,
    *,
    downloader: str | None,
    marker: Path,
) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in _CORE_TOOLS:
        _link_tool(bin_dir, name)
    if downloader is not None:
        _link_tool(bin_dir, downloader)
    _write_java_stub(bin_dir, marker)
    return bin_dir


def _run_script(
    *,
    jar: Path,
    url: str,
    sha256: str,
    path: Path,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PATH"] = str(path)
    env["BSLLS_JAR"] = str(jar)
    env["BSLLS_DOWNLOAD_URL"] = url
    env["BSLLS_SHA256"] = sha256
    env["BSLLS_MCP_PORT"] = "18767"
    return subprocess.run(
        ["sh", str(_SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


def test_existing_jar_with_matching_checksum_starts_without_download(
    tmp_path: Path,
) -> None:
    jar = tmp_path / "bsl-language-server.jar"
    jar.write_bytes(_PAYLOAD)
    marker = tmp_path / "java.started"
    path = _prepare_path(tmp_path, downloader=None, marker=marker)

    result = _run_script(
        jar=jar,
        url="file:///missing.jar",
        sha256=_PAYLOAD_SHA,
        path=path,
    )

    assert result.returncode == 0, result.stderr
    assert marker.is_file()
    assert "downloading jar" not in result.stderr
    assert jar.read_bytes() == _PAYLOAD


def test_missing_jar_downloads_and_verifies_checksum(tmp_path: Path) -> None:
    source = tmp_path / "source.jar"
    source.write_bytes(_PAYLOAD)
    jar = tmp_path / "data" / "bsl-language-server.jar"
    marker = tmp_path / "java.started"
    path = _prepare_path(tmp_path, downloader="curl", marker=marker)

    result = _run_script(
        jar=jar,
        url=source.as_uri(),
        sha256=_PAYLOAD_SHA,
        path=path,
    )

    assert result.returncode == 0, result.stderr
    assert marker.is_file()
    assert jar.read_bytes() == _PAYLOAD
    assert not Path(str(jar) + ".download").exists()


def test_checksum_mismatch_fails_closed_and_cleans_download(tmp_path: Path) -> None:
    source = tmp_path / "source.jar"
    source.write_bytes(_PAYLOAD)
    jar = tmp_path / "bsl-language-server.jar"
    marker = tmp_path / "java.started"
    path = _prepare_path(tmp_path, downloader="curl", marker=marker)

    result = _run_script(
        jar=jar,
        url=source.as_uri(),
        sha256="0" * 64,
        path=path,
    )

    assert result.returncode != 0
    assert "sha256 mismatch" in result.stderr
    assert not jar.exists()
    assert not Path(str(jar) + ".download").exists()
    assert not marker.exists()


def test_corrupt_existing_jar_is_replaced_after_verified_download(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.jar"
    source.write_bytes(_PAYLOAD)
    jar = tmp_path / "bsl-language-server.jar"
    jar.write_bytes(b"corrupt")
    marker = tmp_path / "java.started"
    path = _prepare_path(tmp_path, downloader="curl", marker=marker)

    result = _run_script(
        jar=jar,
        url=source.as_uri(),
        sha256=_PAYLOAD_SHA,
        path=path,
    )

    assert result.returncode == 0, result.stderr
    assert jar.read_bytes() == _PAYLOAD
    assert marker.is_file()


def test_missing_downloader_fails_closed(tmp_path: Path) -> None:
    jar = tmp_path / "bsl-language-server.jar"
    marker = tmp_path / "java.started"
    path = _prepare_path(tmp_path, downloader=None, marker=marker)

    result = _run_script(
        jar=jar,
        url="file:///missing.jar",
        sha256=_PAYLOAD_SHA,
        path=path,
    )

    assert result.returncode != 0
    assert "need curl or wget" in result.stderr
    assert not jar.exists()
    assert not marker.exists()


def test_failed_download_does_not_leave_partial_jar(tmp_path: Path) -> None:
    jar = tmp_path / "bsl-language-server.jar"
    marker = tmp_path / "java.started"
    path = _prepare_path(tmp_path, downloader="curl", marker=marker)

    result = _run_script(
        jar=jar,
        url=(tmp_path / "absent.jar").as_uri(),
        sha256=_PAYLOAD_SHA,
        path=path,
    )

    assert result.returncode != 0
    assert "download failed" in result.stderr
    assert not jar.exists()
    assert not Path(str(jar) + ".download").exists()
    assert not marker.exists()
