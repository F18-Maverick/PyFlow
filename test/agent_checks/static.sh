#!/bin/bash
# Private S11 adapter. The caller supplies approved paths, never a command.
set -uC -o pipefail
umask 077
src=$1
root=$2
name=$3
limit=$4
python=$5
shift 5
out=$PWD
bin=$root/agents/bin
export TMPDIR="$out/tmp" HOME="$out" XDG_CACHE_HOME="$out/cache" RUFF_CACHE_DIR="$out/ruff"
export SEMGREP_LOG_FILE=/dev/null SEMGREP_SETTINGS_FILE="$out/semgrep.yml"
export SEMGREP_VERSION_CACHE_PATH="$out/version" SEMGREP_SEND_METRICS=off
export SEMGREP_ENABLE_VERSION_CHECK=0 UV_NO_CONFIG=1 PYTHONDONTWRITEBYTECODE=1
export UV_PROJECT_ENVIRONMENT="$root/agents" PROJECT_PYTHON="$python"
mkdir "$TMPDIR" || exit 91

snapshot_manifest() (
    cd "$src" || exit 91
    find . -printf '%y %m %p\0' | LC_ALL=C sort -z || exit 91
    find . -type l -printf '%p -> %l\0' | LC_ALL=C sort -z || exit 91
    find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum --zero
)

packages() {
    timeout "$limit" uv pip list --python "$python" | sha256sum
}

compare() {
    local check=$1 path=$out/$1
    if ! "$check" >"$path.after"; then
        echo after-failed
        return
    fi
    cmp -s "$path.before" "$path.after"
    case $? in
        0) echo same ;;
        1) echo changed ;;
        *) echo compare-failed ;;
    esac
}

cwd=$src
ruff=("$bin/ruff" check --config "$root/tools/pyproject.toml")
cloner=("$bin/jscpd" --format python --baseline)
semgrep=(uvx --isolated --from semgrep==1.190.0 semgrep)
case "$name" in
    prepare)
        cwd=$root/tools
        command=(uv sync --locked --only-group agents --no-install-project) ;;
    ruff-version) command=("$bin/ruff" --version) ;;
    ruff-files) command=("${ruff[@]}" --no-cache --show-files .) ;;
    ruff-settings) command=("${ruff[@]}" --show-settings "$1") ;;
    ruff-scan) command=("${ruff[@]}" --no-cache --output-format json .) ;;
    jscpd-version) command=("$bin/jscpd" --version) ;;
    clones-base) command=("${cloner[@]}" "$1" --update-baseline PyFlow test) ;;
    clones-next)
        command=("${cloner[@]}" "$1" --new-only --fail-on-new-clones=0 PyFlow test) ;;
    semgrep-version) command=("${semgrep[@]}" --version) ;;
    semgrep-scan)
        command=("${semgrep[@]}" scan --metrics=off --error --json --config "$@") ;;
    *) exit 91 ;;
esac

raw=none
source=ready
project=skipped
saved=skipped
snapshot_manifest >snapshot_manifest.before || source=before-failed
if [[ $name == semgrep-* ]]; then
    project=ready
    packages >packages.before || project=before-failed
fi
if [[ $source == ready && $project != before-failed ]]; then
    printf '%s\0' "$cwd" timeout "$limit" "${command[@]}" >command || exit 91
    (
        cd "$cwd" || exit 91
        timeout "$limit" "${command[@]}"
    )
    raw=$?
    saved=ok
    printf '%s\n' "$raw" >.status || saved=write-failed
    source=$(compare snapshot_manifest)
    if [[ $project == ready ]]; then project=$(compare packages); fi
else
    if [[ $source == ready ]]; then source=before-only; fi
    if [[ $project == ready ]]; then project=before-only; fi
fi

code=$raw
if [[ $source == changed || $project == changed ]]; then
    code=90
elif [[ $source != same || $project != same && $project != skipped || $saved != ok ]]; then
    code=91
fi
# Tool output stays in pipes. A final NUL separates stderr from the status record.
printf '\0%s %s %s %s\n' "$raw" "$source" "$project" "$saved" >&2
exit "$code"
