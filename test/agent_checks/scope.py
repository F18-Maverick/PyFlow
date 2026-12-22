"""Check every approved edge and the uncommitted candidate before reporting net impact."""

import ast
import re
from functools import partial
from subprocess import CalledProcessError, TimeoutExpired

import handoff
import snapshot
from handoff import _require, _text

_DIFF = ("diff", "--no-ext-diff", "--no-textconv")
_DEFS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_HUNKS = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
_CONFIG = ("pyproject.toml", "uv.lock", "setup.py", "setup.cfg", ".readthedocs.yml")
_ORDER = ("OK", "BLOCKED", "INCOMPLETE", "REJECT")


def _reader(repo, base, tree):
    env = snapshot._ENV
    if isinstance(tree, dict):
        status = tree["status"]
        _require(status == "OK", "snapshot")
        observed = dict(start=tree["start"], parent=tree["parent"])
        _require(observed == base, "snapshot base")
        path = handoff._absolute(tree["candidate"], "candidate")
        output = path.parent
        outside = output.is_relative_to(repo)
        _require(not outside, "output inside repo")
        source = snapshot._source(repo, base)
        env = dict(env, GIT_DIR=str(output), GIT_ALTERNATE_OBJECT_DIRECTORIES=source[1])
        tree = tree["tree"]
    git = partial(snapshot._git, repo, env)
    objects = ((base["start"], "commit"), (base["parent"], "commit"), (tree, "tree"))
    for oid, kind in objects:
        valid = re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", oid)
        _require(valid, "object id")
        actual = git("cat-file", "-t", oid)
        _require(actual == kind, "object type")
    return git, tree


def _history(git, base, approvals):
    previous = base["start"]
    parent = base["parent"]
    log = git("log", "--reverse", "--format=%H %T %P", f"{previous}..{parent}", "--")
    rows = log.splitlines()
    history = []
    for row in rows:
        commit, tree, *parents = row.split()
        expected_parents = [previous]
        _require(parents == expected_parents, "nonlinear history")
        edge = commit, tree, previous
        history.append(edge)
        previous = commit
    _require(previous == parent, "not ancestor")
    _require(len(rows) == len(approvals), "history length")
    for actual, grant in zip(history, approvals, strict=True):
        expected = grant["commit"], grant["tree"], grant["parent"]
        _require(actual == expected, "approval mismatch")
        if "ruling" in grant:
            ruling = grant["ruling"]
            _text(ruling, "ruling")


def _changes(git, left, right):
    raw = git(*_DIFF, "--raw", "-z", "-M", "-C", "--no-abbrev", left, right, "--")
    fields = iter(raw.split("\0"))
    changes = []
    for row in fields:
        if not row:
            break
        before, after, source, target, status = row.split()
        kind = status[0]
        old = next(fields)
        new = next(fields) if kind in "CR" else old
        before = before.removeprefix(":")
        item = dict(kind=kind, old=old, new=new, before=before, after=after,
                    source=source, target=target)
        changes.append(item)
    return changes


def _lines(git, left, right):
    # V0 counts the full cost of copies independently of Git's -C classification.
    raw = git(*_DIFF, "--numstat", "-z", left, right, "--")
    fields = iter(raw.split("\0"))
    total = 0
    for row in fields:
        if not row:
            break
        added, removed, path = row.split("\t", 2)
        if not path:
            next(fields)
            next(fields)
        if added == "-":
            return None
        total += int(added)
        total += int(removed)
    return total


def _owners(node, owners, prefix=""):
    if isinstance(node, _DEFS):
        name = prefix + node.name
        start, end = node.lineno, node.end_lineno
        decorators = node.decorator_list
        if decorators:
            first = decorators[0]
            start = first.lineno
        lines = range(start, end + 1)
        for line in lines:
            owners[line] = name
        prefix = name + "."
    for child in ast.iter_child_nodes(node):
        _owners(child, owners, prefix)


def _ranges(change, git):
    if change["kind"] != "M":
        return None, None
    source, target = change["source"], change["target"]
    patch = git(*_DIFF, "-U0", source, target)
    old, new = [], []
    for a, b, c, d in _HUNKS.findall(patch):
        before, after = (a, b), (c, d)
        old.append(before)
        new.append(after)
    return old, new


def _symbols(git, oid, spans):
    body = git("cat-file", "blob", oid)
    owners = {}
    _owners(ast.parse(body), owners)
    if spans is None:
        rows = body.splitlines()
        length = max(1, len(rows))
        spans = [(1, length)]
    lines = []
    for start, count in spans:
        first = int(start)
        size = int(count or 1)
        last = first + size
        lines.extend(range(first, last))
    for line in lines:
        name = owners.get(line)
        yield line, name


def _role(path):
    if path.startswith("test/agent_checks/cases/"):
        return "test"
    if path.startswith("test/agent_checks/"):
        return "tool"
    config = path.startswith((".github/workflows/", "requirements"))
    if config or path in _CONFIG:
        return "config"
    _, _, basename = path.rpartition("/")
    nested = basename.startswith("test_") or basename.endswith("_test.py")
    tests = path.startswith(("test/", "tests/"))
    if tests or nested or basename == "conftest.py":
        return "test"
    document = path.endswith((".md", ".rst"))
    guide = path.startswith(("docs/", "README"))
    if document or guide:
        return "docs"
    return "product"


def _scope(atom, path, issues):
    record = issues.append
    roles = {"product", "docs", "test", "config", "tool"}
    kind = atom["type"]
    allowed = atom["files"].get(path)
    if not allowed:
        record(("REJECT", path, "file"))
        return None
    if kind not in roles:
        record(("BLOCKED", path, "type"))
    role = _role(path)
    if kind in roles and kind != role:
        record(("REJECT", path, "type"))
    if allowed == ["*"]:
        return None
    python = path.endswith(".py")
    if not python:
        record(("BLOCKED", path, "ownership"))
        return None
    return allowed


def _inspect(git, atom, change, issues):
    record = issues.append
    old, new = change["old"], change["new"]
    before, after = change["before"], change["after"]
    kind = change["kind"]
    allowed = _scope(atom, new, issues)
    original = None if kind == "C" else allowed
    if kind == "R":
        original = _scope(atom, old, issues)
    if before != after and kind not in "AD":
        record(("BLOCKED", new, "mode"))
    if not (allowed or original):
        return
    left, right = _ranges(change, git)
    if left == []:
        record(("BLOCKED", new, "ownership"))
        return
    source = old, change["source"], left
    target = new, change["target"], right
    if original and kind != "A":
        _locations(git, source, original, issues)
    if allowed and kind != "D":
        _locations(git, target, allowed, issues)


def _locations(git, side, allowed, issues):
    path, oid, spans = side
    try:
        locations = list(_symbols(git, oid, spans))
    except SyntaxError:
        finding = "INCOMPLETE", path, "syntax", oid
        issues.append(finding)
        return
    for line, name in locations:
        if name in allowed:
            continue
        status = "BLOCKED" if name is None else "REJECT"
        finding = status, path, "symbol", oid, line, name
        issues.append(finding)


def _step(git, grant):
    atom = grant["atom"]
    parent, tree = grant["parent"], grant["tree"]
    changes = _changes(git, parent, tree)
    issues = []
    for change in changes:
        _inspect(git, atom, change, issues)
    lines = _lines(git, parent, tree)
    budget = atom["budget"]
    if lines is None or lines > budget:
        issue = "BLOCKED", None, "budget"
        issues.append(issue)
    statuses = [item[0] for item in issues]
    status = max(statuses, key=_ORDER.index, default="OK")
    return dict(parent=parent, commit=grant["commit"], tree=tree, atom=atom["id"],
                changes=changes, lines=lines, issues=issues, status=status,
                ruling=grant.get("ruling"))


def _review(root, git, grants, steps):
    for grant in grants:
        current = grant["atom"]
        handoff._atom(current, root, current["id"])
        result = _step(git, grant)
        steps.append(result)


def compare(repo, base, tree, approvals, atom):
    """Compare exact Git identities, ordered grants and a tree ID or freeze record."""
    steps, result = [], {}
    status = "OK"
    try:
        root = handoff._absolute(repo, "repo")
        handoff._fields(base, "base", "start parent")
        git, tree = _reader(root, base, tree)
        _history(git, base, approvals)
        candidate = dict(parent=base["parent"], commit=None, tree=tree, atom=atom)
        grants = approvals + [candidate]
        _review(root, git, grants, steps)
        result["cumulative"] = _changes(git, base["start"], tree)
        result["cumulative_lines"] = _lines(git, base["start"], tree)
    except handoff._Blocked as error:
        status = "BLOCKED"
        result["reason"] = str(error)
    except CalledProcessError as error:
        status = "INCOMPLETE"
        result.update(reason="Git", code=error.returncode)
    except (KeyError, TypeError, IndexError):
        status = "BLOCKED"
        result["reason"] = "approval"
    except (OSError, TimeoutExpired, ValueError, StopIteration, RuntimeError):
        status = "INCOMPLETE"
        result["reason"] = "comparison failed"
    statuses = [step["status"] for step in steps]
    statuses.append(status)
    return dict(result, status=max(statuses, key=_ORDER.index), steps=steps)
