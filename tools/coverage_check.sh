#!/bin/sh
set -eu

seed=$1
target=$2
python=$3
if [ -z "$seed" ]; then
    printf '%s\n' 'make coverage-native requires COVERAGE_SEED=/path/to/ccx with CCX_PROFILE_FILE support' >&2
    exit 2
fi

case $target in
    riscv64-linux-lp64) machine=riscv64; runner=${QEMU_RISCV64:-}; manifest=bootstrap.ccx ;;
    aarch64-linux-lp64) machine=aarch64; runner=${QEMU_AARCH64:-}; manifest=bootstrap.ccx ;;
    x86-64-linux-lp64) machine=x86_64; runner=${QEMU_X86_64:-}; manifest=bootstrap.ccx ;;
    aarch64-macos-lp64) machine=arm64; runner=; manifest=bootstrap-macos.ccx ;;
    x86-64-macos-lp64) machine=x86_64; runner=; manifest=bootstrap-macos.ccx ;;
    *) printf 'unsupported coverage target %s\n' "$target" >&2; exit 2 ;;
esac
. tests/runner.sh
if [ "$manifest" = bootstrap-macos.ccx ]; then
    find_macos_runner "$machine" || exit 2
elif [ -z "$runner" ] && { [ "$(uname -s)" != Linux ] || [ "$(uname -m)" != "$machine" ]; }; then
    printf 'native coverage requires a Linux %s runner\n' "$machine" >&2
    exit 2
fi

mkdir -p build/native-quality
report=$(mktemp -d build/native-quality/run.XXXXXX)
prune_reports build/native-quality 'run.*'
printf 'Reports: %s\n' "$report"
mkdir "$report/profiles"
seed_runner=${COVERAGE_SEED_RUNNER:-}
compiler="$report/ccx"
map="$report/coverage.map"
${seed_runner:+"$seed_runner"} "$seed" build "$manifest" --target-file="targets/$target.target" \
    --coverage-map="$map" -o "$compiler"

export CCX_COVERAGE_COMPILER="$compiler" CCX_COVERAGE_RUNNER="$runner" CCX_COVERAGE_PROFILES="$report/profiles"
cat > "$report/run-ccx" <<'RUN'
#!/bin/sh
set -eu
# Separate invocations even when a runner gives every program its own PID namespace.
directory=$(mktemp -d "$CCX_COVERAGE_PROFILES/run.XXXXXX")
status=0
CCX_PROFILE_FILE="$directory/%p.profile" \
    ${CCX_COVERAGE_RUNNER:+"$CCX_COVERAGE_RUNNER"} "$CCX_COVERAGE_COMPILER" "$@" || status=$?
for profile in "$directory"/*.profile; do
    if [ -s "$profile" ]; then
        exit "$status"
    fi
done
rmdir "$directory"
if [ "$status" = 0 ]; then
    printf 'missing compiler coverage data for %s\n' "$*" >&2
    exit 2
fi
exit "$status"
RUN
chmod +x "$report/run-ccx"
sh tests/check.sh "$report/run-ccx"
"$python" tools/coverage.py "$map" "$report"/profiles/run.*/*.profile \
    --min-lines="${COVERAGE_MIN_LINES:-0}" --min-branches="${COVERAGE_MIN_BRANCHES:-0}" \
    > "$report/coverage.json"
