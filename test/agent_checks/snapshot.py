"""Freeze one attributed working tree using private Git metadata and two fresh exports."""

import os
from functools import partial
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG, S_IXUSR
from subprocess import CalledProcessError, TimeoutExpired, run

import handoff

_ENV = {
    "PATH": "/usr/bin:/bin",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_LITERAL_PATHSPECS": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
}
_FORMAT = "--format=%(objectmode) %(objectname)%x09%(path)"


def _git(repo, env, *args, data=b""):
    command = ["git", *args]
    result = run(command, cwd=repo, env=env, input=data, capture_output=True,
                 timeout=120, check=True)
    raw = os.fsdecode(result.stdout)
    return raw.removesuffix("\n")


def _source(repo, base):
    git = partial(_git, repo, _ENV)
    meta = git("rev-parse", "--path-format=absolute", "--git-path", "objects",
               "--git-path", "index", "--git-path", "info/exclude",
               "--show-toplevel", "--show-object-format", "HEAD")
    objects, index, excludes, root, algorithm, head = meta.splitlines()
    handoff._require(root == str(repo), "repository root")
    handoff._require(head == base["parent"], "parent conflict")
    start = base["start"]
    handoff._require(len(start) == len(head), "start length")
    commit = git("rev-parse", "--verify", "--end-of-options", f"{start}^{{commit}}")
    handoff._require(start == commit, "start conflict")
    return Path(index), objects, excludes, algorithm


def _private(repo, base, output, source, original):
    index, objects, excludes, algorithm = source
    common = Path(objects).parent
    for root in (repo, index.parent, common):
        inside = output.is_relative_to(root)
        handoff._require(not inside, "output inside repository")
    handoff._require(":" not in objects, "ambiguous object path")
    if output.exists():
        raise handoff._Blocked("reused output")
    output.mkdir(mode=0o700)
    _git(repo, _ENV, "init", "--bare", "--template=", f"--object-format={algorithm}", output)
    # Only the reviewed parent is visible to status. Never refresh the live index.
    head = output / "HEAD"
    head.write_text(base["parent"] + "\n")
    env = dict(_ENV, GIT_DIR=str(output), GIT_WORK_TREE=str(repo),
               GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)
    observed = output / "observed"
    observed.write_bytes(original)
    reader = dict(env, GIT_INDEX_FILE=str(observed))
    status = partial(_git, repo, reader, "-c", f"core.excludesFile={excludes}")
    return status, partial(_git, repo, env)


def _entries(git, command, *args):
    rows = git(command, "-z", _FORMAT, *args)
    entries = {}
    for row in rows.split("\0"):
        if not row:
            continue
        metadata, _, name = row.partition("\t")
        entries[name] = metadata.split()
    return entries


def _status(git):
    conflicts = git("ls-files", "--unmerged", "-z")
    handoff._require(not conflicts, "index conflict")
    rows = git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    staged, unstaged, untracked, deleted = {}, {}, {}, {}
    for row in rows.split("\0"):
        if not row:
            continue
        name = row[3:]
        x, y = row[:2]
        if x not in " ?":
            staged[name] = x
        if y not in " ?":
            unstaged[name] = y
        if x == "?":
            untracked[name] = True
        if y == "D":
            deleted[name] = True
    return staged, unstaged, sorted(untracked), deleted


def _read(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        return stream.read()


def _entry(git, root, name, store=False):
    handoff._relative(root, name)
    path = root / name
    folder = path.parent
    resolved = folder.resolve()
    handoff._require(resolved == folder, "linked directory")
    bits = path.lstat().st_mode
    if S_ISLNK(bits):
        target = os.readlink(path)
        absolute = target.startswith("/")
        handoff._require(not absolute, "absolute link")
        data = os.fsencode(target)
        mode = "120000"
    else:
        handoff._require(S_ISREG(bits), "unsupported file type")
        data = _read(path)
        mode = "100755" if bits & S_IXUSR else "100644"
    options = ("-w",) if store else ()
    oid = git("hash-object", *options, "--stdin", data=data)
    return [mode, oid]


def _observe(git, repo, before, owned, residual):
    staged, unstaged, untracked, deleted = _status(git)
    changes = set(staged) | set(unstaged) | set(untracked)
    claimed = owned + residual
    for name in claimed:
        handoff._relative(repo, name)
    names = set(claimed)
    handoff._require(len(names) == len(claimed), "ambiguous ownership")
    handoff._require(changes <= names, "unknown ownership")
    if changes != names:
        raise FileNotFoundError
    index = _entries(git, "ls-files")
    present = set(index) | set(untracked)
    present.difference_update(deleted)
    work = {}
    for name in sorted(present):
        store = name in owned
        work[name] = _entry(git, repo, name, store)
    # An index stat-cache hit alone cannot attest to unchanged bytes.
    for name in present - changes:
        actual = work[name]
        expected = index[name]
        handoff._require(actual == expected, "unreported change")
    paths = {}
    for name in sorted(names):
        base = before.get(name)
        staged_entry = index.get(name)
        working_entry = work.get(name)
        paths[name] = dict(base=base, index=staged_entry, work=working_entry)
    return dict(staged=staged, unstaged=unstaged, untracked=untracked, paths=paths)


def _export(git, root):
    root.mkdir()
    git("checkout-index", "--all", f"--prefix={root}/")


def _verify(git, root, expected):
    actual = {}
    for path in root.rglob("*"):
        info = path.lstat()
        directory = S_ISDIR(info.st_mode)
        if directory:
            continue
        relative = path.relative_to(root)
        name = str(relative)
        actual[name] = _entry(git, root, name)
    missing = expected.keys() - actual.keys()
    if missing:
        raise FileNotFoundError
    handoff._require(actual == expected, "export mismatch")


def _candidate(git, before, owned, paths):
    after = before.copy()
    for name in owned:
        after.pop(name, None)
        entry = paths[name]["work"]
        if entry:
            after[name] = entry
    # NUL-delimited index records preserve literal names and avoid pathspec expansion.
    records = []
    for name, (mode, oid) in after.items():
        row = f"{mode} {oid}\t{name}\0"
        records.append(row)
    data = os.fsencode("".join(records))
    git("read-tree", "--empty")
    git("update-index", "-z", "--index-info", data=data)
    tree = git("write-tree")
    stored = _entries(git, "ls-tree", "-r", tree)
    handoff._require(stored == after, "candidate mismatch")
    return tree, after


def _stable(record, current):
    paths = current["paths"]
    old = record["paths"]
    for name, entry in old.items():
        previous = entry["work"]
        now = paths[name]["work"]
        lost = previous and not now
        if lost:
            raise FileNotFoundError
    handoff._require(record == current, "source changed")


def _freeze(repo, base, owned, residual, output):
    source = _source(repo, base)
    index = source[0]
    original = index.read_bytes()
    reader, git = _private(repo, base, output, source, original)
    parent = base["parent"]
    before = _entries(git, "ls-tree", "-r", parent)
    observe = partial(_observe, reader, repo, before, owned, residual)
    record = observe()
    baseline = output / "baseline"
    candidate = output / "candidate"
    git("read-tree", parent)
    _export(git, baseline)
    tree, after = _candidate(git, before, owned, record["paths"])
    _export(git, candidate)
    _verify(git, baseline, before)
    _verify(git, candidate, after)
    _stable(record, observe())
    current = index.read_bytes()
    handoff._require(current == original, "index changed")
    handoff._require(_source(repo, base) == source, "repository changed")
    return dict(base, **record, status="OK", tree=tree, owned=sorted(owned),
                residual=sorted(residual), baseline=str(baseline), candidate=str(candidate))


def freeze(repo, base, owned, residual, output):
    """Bind a reviewed base to disjoint whole-path claims and a new external directory."""
    try:
        handoff._fields(base, "base", "start parent")
        handoff._refs(owned, "owned")
        handoff._refs(residual, "residual")
        root = handoff._absolute(repo, "repo")
        destination = handoff._absolute(output, "output")
        return _freeze(root, base, owned, residual, destination)
    except handoff._Blocked as error:
        return {"status": "BLOCKED", "reason": str(error)}
    except FileNotFoundError:
        return {"status": "INCOMPLETE", "reason": "missing file"}
    except CalledProcessError as error:
        code = error.returncode
        return {"status": "INCOMPLETE", "reason": "Git failed", "code": code}
    except TimeoutExpired:
        return {"status": "INCOMPLETE", "reason": "Git timeout"}
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError):
        return {"status": "INCOMPLETE", "reason": "unreadable snapshot"}
