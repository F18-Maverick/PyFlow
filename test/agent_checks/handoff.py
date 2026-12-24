"""Validate a single dispatch against the reviewer's independently pinned record."""

import json
from hashlib import sha256
from pathlib import Path
from time import time

_ROLES = {"self": "child", "review": "main", "business": "main"}
_BUSINESS_RECORDS = 3


class _Blocked(Exception):
    """Describe the invalid field without echoing the input."""


def _require(condition, reason):
    if not condition:
        raise _Blocked(reason)


def _unique(pairs):
    fields = dict(pairs)
    _require(len(fields) == len(pairs), "duplicate JSON field")
    return fields


def _fields(data, name, keys):
    _require(isinstance(data, dict), name)
    expected = keys.split()
    missing = set(expected).difference(data)
    details = ", ".join(sorted(missing))
    _require(not missing, f"{name} missing {details}")
    _require(len(data) == len(expected), f"{name} unexpected field")


def _text(value, name):
    _require(isinstance(value, str), name)
    _require(value.strip(), name)


def _refs(values, name):
    _require(isinstance(values, list), name)
    for value in values:
        _text(value, name)


def _integer(value, name, minimum=1):
    _require(type(value) is int, name)
    _require(value >= minimum, name)


def _absolute(value, name):
    _text(value, name)
    location = Path(value).resolve()
    _require(str(location) == value, name)
    return location


def _dispatch(approved, job):
    _fields(approved, "approved", "job sha256 versions base atom")
    _fields(job, "job", "role action repo output run previous card")
    _require(approved["job"] == job, "dispatch conflict")
    action = job["action"]
    _require(action in _ROLES, "action")
    _require(job["role"] == _ROLES[action], "role")
    _text(job["run"], "run")
    previous = job["previous"]
    _refs(previous, "previous")
    count = len(set(previous))
    _require(count == len(previous), "duplicate previous")
    if action == "business":
        _require(count == _BUSINESS_RECORDS, "previous")
    repo = _absolute(job["repo"], "repo")
    _require(repo.is_dir(), "repo")
    output = _absolute(job["output"], "output")
    path = _absolute(job["card"], "card")
    if output.is_relative_to(repo):
        raise _Blocked("output inside repo")
    if path.is_relative_to(repo):
        raise _Blocked("card inside repo")
    _require(path.is_file(), "card")
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    _require(digest == approved["sha256"], "card digest conflict")
    return json.loads(raw, object_pairs_hook=_unique), repo


def _versions(card, approved):
    versions = card["versions"]
    source = "confirmed_scope" if "confirmed_scope" in versions else "requirements"
    _fields(versions, "versions", f"{source} plan rules tools inputs")
    base = card["base"]
    _fields(base, "base", "start parent")
    identifiers = versions | base
    for name, value in identifiers.items():
        _text(value, name)
    _require(versions == approved["versions"], "versions conflict")
    _require(base == approved["base"], "base conflict")


def _relative(repo, value):
    _text(value, "path")
    path = Path(value)
    _require(path.parts, "empty path")
    _require(not path.anchor, "absolute path")
    _require(".." not in path.parts, "path traversal")
    _require(str(path) == value, "noncanonical path")
    resolved = (repo / path).resolve()
    _require(resolved.is_relative_to(repo), "path outside repo")


def _atom(atom, repo, selected):
    _fields(atom, "atom", "id type files budget paths")
    _text(atom["id"], "id")
    _require(atom["id"] == selected, "atom conflict")
    _text(atom["type"], "type")
    _integer(atom["budget"], "budget")
    _refs(atom["paths"], "paths")
    _require(atom["paths"], "paths")
    files = atom["files"]
    _require(isinstance(files, dict), "files")
    _require(files, "files")
    for path, symbols in files.items():
        _relative(repo, path)
        _refs(symbols, "symbols")
        _require(symbols, "symbols")
        whole = "*" in symbols
        explicit = symbols == ["*"]
        _require(whole == explicit, "whole file")


def _verification(data, repo):
    _fields(data, "verification", "nodes reason counterexamples observations timeout evidence")
    _integer(data["timeout"], "timeout")
    _text(data["evidence"], "evidence")
    for key in ("counterexamples", "observations"):
        _refs(data[key], key)
        _require(data[key], key)
    nodes = data["nodes"]
    _refs(nodes, "nodes")
    reason = data["reason"]
    if nodes:
        _require(reason == "", "reason")
    else:
        _text(reason, "reason")
    for node in nodes:
        path, _, test = node.partition("::")
        _relative(repo, path)
        _text(test, "node")
        prefix = path[0]
        _require(prefix not in "-@", "node option")


def _authorization(approval, history, atom):
    _fields(approval, "approval", "record scope stop expires")
    _text(approval["record"], "record")
    _require(approval["scope"] == atom, "scope conflict")
    _text(approval["stop"], "stop")
    _integer(approval["expires"], "expires")
    _require(approval["expires"] > time(), "expired")
    _fields(history, "history", "approvals pending repairs rulings")
    _refs(history["approvals"], "approvals")
    _require(approval["record"] in history["approvals"], "approval conflict")
    _require(history["pending"] == [], "pending")
    _integer(history["repairs"], "repairs", 0)
    _refs(history["rulings"], "rulings")


def validate(approved=None, job=None):
    """Check one job without executing any reviewed code."""
    try:
        card, repo = _dispatch(approved, job)
        _fields(card, "card", "schema approval versions base atom verification history")
        schema = card["schema"]
        _integer(schema, "schema")
        _require(schema == 1, "schema")
        _versions(card, approved)
        _atom(card["atom"], repo, approved["atom"])
        _verification(card["verification"], repo)
        _authorization(card["approval"], card["history"], approved["atom"])
    except _Blocked as error:
        return {"status": "BLOCKED", "reason": str(error)}
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError):
        return {"status": "BLOCKED", "reason": "unreadable input"}
    return {"status": "OK", "atom": approved["atom"]}
