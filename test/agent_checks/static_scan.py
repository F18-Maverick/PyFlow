"""Collect isolated S11 evidence without deciding what a diagnostic means."""

import os
from hashlib import sha256
from pathlib import Path
from subprocess import DEVNULL, run
from tempfile import mkdtemp
from time import monotonic

import handoff

_SCRIPT = Path(__file__).with_name("static.sh")
_EXTERNAL = ("UV_OFFLINE", "UV_LINK_MODE")
_PINNED = ("agents/bin/ruff", "agents/bin/jscpd", "tools/pyproject.toml", "tools/uv.lock")


def _outside(src, value):
    path = handoff._absolute(value, "external path")
    inside = path.is_relative_to(src)
    handoff._require(not inside, "inside snapshot")
    return path


def _interpreter(src, value):
    # Preserve the venv's entry point while checking both ends of its symlink.
    path = Path(value)
    handoff._require(path.is_absolute(), "interpreter")
    parent = path.parent.resolve()
    target = path.resolve()
    _outside(src, str(parent))
    _outside(src, str(target))
    return path


def _environment(src, root):
    host = os.environ
    search = host["PATH"]
    env = {"PATH": search}
    for item in search.split(":"):
        path = Path(item)
        absolute = path.is_absolute()
        resolved = path.resolve()
        inside = resolved.is_relative_to(src)
        handoff._require(absolute, "relative PATH")
        handoff._require(not inside, "unsafe PATH")
    for key in _EXTERNAL:
        if key in host:
            env[key] = host[key]
    if "UV_PYTHON" in host:
        executable = host["UV_PYTHON"]
        env["UV_PYTHON"] = _interpreter(src, executable)
    cache = host.get("UV_CACHE_DIR", str(root / "cache"))
    env["UV_CACHE_DIR"] = _outside(src, cache)
    return env


def _target(src, value):
    handoff._relative(src, value)
    path = src / value
    handoff._require(path.is_file(), "target")
    handoff._require(path.suffix == ".py", "target type")
    return path


def _inputs(src, tool, options):
    if tool == "ruff-settings":
        file = options.pop("file")
        return [_target(src, file)]
    if tool in ("clones-base", "clones-next"):
        path = options.pop("clones")
        return [_outside(src, path)]
    if tool != "semgrep-scan":
        return []
    rules = options.pop("rules")
    config = _outside(src, rules)
    handoff._require(config.is_file(), "rules")
    targets = options.pop("targets")
    handoff._refs(targets, "targets")
    handoff._require(targets, "no targets")
    args = [config]
    for name in targets:
        target = _target(src, name)
        args.append(target)
    return args


def _command(src, root, tool, timeout, options):
    handoff._text(tool, "tool")
    handoff._integer(timeout, "timeout")
    default = root / "agents/bin/python"
    executable = options.pop("project_python", str(default))
    python = _interpreter(src, executable)
    args = _inputs(src, tool, options)
    handoff._require(not options, "unknown option")
    return ["/bin/bash", _SCRIPT, src, root, tool, str(timeout), python, *args]


def _execute(src, root, command, record):
    env = _environment(src, root)
    output = mkdtemp(prefix="static-", dir=root)
    record["evidence"] = output
    record["start"] = monotonic()
    result = run(command, cwd=output, env=env, stdin=DEVNULL, capture_output=True, check=False)
    record["end"] = monotonic()
    record["elapsed"] = record["end"] - record["start"]
    stderr, delimiter, trailer = result.stderr.rpartition(b"\0")
    if not delimiter:
        raise ValueError
    fields = trailer.decode("ascii")
    raw, source, packages, saved = fields.split()
    if raw != "none":
        record["raw"] = int(raw)
    record.update(code=result.returncode, source=source, packages=packages, saved=saved)
    stdout = result.stdout
    record["stdout_sha256"] = sha256(stdout).hexdigest()
    record["stderr_sha256"] = sha256(stderr).hexdigest()
    return record, stdout, stderr


def _capture(snapshot, environment, tool, timeout, **options):
    """Return pipes only to trusted in-process parsers. Never persist raw tool output."""
    record = dict(raw=None, code=91, source="skipped", packages="skipped")
    try:
        src = handoff._absolute(snapshot, "snapshot")
        root = _outside(src, environment)
        nested = src.is_relative_to(root)
        handoff._require(not nested, "overlapping roots")
        for name in _PINNED:
            path = root / name
            value = str(path)
            _outside(src, value)
        command = _command(src, root, tool, timeout, options)
        record.update(timeout=timeout, snapshot=snapshot)
        result = _execute(src, root, command, record)
        record["tool"] = tool
        return result
    except handoff._Blocked as error:
        record["reason"] = str(error)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError):
        record["reason"] = "incomplete evidence"
    return record, b"", b""


def inspect_run(snapshot, environment, tool, timeout, **options):
    """Run a fixed inspection and return only its transport and integrity evidence."""
    record, _, _ = _capture(snapshot, environment, tool, timeout, **options)
    return record
