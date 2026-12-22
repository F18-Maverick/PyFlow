"""Check jscpd's native new-only report against a fresh, read-only baseline."""

from functools import partial
from json import dump, loads
from re import MULTILINE, findall, fullmatch, sub

import static_scan
from handoff import _absolute, _Blocked, _integer, _require, _unique

_MIN_LINES = 5
_SCHEMA = 2
_SITE = r"(.+\.py) \[(\d+):\d+ - (\d+):\d+\]"
_PAIR = rf"^Clone found \(python\) \[NEW\]\n - {_SITE} \(.+\)\n   {_SITE}$"
_ROW = r"^│ python +│ +(\d+) +│ +(\d+) +│ +\d+ +│ +(\d+) +│"


class _Changed(Exception):
    """A source snapshot or the external baseline changed."""


def _targets(src, side):
    product = list(src.glob("PyFlow/**/*.py"))
    tests = list(src.glob("test/**/*.py"))
    _require(product and tests, "missing directory")
    lengths, excluded = {}, {}
    for path in product + tests:
        relative = path.relative_to(src)
        name = str(relative)
        static_scan._target(src, name)
        data = path.read_bytes()
        lines = data.splitlines()
        count = len(lines)
        if count < _MIN_LINES:
            excluded[name] = "fewer than 5 lines"
        else:
            lengths[name] = count
    side.update(targets=sorted(lengths), excluded=excluded)
    _require(lengths, "empty scan")
    return lengths


def _site(lengths, name, start, end):
    first, last = int(start), int(end)
    _require(0 < first <= last <= lengths[name], "span")
    return name, first, last


def _report(output, lengths, side):
    report = sub(r"\x1b\[[0-9;]*m", "", output.decode())
    (row,) = findall(_ROW, report, MULTILINE)
    files, lines, total = map(int, row)
    side.update(files=files, lines=lines, total=total)
    expected = sum(lengths.values())
    _require(files == len(lengths), "coverage")
    _require(lines == expected, "line count")
    pairs = []
    for first, start, end, second, begin, stop in findall(_PAIR, report, MULTILINE):
        left = _site(lengths, first, start, end)
        right = _site(lengths, second, begin, stop)
        pairs.append(left + right)
    count = len(pairs)
    title = f"Found {count} clones ({count} new)." if count else "Found 0 clones."
    _require(title in report, "clone summary")
    markers = report.count("Clone found")
    _require(count == markers <= total, "clone positions")
    return sorted(pairs)


def _seal(path, count):
    raw = path.read_bytes()
    obj = loads(raw, object_pairs_hook=_unique)
    _require(obj["version"] == _SCHEMA, "baseline format")
    fingerprints = obj["fingerprints"]
    _require(isinstance(fingerprints, dict), "fingerprints")
    for key, value in fingerprints.items():
        _require(fullmatch("[0-9a-f]{16}", key), "fingerprint")
        _integer(value, "frequency")
    total = sum(fingerprints.values())
    _require(total == count, "baseline count")
    path.chmod(0o444)
    stamp = path.stat().st_ctime_ns
    return path, (raw, stamp)


def _run(capture, side, tool, seal=None, **options):
    record, output, errors = capture(tool=tool, **options)
    side["runs"].append(record)
    if record["source"] == "changed":
        raise _Changed("snapshot changed")
    if seal:
        path, expected = seal
        content = path.read_bytes()
        metadata = path.stat()
        current = content, metadata.st_ctime_ns
        if current != expected:
            raise _Changed("baseline changed")
    code = record["code"]
    _require(code == record["raw"], "raw status")
    return code, output, errors.decode()


def _scan(src, capture, side, path, seal=None):
    run = partial(_run, capture, side)
    code, version, errors = run("jscpd-version")
    _require((code, version, errors) == (0, b"jscpd 5.4.4\n", ""), "version")
    side["version"] = "jscpd 5.4.4"
    lengths = _targets(src, side)
    tool = "clones-next" if seal else "clones-base"
    code, output, errors = run(tool, seal, clones=str(path))
    pairs = _report(output, lengths, side)
    count = len(pairs)
    added = count if seal else 0
    _require(code == bool(added), "clone status")
    if seal:
        message = f"ERROR: jscpd found {count} new clones not in the baseline (allowed: 0)\n"
        expected = message if count else ""
        _require(errors == expected, "new clone diagnostic")
    else:
        total = side["total"]
        _require(count == total, "baseline result")
        prefix = f"Baseline {path} updated:"
        updated = errors.startswith(prefix)
        _require(updated, "baseline update")
    return pairs


def compare(base, candidate, environment, evidence, timeout=120):
    """Return baseline and newly reported pairs, retaining both S11 histories."""
    result = dict(status="INCOMPLETE", base=dict(runs=[]), candidate=dict(runs=[]))
    capture = partial(static_scan._capture, environment=environment, timeout=timeout)
    try:
        old = _absolute(base, "base")
        new = _absolute(candidate, "candidate")
        _require(old != new, "same snapshot")
        folder = static_scan._outside(old, evidence)
        static_scan._outside(new, evidence)
        entries = folder.iterdir()
        for _ in entries:
            raise _Blocked("reused evidence")
        path = folder / "baseline.json"
        existing = _scan(old, partial(capture, base), result["base"], path)
        result["existing"] = existing
        seal = _seal(path, len(existing))
        added = _scan(new, partial(capture, candidate), result["candidate"], path, seal)
        result.update(added=added, status="REVIEW" if added else "OK")
        report = folder / "clones.json"
        with open(report, "x") as stream:
            dump(result, stream)
    except _Changed as error:
        result.update(status="REJECT", reason=str(error))
    except _Blocked as error:
        result["reason"] = str(error)
    except (OSError, TypeError, ValueError, KeyError, RuntimeError):
        result.update(status="INCOMPLETE", reason="incomplete evidence")
    return result
