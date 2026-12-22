from functools import partial
from importlib import import_module
from operator import itemgetter
from pathlib import Path

import pytest

CODE, COPY = "app.py", "copy.py"
BODY = "flag = 1\ndef edit():\n    return 1\ndef keep():\n    return 2\n"
TEST = "test_example.py"
OLD, NEW = "original", "pkg/moved"


def _atom(name, files, kind="product", budget=30):
    return dict(id=name, type=kind, files=files, budget=budget, paths=["A4"])


def _tree(git):
    git("add", "-A")
    return git("write-tree")


def _edge(git, parent, atom):
    tree = _tree(git)
    commit = git("commit-tree", tree, "-p", parent, "-m", atom["id"])
    return dict(parent=parent, tree=tree, commit=commit, atom=atom)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    tools = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(tools)
    helper = import_module("case_02")
    scope = import_module("scope")
    assert Path(helper.__file__) == tools / "cases/case_02.py"
    assert Path(scope.__file__) == tools / "scope.py"
    git = partial(helper._git, tmp_path, "-c", "user.name=Sample", "-c", "user.email=a@example.org")
    git("init", "-q", "--template=")
    (tmp_path / TEST).write_text("before\n")
    (tmp_path / CODE).write_text(BODY)
    (tmp_path / OLD).write_text("relocate\n")
    start = git("commit-tree", _tree(git), "-m", "Seed")
    return git, start, partial(scope.compare, str(tmp_path))


def test_distinct_grants(sample, tmp_path):
    git, start, compare = sample
    (tmp_path / CODE).write_text(BODY.replace("return 1", "return 3"))
    (tmp_path / COPY).write_text(BODY)
    source = {CODE: ["edit"]}
    both = source | {COPY: ["*"]}
    two = _atom("B", {"extra": ["*"]})
    edge = _edge(git, start, _atom("A", both))
    (tmp_path / "extra").write_text("new\n")
    tree = _tree(git)
    base = dict(start=start, parent=edge["commit"])
    result = compare(base, tree, [edge], two)
    assert result["status"] == "OK"
    first, second = result["steps"]
    assert (first["atom"], second["atom"]) == ("A", "B")
    assert (first["lines"], second["lines"], result["cumulative_lines"]) == (7, 1, 8)
    modify, copy = first["changes"]
    assert (modify["kind"], copy["kind"], copy["old"], copy["new"]) == ("M", "C", CODE, COPY)
    assert result["cumulative"] == first["changes"] + second["changes"]
    missing = dict(edge, atom=_atom("A", source))
    denied = compare(base, tree, [missing], two)
    assert denied["status"] == "REJECT"
    first, second = denied["steps"]
    assert first["issues"] == [("REJECT", COPY, "file")]
    swapped = compare(base, tree, [dict(edge, atom=two)], edge["atom"])
    assert swapped["status"] == "REJECT"
    first, second = swapped["steps"]
    assert first["issues"] == [("REJECT", CODE, "file"), ("REJECT", COPY, "file")]
    assert second["issues"] == [("REJECT", "extra", "file")]


def test_withdrawal(sample, tmp_path):
    git, start, compare = sample
    path = tmp_path / TEST
    path.write_text("after\n")
    files = {TEST: ["*"]}
    bad = _edge(git, start, _atom("A", files))
    path.write_text("before\n")
    undo = _edge(git, bad["commit"], _atom("B", files, "test"))
    undo["ruling"] = "withdraw"
    base = dict(start=start, parent=undo["commit"])
    candidate = _atom("C", {CODE: ["*"]})
    result = compare(base, _tree(git), [bad, undo], candidate)
    assert result["status"] == "REJECT"
    assert result["cumulative"] == []
    first, second, current = result["steps"]
    assert first["commit"] == bad["commit"]
    assert first["issues"] == [("REJECT", TEST, "type")]
    assert second["commit"] == undo["commit"]
    assert second["ruling"] == "withdraw"
    assert second["status"] == current["status"] == "OK"


@pytest.mark.parametrize("missing,kept", [(OLD, NEW), (NEW, OLD)])
def test_paths(sample, tmp_path, missing, kept):
    git, start, compare = sample
    (tmp_path / "pkg").mkdir()
    (tmp_path / OLD).rename(tmp_path / NEW)
    (tmp_path / TEST).unlink()
    files = {kept: ["*"]}
    expected = {("REJECT", path, "file") for path in (missing, TEST, "added")}
    (tmp_path / "test/agent_checks").mkdir(parents=True)
    (tmp_path / "added").write_text("new")
    for name in ("pyproject.toml", "test/agent_checks/check.py", "doc.md", "uv.lock"):
        path = tmp_path / name
        path.write_text(name)
        files[name] = ["*"]
        expected.add(("REJECT", name, "type"))
    result = compare(dict(start=start, parent=start), _tree(git), [], _atom("A", files))
    assert result["status"] == "REJECT"
    step, = result["steps"]
    changes = set(map(itemgetter("kind", "old", "new"), step["changes"]))
    assert {("R", OLD, NEW), ("A", "added", "added"), ("D", TEST, TEST)} <= changes
    assert set(step["issues"]) == expected


@pytest.mark.parametrize("kind,after", [("M", "100755"), ("T", "120000")])
def test_modes(sample, tmp_path, kind, after):
    git, start, compare = sample
    path = tmp_path / CODE
    if kind == "M":
        path.chmod(0o755)
    else:
        path.unlink()
        path.symlink_to(OLD)
    atom = _atom("A", {CODE: ["*"]})
    mode = compare(dict(start=start, parent=start), _tree(git), [], atom)
    assert mode["status"] == "BLOCKED"
    step, = mode["steps"]
    assert step["issues"] == [("BLOCKED", CODE, "mode")]
    change, = step["changes"]
    assert (change["kind"], change["after"]) == (kind, after)


def test_limits(sample, tmp_path):
    git, start, compare = sample
    check = partial(compare, dict(start=start, parent=start))
    path = tmp_path / CODE
    cases = [("REJECT", "return 2", 5, "keep"), ("BLOCKED", "flag = 1", 1, None)]
    atom = _atom("A", {CODE: ["edit"]})
    before = f"{start}:{CODE}"
    for status, text, line, owner in cases:
        body = BODY.replace(text, text + "0")
        path.write_text(body)
        tree = _tree(git)
        result = check(tree, [], atom)
        assert result["status"] == status
        step, = result["steps"]
        after = f"{tree}:{CODE}"
        blobs = git("rev-parse", before, after)
        old, new = blobs.splitlines()
        first = status, CODE, "symbol", old, line, owner
        second = status, CODE, "symbol", new, line, owner
        assert step["issues"] == [first, second]
    restricted = _atom("A", {CODE: ["*"]}, budget=1)
    limit = check(tree, [], restricted)
    assert limit["status"] == "BLOCKED"
    step, = limit["steps"]
    assert step["issues"] == [("BLOCKED", None, "budget")]


def test_history_errors(sample):
    git, start, compare = sample
    atom = _atom("A", {CODE: ["*"]})
    edge = _edge(git, start, atom)
    tree, child = edge["tree"], edge["commit"]
    side = git("commit-tree", tree, "-p", start, "-m", "Side")
    merge = git("commit-tree", tree, "-p", child, "-p", side, "-m", "Merge")
    result = compare(dict(start=start, parent=merge), tree, [], atom)
    assert result == dict(status="BLOCKED", reason="nonlinear history", steps=[])
    result = compare(dict(start=child, parent=start), tree, [], atom)
    assert result == dict(status="BLOCKED", reason="not ancestor", steps=[])
    result = compare(dict(start=start, parent=child), tree, [], atom)
    assert result == dict(status="BLOCKED", reason="history length", steps=[])
    result = compare(dict(start=start, parent=child), "0" * 40, [edge], atom)
    assert result["status"] == "INCOMPLETE"
    assert result["reason"] == "Git" and result["code"] != 0
