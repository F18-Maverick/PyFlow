from functools import partial
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from stat import S_ISLNK, S_ISREG
from subprocess import check_output

import pytest

TRACKED = ["staged", "dirty", "partial", "removed", "mode"]
OWNED = TRACKED + ["new file"]
RESIDUAL = ["other", "note"]
SHARED = RESIDUAL + ["partial"]
MISSING = OWNED + ["missing"]
LINKED = OWNED + ["link"]
CASES = {
    "complete": (OWNED, RESIDUAL, "OK", None),
    "omitted": (TRACKED, RESIDUAL, "BLOCKED", "unknown ownership"),
    "unexplained": (OWNED, ["other"], "BLOCKED", "unknown ownership"),
    "shared": (OWNED, SHARED, "BLOCKED", "ambiguous ownership"),
    "absent": (MISSING, RESIDUAL, "INCOMPLETE", "missing file"),
    "escape": (LINKED, RESIDUAL, "BLOCKED", "path outside repo"),
    "content": (OWNED, RESIDUAL, "BLOCKED", "source changed"),
    "index": (OWNED, RESIDUAL, "BLOCKED", "index changed"),
    "loss": (OWNED, RESIDUAL, "INCOMPLETE", "missing file"),
}


def _git(repo, *args):
    env = dict(PATH="/usr/bin:/bin", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    out = check_output(["git", *args], cwd=repo, env=env, text=True, timeout=120)
    return out.strip()


def _fingerprint(path):
    mode = path.lstat().st_mode
    data = b""
    if S_ISREG(mode):
        data = path.read_bytes()
    if S_ISLNK(mode):
        return path.readlink()
    digest = sha256(data).digest()
    return mode & 0o170100, digest  # File type and owner execute bit, as recorded by Git.


def _state(root, *, export=False):
    items = {}
    for path in root.rglob("*"):
        name = path.relative_to(root)
        metadata = name.is_relative_to(".git")
        if export and metadata:
            continue
        items[name] = _fingerprint(path)
    return items


def _prepare(repo):
    repo.mkdir()
    git = partial(_git, repo)
    git("init", "-q", "--template=")
    for name in (*TRACKED, "other", "kept"):
        path = repo / name
        path.write_text(name)
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "Seed")
    parent = git("rev-parse", "HEAD")
    baseline = _state(repo, export=True)
    (repo / "staged").write_text("indexed")
    (repo / "dirty").write_text("unstaged")
    item = repo / "partial"
    item.write_text("final")
    (repo / "removed").unlink()
    (repo / "mode").chmod(0o755)
    # Build independent reference trees before staging the partial edit.
    git("add", "-u")
    omitted = git("write-tree")
    (repo / "new file").write_text("new")
    git("add", "new file")
    expected = git("write-tree")
    candidate = _state(repo, export=True)
    (repo / "other").write_text("outside scope")
    (repo / "note").write_text("residue")
    git("add", ".")
    mixed = git("write-tree")
    assert omitted != expected != mixed != omitted
    git("read-tree", parent)
    item.write_text("intermediate")
    git("add", "partial", "staged")
    item.write_text("final")
    return parent, baseline, candidate, expected


def _interrupt(snapshot, monkeypatch, case, repo, output):
    export = snapshot._export
    target = output / "candidate"
    item = repo / "partial"
    missing = output / "baseline/partial"
    actions = {
        "content": partial(item.write_text, "racing"),
        "index": partial(_git, repo, "add", "partial"),
        "loss": partial(missing.rename, output / "saved"),
    }
    action = actions[case]

    def interrupted(git, root):
        export(git, root)
        if root == target:
            action()

    monkeypatch.setattr(snapshot, "_export", interrupted)


@pytest.mark.parametrize("case", list(CASES))
def test_freeze(case, tmp_path, monkeypatch):
    tools = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(tools)
    snapshot = import_module("snapshot")
    assert Path(snapshot.__file__) == tools / "snapshot.py"
    repo = tmp_path / "repo"
    output = tmp_path / "out"
    parent, baseline, candidate, tree = _prepare(repo)
    base = dict(start=parent, parent=parent)
    owned, residual, status, reason = CASES[case]
    outside = tmp_path / "outside"
    outside.write_text("sentinel")
    if case == "escape":
        link = repo / "link"
        link.symlink_to(outside)
    if case in ("content", "index", "loss"):
        _interrupt(snapshot, monkeypatch, case, repo, output)
    before = _state(repo)
    result = snapshot.freeze(str(repo), base, list(owned), list(residual), str(output))
    after = _state(repo)
    if case in ("content", "index"):
        key = Path("partial") if case == "content" else Path(".git/index")
        old = before.pop(key)
        new = after.pop(key)
        assert old != new
    if case == "loss":
        saved = output / "saved"
        key = Path("partial")
        assert _fingerprint(saved) == baseline[key]
    assert before == after
    assert outside.read_text() == "sentinel"
    if case != "complete":
        assert result == {"status": status, "reason": reason}
        return
    assert result["status"] == status
    assert result["tree"] == tree
    assert result["start"] == result["parent"] == parent
    assert result["staged"] == {"partial": "M", "staged": "M"}
    assert result["unstaged"] == dict(dirty="M", partial="M", removed="D", mode="M", other="M")
    assert result["untracked"] == ["new file", "note"]
    entry = result["paths"]["partial"]
    assert entry["base"] != entry["index"] != entry["work"] != entry["base"]
    assert result["owned"] == sorted(OWNED)
    assert result["residual"] == sorted(RESIDUAL)
    assert Path(result["baseline"]) == output / "baseline"
    assert Path(result["candidate"]) == output / "candidate"
    assert _state(output / "baseline") == baseline
    assert _state(output / "candidate") == candidate
