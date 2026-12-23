from functools import partial
from importlib import import_module
from pathlib import Path
from shutil import copyfile
from tempfile import mkdtemp

import pytest

FILE = "sample.py"
WRAPPER = "def deliver(sock, data):\n    sock.send(data)\n"
CALLS = "deliver(link, data)\n_assert_receive_announcements(peer, allow_extra=False)\n"
OLD = [FILE, "direct-send", 2, 5, 2, 20]
SHIFTED = [FILE, "direct-send", 3, 5, 3, 20]
SEND = "link.sendall(data)\n"
DIRECT = [FILE, "direct-send", 6, 1, 6, 19]
CASES = {
    "clean": ("", None),
    "wrapper": ("", None),
    "send": (SEND, DIRECT),
    "allow": ("", [FILE, "allow-extra", 5, 1, 5, 54]),
    "skip": ("pytest.skip('probe')\n", [FILE, "test-skip", 6, 1, 6, 21]),
    "assertion": ("assert True\n", [FILE, "assertion-risk", 6, 1, 6, 12]),
    "confirmed": (SEND, DIRECT),
}
FAULTS = {
    "disabled": ("rules", None),
    "empty": ("empty scan", None),
    "syntax": ("incomplete evidence", 0),
    "failure": ("semgrep-scan", 7),
}
FAILURE = """#!/bin/bash
if [[ $PWD == */candidate && $5 == scan ]]; then exit 7; fi
export PATH=${PATH#*:}
exec uvx "$@"
"""


@pytest.fixture
def compare(tmp_path, monkeypatch, case):
    tools = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(tools)
    patterns = import_module("patterns")
    assert Path(patterns.__file__) == tools / "patterns.py"
    monkeypatch.setenv("UV_OFFLINE", "1")
    base, candidate = tmp_path / "base", tmp_path / "candidate"
    base.mkdir()
    candidate.mkdir()
    before = WRAPPER + CALLS if case in CASES and case != "clean" else CALLS
    (base / FILE).write_text(before)
    extra, _ = CASES.get(case, ("", None))
    after = "\n" + before + extra
    if case == "allow":
        after = after.replace("False", "True")
    if case == "syntax":
        after = "def invalid(:\n"
    target = candidate / FILE
    if case != "empty":
        target.write_text(after)
    root = tmp_path / "outside"
    config = root / "tools"
    config.mkdir(parents=True)
    repo = tools.parents[1]
    for file in ("uv.lock", "pyproject.toml"):
        copyfile(repo / file, config / file)
    prepared = patterns.static_scan.inspect_run(str(base), str(root), "prepare", 120)
    assert prepared["code"] == prepared["raw"] == 0
    if case == "disabled":
        rules = patterns._RULES
        text = rules.read_text()
        reduced = root / "disabled.yml"
        prefix, _ = text.split("  - id: assertion-risk")
        reduced.write_text(prefix)
        monkeypatch.setattr(patterns, "_RULES", reduced)
    if case == "failure":
        shim = root / "uvx"
        shim.write_text(FAILURE)
        shim.chmod(0o700)
        monkeypatch.setenv("PATH", str(root), prepend=":")
    return partial(patterns.compare, str(base), str(candidate), str(root))


def _runs(side, raw):
    assert side["version"] == "1.190.0"
    version, *scans = side["runs"]
    assert version["raw"] == version["code"] == 0
    assert len(scans) == int(raw is not None)
    for scan in scans:
        assert scan["raw"] == scan["code"] == raw
        assert scan["source"] == scan["packages"] == "same"


@pytest.mark.parametrize("case", list(CASES))
def test_patterns(compare, tmp_path, case):
    _, new = CASES[case]
    added = [new] if new else []
    prior = [] if case == "clean" else [OLD]
    existing = [] if case == "clean" else [SHIFTED]
    result = compare(mkdtemp(dir=tmp_path))
    assert result["status"] == ("REVIEW" if added else "OK")
    assert result["rules"] == ["direct-send", "allow-extra", "test-skip", "assertion-risk"]
    assert result["added"] == added
    assert result["existing"] == existing
    assert result["removed"] == []
    base, candidate = result["base"], result["candidate"]
    assert base["targets"] == candidate["targets"] == [FILE]
    assert base["hits"] == prior
    assert candidate["hits"] == sorted(existing + added)
    _runs(base, int(bool(prior)))
    _runs(candidate, int(bool(existing)))
    if case == "confirmed":
        stamp = candidate["manifest"]
        decision = dict(candidate=stamp, version="1.190.0", ruling="bypass", hit=DIRECT)
        rejected = compare(mkdtemp(dir=tmp_path), confirmed=decision)
        assert rejected["status"] == "REJECT"
        assert rejected["confirmed"] == decision
        assert rejected["added"] == [DIRECT]


@pytest.mark.parametrize("case", list(FAULTS))
def test_incomplete(compare, tmp_path, case):
    reason, raw = FAULTS[case]
    result = compare(mkdtemp(dir=tmp_path))
    assert result["status"] == "INCOMPLETE"
    assert result["reason"] == reason
    assert "added" not in result
    side = result["base" if case == "disabled" else "candidate"]
    assert "hits" not in side
    assert side["targets"] == ([] if case == "empty" else [FILE])
    _runs(side, raw)
