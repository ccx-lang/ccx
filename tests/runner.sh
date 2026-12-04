# Shared execution policy for the regression scripts. Source it from the repository root.
#
# A check that cannot run on this host prints one "SKIP" line on standard error.
# CCX_REQUIRE_RUNNERS lists categories that must not be skipped, separated by spaces, or "all".
# Categories: riscv64, aarch64 and x86_64 for Linux ELF execution, macos-arm64 and macos-x86_64
# for Mach-O execution, and clang for objects produced by an external Clang.

ccx_skipped=

skip_check()
{
    case " ${CCX_REQUIRE_RUNNERS:-} " in
        *' all '*|*" $1 "*)
            printf '%s: required check unavailable: %s\n' "$0" "$2" >&2
            exit 1
            ;;
    esac
    case "$ccx_skipped" in
        *"|$2|"*) ;;
        *)
            ccx_skipped="$ccx_skipped|$2|"
            printf 'SKIP %s: %s\n' "$0" "$2" >&2
            ;;
    esac
}

# Sets linux_runner for a static Linux ELF of machine riscv64, aarch64 or x86_64. An empty value
# means the host runs it directly. Returns 1 after reporting a skip when no runner is available.
find_linux_runner()
{
    linux_runner=
    host_machine=$(uname -m)
    if [ "$host_machine" = arm64 ]; then
        host_machine=aarch64
    fi
    if [ "$(uname -s)" = Linux ] && [ "$host_machine" = "$1" ]; then
        return 0
    fi
    case $1 in
        riscv64) linux_runner=${QEMU_RISCV64:-$(command -v qemu-riscv64 || true)} ;;
        aarch64) linux_runner=${QEMU_AARCH64:-$(command -v qemu-aarch64 || true)} ;;
        x86_64) linux_runner=${QEMU_X86_64:-$(command -v qemu-x86_64 || true)} ;;
        *)
            printf '%s: unknown Linux machine: %s\n' "$0" "$1" >&2
            exit 1
            ;;
    esac
    if [ -n "$linux_runner" ]; then
        return 0
    fi
    case $1 in
        riscv64) variable=QEMU_RISCV64 ;;
        aarch64) variable=QEMU_AARCH64 ;;
        x86_64) variable=QEMU_X86_64 ;;
    esac
    skip_check "$1" "Linux $1 executables were not run; set $variable to a runner"
    return 1
}

# Returns 0 when this host can run Mach-O executables for arm64 or x86_64 through /usr/bin/arch.
find_macos_runner()
{
    if [ "$(uname -s)" = Darwin ] && /usr/bin/arch -"$1" /usr/bin/true 2>/dev/null; then
        return 0
    fi
    skip_check "macos-$1" "macOS $1 executables were not run on this host"
    return 1
}

# Keeps the newest CCX_KEEP_REPORTS (default 10) report directories matching DIRECTORY/PATTERN.
prune_reports()
{
    keep=${CCX_KEEP_REPORTS:-10}
    ls -1dt "$1"/$2 2>/dev/null | tail -n +"$((keep + 1))" | while IFS= read -r old; do
        rm -rf "$old"
    done
}
