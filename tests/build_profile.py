"""Check that manifest feedback affects the intended native module and cache entries."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
import platform

from meta_profile import LINUX, MAC, PROGRAM, mapped_arms, reject, run, write_samples


def check_feedback(compiler, root, target, mapped, parted=False):
    root.mkdir()
    source, extra, manifest, meta, baseline, exe, samples, profile, stats = (
        root / name for name in ("source.ccx", "extra.ccx", "profile.build", "native.map",
                                 "baseline", "program", "samples", "feedback", "stats"))
    entry = """int main(int argc, char **argv) {
    return choose(&score, argc - 1 + (argv == nullptr)) + other::bias(0) - 7;
}
"""
    head = "module profile.fixture;\nimport profile.extra as other;\n"
    parts = ""
    if parted:
        # The profiled function lives in a module part, whose path keys its samples.
        chosen, main = root / "chosen.ccx", root / "main.ccx"
        source.write_text(head)
        chosen.write_text(PROGRAM)
        main.write_text("module profile.fixture;\n" + entry)
        parts = f"module-part profile.fixture {chosen}\nmodule-part profile.fixture {main}\n"
    else:
        source.write_text(PROGRAM.replace("module profile.fixture;\n", head) + entry)
    extra.write_text("module profile.extra; export int bias(int n) { return n + 7; }\n")
    manifest.write_text(f"target targets/{target}.target\nmodule profile.fixture {source}\n{parts}"
                        f"module profile.extra {extra}\nentry profile.fixture\nlink profile.extra\n")
    command = (compiler, "build", manifest, "-O1")
    tools = (sys.executable, "tools/profile_feedback.py", baseline, meta, samples, "-o", profile)
    run(*command, f"--meta-map={meta}", "-o", baseline)
    write_samples(samples, meta, ((5, 1), (7, 40)))
    run(*tools)
    feedback = profile.read_text()
    assert len(feedback.splitlines()) == 5

    opts = (f"--profile={profile}",)
    if mapped:
        opts += (f"--meta-map={root / 'profiled.map'}",)

    def build(out, *, use_feedback, cache, reused=None):
        flags = opts if use_feedback else opts[1:] if mapped else ()
        if cache:
            flags += (f"--cache-dir={root / 'cache'}", f"--stats={stats}")
        run(*command, *flags, "-o", out)
        if reused is not None:
            report = stats.read_text()
            assert f"reused {reused}\n" in report, report
        return out.read_bytes()

    cold = build(root / "cold", use_feedback=True, cache=False)
    assert cold != baseline.read_bytes()
    if platform.machine() in ("arm64", "aarch64") and (
        (sys.platform == "darwin" and target == MAC) or (sys.platform == "linux" and target == LINUX)
    ):
        for image in (baseline, root / "cold"):
            assert subprocess.run([image]).returncode == 11
            assert subprocess.run([image, "argument"]).returncode == 3
    if mapped:
        _, _, original = mapped_arms(meta)
        _, _, adjusted = mapped_arms(root / "profiled.map")
        assert original[5] < original[7] and adjusted[7] < adjusted[5]
        cold_map = (root / "profiled.map").read_bytes()

    assert build(exe, use_feedback=False, cache=True, reused=0) == baseline.read_bytes()
    baseline_entries = set((root / "cache").glob("*.o"))
    assert build(exe, use_feedback=True, cache=True, reused=1) == cold
    profile_entry, = set((root / "cache").glob("*.o")) - baseline_entries
    if mapped:
        assert (root / "profiled.map").read_bytes() == cold_map
    assert build(exe, use_feedback=True, cache=True, reused=2) == cold
    if mapped:
        assert (root / "profiled.map").read_bytes() == cold_map

    # The digest identifies the historical executable. The consumed weights
    # are the cache input.
    history = feedback.splitlines()[2]
    profile.write_text(feedback.replace(history, 'sha256 x"' + "0" * 64 + '"'))
    assert build(exe, use_feedback=True, cache=True, reused=2) == cold

    write_samples(samples, meta, ((5, 40), (7, 1)))
    run(*tools)
    assert build(exe, use_feedback=True, cache=True, reused=1) == baseline.read_bytes()
    assert build(exe, use_feedback=True, cache=True, reused=2) == baseline.read_bytes()

    if not mapped:
        unoptimized = root / "O0"
        run(compiler, "build", manifest, "-O0", "-o", unoptimized)
        run(compiler, "build", manifest, "-O0", f"--profile={profile}", "-o", exe)
        assert exe.read_bytes() == unoptimized.read_bytes()
        # A cache entry naming the feedback inode must fail before lookup or publication.
        profile.write_text(feedback)
        profile_entry.unlink()
        os.link(profile, profile_entry)
        reject("output path matches input", *command, f"--profile={profile}",
               f"--cache-dir={root / 'cache'}", "-o", exe)
        assert profile.samefile(profile_entry) and profile.read_text() == feedback
        before = profile.read_bytes()
        reject("output path matches input", *command, f"--profile={profile}", f"--stats={profile}", "-o", exe)
        assert profile.read_bytes() == before
        reject("--profile requires native build output", compiler, "build", manifest,
               f"--profile={profile}", "--emit=host-c", "-o", exe)


def main(compiler):
    with tempfile.TemporaryDirectory(prefix="ccx-build-profile-") as tmp:
        root = Path(tmp)
        for target in (MAC, LINUX):
            check_feedback(compiler, root / f"{target}-mapped", target, True)
            check_feedback(compiler, root / f"{target}-unmapped", target, False)
        check_feedback(compiler, root / "parted-mapped", MAC, True, parted=True)
        check_feedback(compiler, root / "parted-unmapped", MAC, False, parted=True)


if __name__ == "__main__":
    main(sys.argv[1])
