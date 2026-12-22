"""Compare pinned Ruff diagnostics. D4 must independently check both full target lists."""

import re
from collections import Counter
from functools import partial
from hashlib import sha256
from json import dump, loads
from pathlib import Path

import handoff
import static_scan
from handoff import _require

_D1 = "D100 D101 D102 D103 D104 D105 D106 D107".split()
_FLAGS = {
    "linter.preview = enabled",
    "linter.explicit_preview_rules = true",
    "linter.pylint.max_nested_blocks = 3",
}


class _Changed(Exception):
    """The static command changed the reviewed snapshot."""


def _run(snapshot, environment, timeout, runs, tool, **options):
    record, output, errors = static_scan._capture(snapshot, environment, tool, timeout, **options)
    runs.append(record)
    if record["source"] == "changed":
        raise _Changed
    allowed = (0, 1) if tool == "ruff-scan" else (0,)
    _require(record["code"] in allowed, tool)
    _require(record["raw"] == record["code"], "raw status")
    _require(not errors, "Ruff stderr")
    return output.decode()


def _settings(output, src, name, environment):
    lines = output.splitlines()
    resolved = f'Resolved settings for: "{src}/{name}"'
    config = f'Settings path: "{environment}/tools/pyproject.toml"'
    header = lines[:2]
    _require(header == [resolved, config], "representative or config")
    _require(_FLAGS.issubset(lines), "preview or limit")
    rules = output.split("linter.rules.enabled = [")[1]
    enabled, end, _ = rules.partition("\n]")
    _require(end and "too-many-nested-blocks (PLR1702)," in enabled, "PLR1702")
    active = re.findall(r"\((D1\d\d)\)", enabled)
    _require(active == _D1, "D1")
    ignores = output.split("linter.per_file_ignores = {")[1]
    block, closing, _ = ignores.partition("\n}")
    patterns = re.findall(r'absolute_matcher = "(.*?)"', block)
    test = f"{src}/test/**"
    _require(patterns == [test], "ignore paths")
    _require('basename_matcher = "test/**"\nnegated = false' in block, "test glob")
    codes = re.findall(r"\((\w+)\)", block)
    _require(closing and codes == _D1, "test D1")


def _position(value):
    row, column = value["row"], value["column"]
    handoff._integer(row, "row")
    handoff._integer(column, "column")
    return row, column


def _diagnostic(hit, src, files):
    path = hit["filename"]
    _require(path in files, "unknown diagnostic target")
    name = Path(path).relative_to(src)
    code = hit["code"]
    handoff._text(code, "syntax or rule")
    _require(re.fullmatch("[A-Z]+[0-9]+", code), "syntax or rule")
    start = _position(hit["location"])
    end = _position(hit["end_location"])
    _require(start <= end, "span")
    message = hit["message"]
    handoff._text(message, "message")
    encoded = message.encode()
    digest = sha256(encoded).hexdigest()
    return str(name), code, *start, *end, digest


def _side(snapshot, environment, timeout, side):
    src = Path(snapshot)
    runs = side["runs"]
    run = partial(_run, snapshot, environment, timeout, runs)
    version = run("ruff-version").strip()
    _require(version == "ruff 0.16.7", "version")
    side["version"] = version
    listing = run("ruff-files")
    files = listing.splitlines()
    targets = re.findall(r"^.*\.py$", listing, re.MULTILINE)
    paths = src.rglob("*.py")
    expected = sorted(map(str, paths))
    _require(expected, "empty scan")
    _require(sorted(targets) == expected, "coverage")
    representatives = {}
    names = []
    for path in map(Path, expected):
        relative = path.relative_to(src)
        name = str(relative)
        names.append(name)
        representatives[path.parent] = name
    side["targets"] = names
    side["settings"] = sorted(representatives.values())
    for name in side["settings"]:
        output = run("ruff-settings", file=name)
        _settings(output, src, name, environment)
    raw = run("ruff-scan")
    hits = loads(raw, object_pairs_hook=handoff._unique)
    _require(isinstance(hits, list), "scan format")
    code = runs[-1]["raw"]
    _require(bool(hits) == code, "scan status")
    entries = (_diagnostic(hit, src, files) for hit in hits)
    return Counter(entries)


def _output(base, candidate, environment, evidence):
    for value in (base, candidate):
        src = handoff._absolute(value, "snapshot")
        static_scan._outside(src, environment)
        folder = static_scan._outside(src, evidence)
    _require(base != candidate, "same snapshot")
    used = any(folder.iterdir())
    _require(not used, "reused evidence")
    return folder / "ruff.json"


def _check(result, base, candidate, environment, timeout):
    left = _side(base, environment, timeout, result["base"])
    right = _side(candidate, environment, timeout, result["candidate"])
    same, added, removed = left & right, right - left, left - right
    result["existing"] = sorted(same.elements())
    result["added"] = sorted(added.elements())
    result["removed"] = sorted(removed.elements())
    # A different project configuration requires its own separate V4 verification.
    original = Path(base) / "pyproject.toml"
    local = Path(candidate) / "pyproject.toml"
    config = Path(environment) / "tools/pyproject.toml"
    has_config = original.exists() or local.exists()
    if has_config:
        handoff._relative(local.parent, "pyproject.toml")
        actual = local.read_bytes()
        pinned = config.read_bytes()
        _require(actual == pinned, "candidate config")
    codes = [item[1] for item in result["added"]]
    result["status"] = "REVIEW" if "PLR1702" in codes else "OK"


def compare(base, candidate, environment, evidence, timeout=120):
    """Collect both sides using one approved environment and a fresh evidence directory."""
    result = dict(base=dict(runs=[]), candidate=dict(runs=[]), status="INCOMPLETE")
    try:
        path = _output(base, candidate, environment, evidence)
        _check(result, base, candidate, environment, timeout)
        with open(path, "x") as stream:
            dump(result, stream)
    except _Changed:
        result.update(status="REJECT", reason="snapshot changed")
    except handoff._Blocked as error:
        result["reason"] = str(error)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError):
        result.update(status="INCOMPLETE", reason="incomplete evidence")
    return result
