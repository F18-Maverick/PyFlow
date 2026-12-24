from functools import partial
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from shutil import which
from venv import EnvBuilder

import pytest

# Only the scanner is a stand-in. The adapter inventories the actual files and venv.
UVX = r"""#!/bin/bash
set -eu
base=${0%/bin/uvx}
[[ "$PWD" == "$base/src" && "$PROJECT_PYTHON" == "$base/project/bin/python" ]]
[[ "$1 $2 $3 $4 $5" == "--isolated --from semgrep==1.190.0 semgrep scan" ]]
[[ "$6 $7 $8 $9 ${10} ${11}" == "--metrics=off --error --json --config $base/rules $PWD/app.py" ]]
mode=$(<"$base/mode")
case "$mode" in
    clean) echo '{"results":[]}'; exit 0 ;;
    timeout) echo started; exec sleep 10 ;;
    both|source-change) echo changed >app.py ;;
    source-loss|project-change|double-loss) mv "$base/src" "$base/missing" ;;
esac
case "$mode" in
    both|project-change) mv "$base/demo-1.dist-info" "$base"/project/lib/python*/site-packages/ ;;
    project-loss|source-change|double-loss) mv "$base/project" "$base/unavailable" ;;
esac
echo '{"results":[{"check_id":"sample","path":"app.py"}]}'
exit 1
"""
CASES = {
    "clean": (0, 0, "same", "same"),
    "diagnostic": (1, 1, "same", "same"),
    "both": (1, 90, "changed", "changed"),
    "project-loss": (1, 91, "same", "after-failed"),
    "source-loss": (1, 91, "after-failed", "same"),
    "double-loss": (1, 91, "after-failed", "after-failed"),
    "source-change": (1, 90, "changed", "after-failed"),
    "project-change": (1, 90, "after-failed", "changed"),
}


@pytest.fixture
def sample(tmp_path, monkeypatch):
    tools = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(tools)
    scan = import_module("static_scan")
    assert Path(scan.__file__) == tools / "static_scan.py"
    src = tmp_path / "src"
    root = tmp_path / "out"
    bin_dir = tmp_path / "bin"
    dist = tmp_path / "demo-1.dist-info"
    for path in (src, root, bin_dir, dist):
        path.mkdir()
    (src / "app.py").write_text("original\n")
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: demo\nVersion: 1\n")
    EnvBuilder(symlinks=True).create(tmp_path / "project")
    python = tmp_path / "project/bin/python"
    rules = tmp_path / "rules"
    rules.write_text("rules: []\n")
    uvx = bin_dir / "uvx"
    uvx.write_text(UVX)
    uvx.chmod(0o700)
    (bin_dir / "uv").symlink_to(which("uv"))
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.delenv("UV_PYTHON", raising=False)
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    return partial(
        scan.inspect_run,
        str(src),
        str(root),
        "semgrep-scan",
        project_python=str(python), rules=str(rules), targets=["app.py"],
    )


def _evidence(record, expected):
    raw, code, source, packages = expected
    assert (record["raw"], record["code"]) == (raw, code)
    assert (record["source"], record["packages"]) == (source, packages)
    assert record["saved"] == "ok"
    out = Path(record["evidence"])
    status = out / ".status"
    assert status.read_text() == f"{raw}\n"
    for name, state in [("snapshot_manifest", source), ("packages", packages)]:
        prefix = out / name
        before = prefix.with_suffix(".before")
        after = prefix.with_suffix(".after")
        first = before.read_bytes()
        last = after.read_bytes()
        assert first
        if state == "same":
            assert first == last
        if state == "changed":
            assert last
            assert first != last
    return out


@pytest.mark.parametrize("case", list(CASES))
def test_manifests(sample, tmp_path, case):
    (tmp_path / "mode").write_text(case)
    record = sample(timeout=120)
    out = _evidence(record, CASES[case])
    assert out.parent == tmp_path / "out"
    stdout = b'{"results":[{"check_id":"sample","path":"app.py"}]}\n'
    if case == "clean":
        stdout = b'{"results":[]}\n'
    digest = sha256(stdout).hexdigest()
    assert record["stdout_sha256"] == digest
    assert "status" not in record


def test_missing_project_before_scan(sample, tmp_path):
    (tmp_path / "mode").write_text("clean")
    (tmp_path / "project").rename(tmp_path / "unavailable")
    record = sample(timeout=120)
    assert (record["raw"], record["code"]) == (None, 91)
    assert record["source"] == "before-only"
    assert record["packages"] == "before-failed"
    assert record["saved"] == "skipped"
    command = Path(record["evidence"]) / "command"
    assert not command.exists()


def test_timeout_and_retry(sample, tmp_path):
    mode = tmp_path / "mode"
    mode.write_text("timeout")
    first = sample(timeout=1)
    assert first["elapsed"] >= 1
    started = sha256(b"started\n").hexdigest()
    assert first["stdout_sha256"] == started
    mode.write_text("clean")
    second = sample(timeout=120)
    previous = _evidence(first, (124, 124, "same", "same"))
    current = _evidence(second, CASES["clean"])
    assert previous != current
    assert first["end"] <= second["start"]
