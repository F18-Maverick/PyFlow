from hashlib import sha256
from importlib import import_module
from json import dumps
from pathlib import Path
from time import time

import pytest

# Section, field, replacement (None deletes a field), expected reason.
CASES = {
    "approved": (None, None, None, None),
    "light": (None, None, None, None),
    "missing": ("card", "approval", None, "card missing approval"),
    "expired": ("approval", "expires", 1, "expired"),
    "scope": ("approval", "scope", "B", "scope conflict"),
    "atom": ("atom", "id", "B", "atom conflict"),
    "tool": ("versions", "tools", "other", "versions conflict"),
    "parent": ("base", "parent", "start", "base conflict"),
    "record": ("approval", "record", "other", "approval conflict"),
    "action": ("job", "action", "unsupported", "action"),
    "omit": ("job", "skip", ["D4"], "job unexpected field"),
    "timeout": ("verification", "timeout", None, "verification missing timeout"),
    "pending": ("history", "pending", ["open"], "pending"),
    "replacement": (None, None, None, "card digest conflict"),
    "source": (None, None, None, "dispatch conflict"),
}


def _card(versions, base):
    deadline = int(time()) + 3600
    approval = dict(record="grant", scope="A", stop="after A", expires=deadline)
    history = dict(approvals=["grant"], pending=[], repairs=0, rulings=[])
    checks = dict(nodes=[], reason="tool only", timeout=120, evidence="trial",
                  counterexamples=["wrong tool"], observations=["zero execution"])
    files = {"conftest.py": ["*"]}
    atom = dict(id="A", type="test", files=files, budget=20, paths=["A1"])
    return dict(schema=1, approval=approval, history=history, atom=atom,
                versions=versions.copy(), base=base.copy(), verification=checks)


@pytest.mark.parametrize("case", list(CASES))
def test_validate(case, tmp_path, monkeypatch):
    tools = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(tools)
    handoff = import_module("handoff")
    assert Path(handoff.__file__) == tools / "handoff.py"
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "executed"
    probe = repo / "conftest.py"
    marker_path = str(marker)
    probe.write_text(f"from pathlib import Path\nPath({marker_path!r}).touch()\n")
    output = tmp_path / "out"
    path = tmp_path / "card.json"
    job = dict(role="child", action="self", repo=str(repo), card=str(path),
               run="trial", previous=[], output=str(output))
    versions = dict(plan="1", rules="2", inputs="3", tools="4")
    source = "confirmed_scope" if case == "light" else "requirements"
    versions[source] = "approved scope"
    base = dict(start="start", parent="parent")
    card = _card(versions, base)
    section, field, replacement, reason = CASES[case]
    if section:
        targets = card | {"job": job, "card": card}
        target = targets[section]
        if replacement is None:
            del target[field]
        else:
            target[field] = replacement
    raw = dumps(card).encode()
    path.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    approved = dict(job=job.copy(), sha256=digest, atom="A", versions=versions, base=base)
    if case == "replacement":
        card["approval"]["record"] = "swapped"
        path.write_text(dumps(card))
    if case == "source":
        job["card"] = str(tmp_path / "other.json")
    result = handoff.validate(approved=approved, job=job)
    assert not marker.exists()
    assert not output.exists()
    if reason is None:
        assert result == {"status": "OK", "atom": "A"}
    else:
        assert result == {"status": "BLOCKED", "reason": reason}
