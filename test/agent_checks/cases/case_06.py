from importlib import import_module
from os import rename
from pathlib import Path
from shutil import copyfile, copytree

import pytest

TARGETS = ["PyFlow/old.py", "test/fresh.py", "test/old_copy.py"]
OLD = ("PyFlow/old.py", 1, 15, "test/old_copy.py", 1, 15)
NEW = ("PyFlow/extra.py", 1, 14, "test/fresh.py", 1, 14)
CASES = {
    "unchanged": ("OK", None, 0),
    "added": ("REVIEW", None, 1),
    "rewrite": ("REJECT", "baseline changed", 0),
    "unreadable": ("INCOMPLETE", "incomplete evidence", 0),
    "missing": ("INCOMPLETE", "missing directory", None),
    "omitted": ("INCOMPLETE", "coverage", 0),
    "failure": ("INCOMPLETE", "incomplete evidence", 7),
}
# Only the candidate scan can inject a fault. All successful reports come from jscpd.
PROBE = r"""#!/bin/bash
set -eu
if [[ ${5:-} != --new-only ]]; then exec "${0%/agents/bin/jscpd}/jscpd" "$@"; fi
[[ $(stat -c %a "$4") == 444 ]]
case "SCENARIO" in
    failure) exit 7 ;;
    omitted) exec "${0%/agents/bin/jscpd}/jscpd" "${@:1:7}" ;;
esac
"${0%/agents/bin/jscpd}/jscpd" "$@"
case "SCENARIO" in
    rewrite) chmod u+w "$4"; echo '{}' >"$4" ;;
    unreadable) mv "$4" "$4.unavailable" ;;
esac
"""


def _sources(base, candidate, case):
    (base / "PyFlow").mkdir(parents=True)
    (base / "test").mkdir()
    fields = '    mapping["color{0}"] = names[{0}] + {1}\n'
    rows = map(fields.format, range(13), range(0, 26, 2))
    old = "def check_rows(mapping, names):\n{}    return mapping\n".format("".join(rows))
    (base / "PyFlow/old.py").write_text(old)
    (base / "test/old_copy.py").write_text(old)
    (base / "PyFlow/tiny.py").write_text("pass\n")
    call = "    values.append(index * {} + len(values))\n"
    steps = map(call.format, range(1330, 1342))
    fresh = "def consume(index, values):\n{}    return values\n".format("".join(steps))
    (base / "test/fresh.py").write_text(fresh)
    copytree(base, candidate)
    if case == "added":
        copyfile(base / "test/fresh.py", candidate / "PyFlow/extra.py")
    if case == "missing":
        rename(candidate / "test", candidate / "absent")


@pytest.fixture
def result(tmp_path, monkeypatch, case):
    tools = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(tools)
    clones = import_module("clones")
    assert Path(clones.__file__) == tools / "clones.py"
    base, candidate = tmp_path / "base", tmp_path / "candidate"
    _sources(base, candidate, case)
    env = tmp_path / "external"
    config = env / "tools"
    config.mkdir(parents=True)
    repo = tools.parents[1]
    for name in ("pyproject.toml", "uv.lock"):
        copyfile(repo / name, config / name)
    record = clones.static_scan.inspect_run(str(base), str(env), "prepare", 120)
    assert record["raw"] == record["code"] == 0
    binary = env / "agents/bin/jscpd"
    binary.rename(env / "jscpd")
    binary.write_text(PROBE.replace("SCENARIO", case))
    binary.chmod(0o700)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    return clones.compare(str(base), str(candidate), str(env), str(evidence))


@pytest.mark.parametrize("case", list(CASES))
def test_clones(result, case, tmp_path):
    status, reason, raw = CASES[case]
    assert result["status"] == status
    assert result.get("reason") == reason
    assert result["existing"] == [OLD]
    base, candidate = result["base"], result["candidate"]
    assert base["version"] == candidate["version"] == "jscpd 5.4.4"
    assert base["targets"] == TARGETS
    assert base["excluded"] == {"PyFlow/tiny.py": "fewer than 5 lines"}
    _, prior = base["runs"]
    version, *scans = candidate["runs"]
    assert prior["raw"] == version["raw"] == 0
    if raw is None:
        assert scans == []
        return
    (scan,) = scans
    assert scan["raw"] == scan["code"] == raw
    assert scan["source"] == "same"
    assert candidate["excluded"] == base["excluded"]
    extra = ["PyFlow/extra.py"] if case == "added" else []
    assert candidate["targets"] == extra + TARGETS
    expected = {"unchanged": [], "added": [NEW]}
    assert result.get("added") == expected.get(case)
    if case == "unreadable":
        moved = tmp_path / "evidence/baseline.json.unavailable"
        assert moved.is_file()
