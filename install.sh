#!/bin/sh
# Install a verified CCX release under a user-selected prefix.
set -eu

fail() { printf '%s\n' "ccx install: $*" >&2; exit 1; }
valid_version() {
    case $1 in *[!0-9.rc-]*) return 1 ;; esac
    printf '%s\n' "$1" | LC_ALL=C grep -Eq '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-rc\.(0|[1-9][0-9]*))?$'
}

requested=${CCX_VERSION:-latest}
prefix=${CCX_PREFIX:-${HOME:+$HOME/.local}}
while [ "$#" -gt 0 ]; do
    case $1 in
        --version) [ "$#" -gt 1 ] || fail 'missing version'; requested=$2; shift ;;
        --prefix) [ "$#" -gt 1 ] || fail 'missing installation prefix'; prefix=$2; shift ;;
        -h|--help)
            printf '%s\n' 'Usage: install.sh [--version latest|vX.Y.Z[-rc.N]] [--prefix DIR]'
            exit 0 ;;
        *) fail "unknown option $1" ;;
    esac
    shift
done
[ -n "$prefix" ] || fail 'empty installation prefix'
case $prefix in /*) ;; *) prefix=$PWD/$prefix ;; esac
if [ "$requested" != latest ]; then
    requested=${requested#v}
    valid_version "$requested" || fail 'expected latest, vX.Y.Z, or vX.Y.Z-rc.N'
fi

system=$(uname -s)
machine=$(uname -m)
if [ "$system:$machine" = Darwin:x86_64 ] &&
   [ "$(/usr/sbin/sysctl -in sysctl.proc_translated 2>/dev/null || true)" = 1 ]; then
    machine=arm64
fi
case $system:$machine in
    Linux:aarch64|Linux:arm64) target=aarch64-linux-lp64 ;;
    Linux:x86_64|Linux:amd64) target=x86-64-linux-lp64 ;;
    Linux:riscv64) target=riscv64-linux-lp64 ;;
    Darwin:arm64) target=aarch64-macos-lp64 ;;
    Darwin:x86_64) target=x86-64-macos-lp64 ;;
    *) fail "unsupported platform $system $machine. Available packages: aarch64-linux-lp64, x86-64-linux-lp64, riscv64-linux-lp64, aarch64-macos-lp64, x86-64-macos-lp64" ;;
esac

download() {
    case $1 in
        file:///*) cp "${1#file://}" "$2" ;;
        https://*|http://*)
            if command -v curl >/dev/null 2>&1; then
                curl -fsSL "$1" -o "$2"
            elif command -v wget >/dev/null 2>&1; then
                wget -q -O "$2" "$1"
            else
                fail 'curl or wget is required'
            fi ;;
        *) fail 'expected an HTTPS, HTTP, or local file URL' ;;
    esac
}

sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1"
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1"
    else
        fail 'sha256sum or shasum is required'
    fi
}

current=
destination=
stage=
link_stage=
lock=
switch_ready=no
move_ready=no
finished=no

cleanup() {
    status=$?
    trap - EXIT
    set +e
    if [ "$finished" = no ]; then
        if [ "$switch_ready" = yes ] && [ ! -L "$link_stage/next" ]; then
            if [ -L "$link_stage/previous" ]; then
                mv -f "$link_stage/previous" "$current" ||
                    { printf '%s\n' "ccx install: restore the previous link from $link_stage/previous" >&2; exit 1; }
            else
                rm -f "$current"
            fi
        fi
        if [ "$move_ready" = yes ] && [ ! -d "$stage/$top" ]; then
            rm -rf "$destination"
        fi
        if [ -n "$stage" ] && [ -d "$stage/previous" ]; then
            mv "$stage/previous" "$destination" ||
                { printf '%s\n' "ccx install: restore the previous installation from $stage/previous" >&2; exit 1; }
        fi
    fi
    [ -z "$link_stage" ] || rm -rf "$link_stage"
    [ -z "$stage" ] || rm -rf "$stage"
    [ -z "$lock" ] || rmdir "$lock"
    rm -rf "$download_dir"
    exit "$status"
}

download_dir=$(mktemp -d "${TMPDIR:-/tmp}/ccx-install.XXXXXXXX")
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

base=https://github.com/chinayangxiaowei/ccx/releases
if [ "$requested" = latest ]; then
    base=$base/latest/download
else
    base=$base/download/v$requested
fi
base=${CCX_DOWNLOAD_URL:-$base}
name=ccx-$target.tar.gz
archive=$download_dir/$name
download "${base%/}/SHA256SUMS" "$download_dir/SHA256SUMS" || fail 'could not download SHA256SUMS'
download "${base%/}/$name" "$archive" || fail "could not download $name"
expected=$(awk -v name="$name" '
    $2 == name && NF == 2 && length($1) == 64 && $1 ~ /^[0-9a-f]+$/ { digest = $1; count++ }
    END { if (count != 1) exit 1; print digest }
' "$download_dir/SHA256SUMS") || fail "missing or duplicate SHA-256 for $name"
actual=$(sha256 "$archive") || fail "could not hash $name"
[ "${actual%% *}" = "$expected" ] || fail "SHA-256 mismatch for $name"

tar -tzf "$archive" > "$download_dir/files" || fail 'cannot list package files'
tar -tvzf "$archive" > "$download_dir/types" || fail 'cannot list package file types'
top=$(awk -F/ 'NR == 1 { print $1 }' "$download_dir/files")
version=${top#ccx-}
version=${version%"-$target"}
valid_version "$version" && [ "$top" = "ccx-$version-$target" ] ||
    fail 'invalid package directory'
if [ "$requested" = latest ]; then
    case $version in *-rc.*) fail 'latest must be a stable release' ;; esac
else
    [ "$requested" = "$version" ] || fail "expected version $requested, found $version"
fi

# Packages contain plain files and directories with known names. Check both listings before extraction.
awk 'substr($0, 1, 1) !~ /^[-d]$/ { exit 1 }' "$download_dir/types" || fail 'unexpected package file type'
awk -v top="$top" '
    {
        sub(/\/$/, "")
        if (seen[$0]++) exit 1
        if ($0 == top) next
        if (index($0, top "/") != 1) exit 1
        $0 = substr($0, length(top) + 2)
        if ($0 !~ /^(bin|bin\/ccx|lib|lib\/ccx|lib\/ccx\/targets|share|share\/doc|share\/doc\/ccx|BUILDINFO)$/ &&
            $0 !~ /^lib\/ccx\/targets\/[a-z0-9-]+\.(target(\.reloc)?|imports)$/ &&
            $0 !~ /^share\/doc\/ccx\/(README\.md|LICENSE|CHANGELOG\.md)$/) exit 1
    }
' "$download_dir/files" || fail 'unexpected package path'

mkdir -p "$prefix/lib/ccx" "$prefix/bin"
prefix=$(CDPATH= cd -- "$prefix" && pwd -P)
versions=$prefix/lib/ccx
current=$prefix/bin/ccx
destination=$versions/$version
mkdir "$versions/.install-lock" || fail "another installation may be using $versions"
lock=$versions/.install-lock
previous_version=
previous_link=
if [ -L "$current" ]; then
    previous_link=$(readlink "$current")
    previous_version=${previous_link#"$versions/"}
    previous_version=${previous_version%/bin/ccx}
    valid_version "$previous_version" && [ "$previous_link" = "$versions/$previous_version/bin/ccx" ] &&
        [ ! -d "$current" ] || fail "will not overwrite $current"
elif [ -e "$current" ]; then
    fail "will not overwrite $current"
fi

stage=$(mktemp -d "$versions/.stage.XXXXXXXX")
tar -xzf "$archive" -C "$stage" || fail 'cannot extract package'
candidate=$stage/$top/bin/ccx
[ -f "$stage/$top/BUILDINFO" ] || fail 'package lacks BUILDINFO'
[ "$(sed -n '1p' "$stage/$top/BUILDINFO")" = "version $version" ] || fail 'unexpected BUILDINFO version'
[ "$("$candidate" --version)" = "ccx $version" ] || fail 'compiler version verification failed'
mkdir "$download_dir/example"
(
    cd "$download_dir/example"
    printf 'int main(void) { return 0; }\n' > example.c
    "$candidate" --target="$target" --emit=exe example.c -o example
    ./example
) || fail 'compiler failed the installation example'

link_stage=$(mktemp -d "$prefix/bin/.ccx.XXXXXXXX")
if [ -n "$previous_link" ]; then
    ln -s "$previous_link" "$link_stage/previous"
fi
ln -s "$destination/bin/ccx" "$link_stage/next"

if [ -L "$destination" ] || [ -e "$destination" ]; then
    [ ! -L "$destination" ] && [ -f "$destination/BUILDINFO" ] &&
        [ "$(sed -n '1p' "$destination/BUILDINFO")" = "version $version" ] ||
        fail "will not overwrite $destination"
    # An identical reinstall only needs to reactivate the verified version.
    if [ -x "$destination/bin/ccx" ] && diff -r "$stage/$top" "$destination" >/dev/null 2>&1; then
        rm -rf "$stage/$top"
    else
        mv "$destination" "$stage/previous"
    fi
fi
if [ -d "$stage/$top" ]; then
    move_ready=yes
    mv "$stage/$top" "$destination"
fi
switch_ready=yes
mv -f "$link_stage/next" "$current" || fail 'could not switch the compiler link'
[ "$("$current" --version)" = "ccx $version" ] || fail 'installed compiler version verification failed'
finished=yes

# A reinstall keeps the rollback version. An upgrade retains the version it just replaced.
if [ "$previous_version" != "$version" ]; then
    for directory in "$versions"/*; do
        [ -d "$directory" ] && [ ! -L "$directory" ] || continue
        other=${directory##*/}
        [ "$other" != "$version" ] && [ "$other" != "$previous_version" ] || continue
        valid_version "$other" && [ -f "$directory/BUILDINFO" ] &&
            [ "$(sed -n '1p' "$directory/BUILDINFO")" = "version $other" ] || continue
        rm -rf "$directory" || printf '%s\n' "ccx install: could not remove old version $other" >&2
    done
fi

printf 'Installed CCX %s at %s\n' "$version" "$current"
case :$PATH: in
    *:"$prefix/bin":*) ;;
    *) printf 'Add %s to PATH.\n' "$prefix/bin" ;;
esac
