from hashlib import sha256
from importlib import import_module
from pathlib import Path
from shutil import copyfile

import pytest

TARGETS = [
    "PyFlow/network_api/connect_tcp.py", "PyFlow/probe.py", "docs/probe.py", "fresh/probe.py",
    "probe.py", "test/agent_checks/probe.py", "test/probe.py",
]
THREE = """def three(a, b, c):
    if a:
        if b:
            if c:
                return c
"""
MIXED = """def mixed(a, xs, f, g):
    if a:
        for x in xs:
            f(g(x))
"""
FOUR = """def four(a, b, c, d):
    if a:
        if b:
            if c:
                if d:
                    return d
"""
FULL = "\n\n".join((THREE, FOUR, MIXED))
WITH_MIXED = "\n\n".join((THREE, MIXED))
PAIRS = {
    "three": (THREE, THREE, None),
    "four": (THREE, FULL, "added"),
    "unchanged": (FULL, FULL, "existing"),
    "removed": (FULL, THREE, "removed"),
    "mixed": (THREE, WITH_MIXED, None),
}
FAULTS = {
    "off": ("explicit-preview-rules = true", "explicit-preview-rules = false", "preview or limit"),
    "limit": ("max-nested-blocks = 3", "max-nested-blocks = 4", "preview or limit"),
    "omitted": ('exclude = ["build/",', 'exclude = ["test/agent_checks/", "build/",', "coverage"),
    "rule": ('extend-select = ["PLR1702"]', "extend-select = []", "PLR1702"),
    "d1": ('"test/**" = ["D1"]', '"test/**" = []', "test D1"),
    "empty": (None, None, "empty scan"),
    "syntax": (None, None, "syntax or rule"),
}


def _snapshot(root, config, body):
    root.mkdir()
    copyfile(config, root / "pyproject.toml")
    names = TARGETS if body else []
    for name in names:
        path = root / name
        folder = path.parent
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return str(root)


def _compare(tmp_path, monkeypatch, before, after, fault=None):
    tools = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(tools)
    scan = import_module("ruff_scan")
    assert Path(scan.__file__) == tools / "ruff_scan.py"
    source = tools.parents[1]
    env = str(tmp_path / "external")
    pinned = Path(env) / "tools"
    pinned.mkdir(parents=True)
    copyfile(source / "uv.lock", pinned / "uv.lock")
    config = pinned / "pyproject.toml"
    text = (source / "pyproject.toml").read_text()
    if fault and fault[0]:
        old, new, _ = fault
        assert old in text
        text = text.replace(old, new)
    config.write_text(text)
    base = _snapshot(tmp_path / "base", config, before)
    candidate = _snapshot(tmp_path / "candidate", config, after)
    record = scan.static_scan.inspect_run(base, env, "prepare", 120)
    assert record["raw"] == record["code"] == 0
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    return scan.compare(base, candidate, env, str(evidence))


def _block(row):
    return row[1] == "PLR1702"


@pytest.mark.parametrize("case", list(PAIRS))
def test_diagnostics(tmp_path, monkeypatch, case):
    before, after, group = PAIRS[case]
    result = _compare(tmp_path, monkeypatch, before, after)
    assert result["status"] == ("REVIEW" if group == "added" else "OK")
    for side in (result["base"], result["candidate"]):
        assert side["targets"] == side["settings"] == TARGETS
        assert side["version"] == "ruff 0.16.7"
    digest = sha256(b"Too many nested blocks (4 > 3)").hexdigest()
    rows = [(name, "PLR1702", 9, 5, 13, 29, digest) for name in TARGETS]
    for key in ("added", "existing", "removed"):
        expected = rows if group == key else []
        hits = filter(_block, result[key])
        assert list(hits) == expected
    for name in result["candidate"]["targets"]:  # D4 still needs if -> for -> f(g(x)).
        path = tmp_path / "candidate" / name
        actual = path.read_text()
        assert actual == after


@pytest.mark.parametrize("case", list(FAULTS))
def test_incomplete(tmp_path, monkeypatch, case):
    fault = FAULTS[case]
    after = {"empty": "", "syntax": "def invalid(:\n"}.get(case, FULL)
    result = _compare(tmp_path, monkeypatch, FULL, after, fault)
    assert result["status"] == "INCOMPLETE"
    assert result["reason"] == fault[2]
