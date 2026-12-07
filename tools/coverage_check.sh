#!/bin/sh
set -eu

seed=$1
target=$2
python=$3
if [ -z "$seed" ]; then
    printf '%s\n' 'set COVERAGE_SEED to a ccx seed compatible with this source tree' >&2
    exit 2
fi

case $target in
    riscv64-linux-lp64) machine=riscv64; manifest=bootstrap.ccx ;;
    aarch64-linux-lp64) machine=aarch64; manifest=bootstrap.ccx ;;
    x86-64-linux-lp64) machine=x86_64; manifest=bootstrap.ccx ;;
    aarch64-macos-lp64) machine=arm64; runner=; manifest=bootstrap-macos.ccx ;;
    x86-64-macos-lp64) machine=x86_64; runner=; manifest=bootstrap-macos.ccx ;;
    *) printf 'unsupported coverage target %s\n' "$target" >&2; exit 2 ;;
esac
. tests/runner.sh
if [ "$manifest" = bootstrap-macos.ccx ]; then
    find_macos_runner "$machine" || exit 2
else
    find_linux_runner "$machine" || exit 2
    runner=$linux_runner
fi

mkdir -p build/native-quality
report=$(mktemp -d build/native-quality/run.XXXXXX)
prune_reports build/native-quality 'run.*'
printf 'Reports: %s\n' "$report"
mkdir "$report/profiles"
seed_runner=${COVERAGE_SEED_RUNNER:-}
builder="$report/ccx-builder"
compiler="$report/ccx"
map="$report/coverage.map"
${seed_runner:+"$seed_runner"} "$seed" build "$manifest" --target-file="targets/$target.target" -o "$builder"
${runner:+"$runner"} "$builder" build "$manifest" --target-file="targets/$target.target" \
    --coverage-map="$map" -o "$compiler"

export CCX_COVERAGE_COMPILER="$compiler" CCX_COVERAGE_RUNNER="$runner" CCX_COVERAGE_PROFILES="$report/profiles"
cat > "$report/run-ccx" <<'RUN'
#!/bin/sh
set -eu
# Separate invocations even when a runner gives every program its own PID namespace.
directory=$(mktemp -d "$CCX_COVERAGE_PROFILES/run.XXXXXX")
printf '%s\n' "$@" > "$directory/arguments"
export CCX_PROFILE_MODE=mmap CCX_PROFILE_FILE="$directory/%p.profile"
# Preserve the compiler PID for native_test.sh's driver termination checks.
exec ${CCX_COVERAGE_RUNNER:+"$CCX_COVERAGE_RUNNER"} "$CCX_COVERAGE_COMPILER" "$@"
RUN
chmod +x "$report/run-ccx"
sh tests/check.sh "$report/run-ccx"
sh tests/macho.sh "$report/run-ccx"
sh tests/macho.sh "$report/run-ccx" x86-64-macos-lp64
sh tests/elf_interop.sh "$report/run-ccx"
sh tests/optimize.sh "$report/run-ccx"
if [ -n "$runner" ]; then
    skip_check native-tests 'run the whole coverage workflow in the target environment to test driver and worker PIDs'
else
    # The coverage baselines include the mutation suites, whatever make check selected.
    CCX_NATIVE_SCOPE=full sh tests/native_test.sh "$report/run-ccx"
fi
for invocation in "$report"/profiles/run.*; do
    set -- "$invocation"/*.profile
    if [ ! -s "$1" ]; then
        printf 'missing compiler coverage data for invocation %s\n' "$invocation" >&2
        exit 2
    fi
done
set -- "$map" "$report"/profiles/run.*/*.profile --baseline-target="$target"
if [ -n "${COVERAGE_MIN_LINES:-}" ]; then
    set -- "$@" --min-lines="$COVERAGE_MIN_LINES"
fi
if [ -n "${COVERAGE_MIN_BRANCHES:-}" ]; then
    set -- "$@" --min-branches="$COVERAGE_MIN_BRANCHES"
fi
"$python" tools/coverage.py "$@" > "$report/coverage.json"
