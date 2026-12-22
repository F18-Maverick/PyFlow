"""Locate candidate Python risks with the approved external Semgrep rules."""

from ast import parse
from difflib import SequenceMatcher
from functools import partial
from hashlib import sha256
from json import dump, loads
from pathlib import Path
from re import findall, search

import static_scan
from handoff import _Blocked, _fields, _integer, _require, _text, _unique
from ruff_scan import _Changed, _output

_RULES = Path(__file__).parent / "rules/python.yml"
_DIGEST = "9c2b449bbcbd481e9b3d6fe4b472360cf30bbb42a5a77ea8fa6a090f04e5be00"
_IDS = ["direct-send", "allow-extra", "test-skip", "assertion-risk"]
_VERSION = "1.190.0"


def _digest(path):
    data = path.read_bytes()
    return sha256(data).hexdigest()


def _run(capture, side, tool, **options):
    record, output, errors = capture(tool=tool, **options)
    side["runs"].append(record)
    checks = record["source"], record["packages"]
    if "changed" in checks:
        raise _Changed
    _require(checks == ("same", "same"), "integrity")
    code = record["code"]
    _require(code == record["raw"] in (0, 1), tool)
    path = Path(record["evidence"]) / "snapshot_manifest.before"
    stamp = _digest(path)
    before = side.setdefault("manifest", stamp)
    _require(before == stamp, "snapshot mismatch")
    return code, output, errors


def _point(position, lines):
    row, col = position["line"], position["col"]
    _integer(row, "line")
    _integer(col, "column")
    length = len(lines[row - 1])
    _require(col <= length + 1, "column")
    return row, col


def _hit(hit, src, files):
    path = src / hit["path"]
    name = str(path.relative_to(src))
    lines = files[name]
    identifier = hit["check_id"]
    _text(identifier, "rule")
    rule = identifier.split(".")[-1]
    _require(rule in _IDS, "unknown rule")
    start = _point(hit["start"], lines)
    end = _point(hit["end"], lines)
    _require(start < end, "span")
    return [name, rule, *start, *end]


def _report(output, errors, src, side, code):
    report = loads(output, object_pairs_hook=_unique)
    _require(report["version"] == _VERSION, "scan version")
    _require(report["errors"] == [], "scan errors")
    disabled = report.get("skipped_rules")
    _require(not disabled, "skipped rules")
    (count,) = findall(rb"Rules run: (\d+)", errors)
    _require(int(count) == len(_IDS), "rule count")
    paths = report["paths"]
    excluded = paths.get("skipped")
    _require(not excluded, "skipped targets")
    scanned = [src / value for value in paths["scanned"]]
    expected = [src / name for name in side["targets"]]
    _require(sorted(scanned) == sorted(expected), "coverage")
    results = report["results"]
    _require(isinstance(results, list), "results")
    _require(bool(results) == code, "scan status")
    return results


def _scan(src, capture, side):
    run = partial(_run, capture, side)
    code, version, _ = run("semgrep-version")
    _require(code == 0, "version status")
    text = version.decode()
    side["version"] = text.strip()
    _require(side["version"] == _VERSION, "version")
    names = []
    for path in src.rglob("*.py"):
        relative = path.relative_to(src)
        names.append(str(relative))
    side["targets"] = sorted(names)
    _require(names, "empty scan")
    rules = str(_RULES)
    static_scan._outside(src, rules)
    _require(_digest(_RULES) == _DIGEST, "rules")
    code, output, errors = run("semgrep-scan", rules=rules, targets=side["targets"])
    _require(_digest(_RULES) == _DIGEST, "rules")
    results = _report(output, errors, src, side, code)
    files = {}
    for name in side["targets"]:
        path = src / name
        data = path.read_bytes()
        parse(data)
        ignored = search(rb"(?i)#.*\bnosem(?:grep)?\b", data)
        _require(not ignored, "suppression")
        files[name] = data.split(b"\n")
    hits = [_hit(item, src, files) for item in results]
    side["hits"] = sorted(hits)
    return files


def _project(hit, before, after, blocks):
    name, rule, start, col, end, last = hit
    if name not in blocks:
        target = after.get(name, [])
        matcher = SequenceMatcher(None, before[name], target, autojunk=False)
        blocks[name] = matcher.get_matching_blocks()
    for left, right, size in blocks[name]:
        stop = left + size
        if left < start <= end <= stop:
            break
    else:
        return None
    shift = right - left
    return [name, rule, start + shift, col, end + shift, last]


def _compare(result, before, after, confirmed):
    blocks, existing = {}, []
    removed = list(result["base"]["hits"])
    candidate = result["candidate"]
    added = candidate["hits"].copy()
    for old in result["base"]["hits"]:
        current = _project(old, before, after, blocks)
        if current not in added:
            continue
        existing.append(current)
        added.remove(current)
        removed.remove(old)
    result.update(added=added, existing=existing, removed=removed)
    if confirmed is None:
        return "REVIEW" if added else "OK"
    _fields(confirmed, "confirmation", "candidate version ruling hit")
    _require(confirmed["candidate"] == candidate["manifest"], "candidate")
    _require(confirmed["version"] == _VERSION, "version")
    _text(confirmed["ruling"], "ruling")
    hit = confirmed["hit"]
    _require(hit in added, "missing finding")
    _require(hit[1] == "direct-send", "bypass")
    result["confirmed"] = confirmed
    return "REJECT"


def compare(base, candidate, environment, evidence, timeout=120, **options):
    """Use only review-side confirmation tied to a particular candidate and new send."""
    result = dict(status="INCOMPLETE", rules=_IDS[:], base=dict(runs=[]), candidate=dict(runs=[]))
    capture = partial(static_scan._capture, environment=environment, timeout=timeout)
    try:
        confirmed = options.pop("confirmed", None)
        _require(not options, "unknown option")
        output = _output(base, candidate, environment, evidence)
        before = _scan(Path(base), partial(capture, base), result["base"])
        after = _scan(Path(candidate), partial(capture, candidate), result["candidate"])
        result["status"] = _compare(result, before, after, confirmed)
        path = output.with_name("patterns.json")
        with open(path, "x") as stream:
            dump(result, stream)
    except _Changed:
        result.update(status="REJECT", reason="scan inputs changed")
    except _Blocked as error:
        result["reason"] = str(error)
    except (OSError, ValueError, TypeError, SyntaxError, KeyError, IndexError, RuntimeError):
        result.update(status="INCOMPLETE", reason="incomplete evidence")
    return result
