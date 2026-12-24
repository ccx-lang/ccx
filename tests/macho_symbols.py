"""Check executable nlist records, final addresses and opt-in linking on both macOS targets."""
import ctypes
import os
from pathlib import Path
import struct
import subprocess
import sys

from meta_map import mach_commands


NLIST = struct.Struct("<IBBHQ")
VM_PAGE = 0x4000
IMAGE_BASE = 0x100000000


def name_at(data, offset, size=16):
    return data[offset:offset + size].split(b"\0", 1)[0]


def sections(image):
    for kind, at in mach_commands(image):
        if kind != 0x19:
            continue
        count, = struct.unpack_from("<I", image, at + 64)
        for index in range(count):
            section = at + 72 + 80 * index
            address, size, offset = struct.unpack_from("<QQI", image, section + 32)
            contents = image[offset:offset + size] if offset else b""
            yield name_at(image, section), address, size, contents


def slide_rebased_pointers(image, start, size):
    """Apply one layout page to the addresses covered by CCX's pointer rebase stream."""
    if not size:
        return image
    segment_offsets = [struct.unpack_from("<Q", image, at + 40)[0]
                       for kind, at in mach_commands(image) if kind == 0x19]
    rebases = iter(image[start:start + size])
    assert next(rebases) == 0x11  # REBASE_TYPE_POINTER
    result = bytearray(image)
    for opcode in rebases:
        if opcode == 0:  # REBASE_OPCODE_DONE
            assert not any(rebases)
            break
        assert opcode >> 4 == 2  # SET_SEGMENT_AND_OFFSET_ULEB
        offset = segment_offsets[opcode & 15]
        shift = 0
        for byte in rebases:
            offset += (byte & 127) << shift
            if byte < 128:
                break
            shift += 7
        assert next(rebases) == 0x51  # DO_REBASE_IMM_TIMES, once
        pointer, = struct.unpack_from("<Q", result, offset)
        struct.pack_into("<Q", result, offset, pointer + VM_PAGE)
    return result


def symbols(image):
    commands = dict(mach_commands(image))
    symtab = commands[2]
    offset, count, strings, length = struct.unpack_from("<4I", image, symtab + 8)
    ranges = struct.unpack_from("<6I", image, commands[0xb] + 8)
    assert strings == offset + count * NLIST.size and image[strings] == 0
    assert ranges == (0, ranges[1], ranges[1], count - ranges[1], count, 0)
    sections_by_number = list(sections(image))
    entries = []
    for index in range(count):
        strx, kind, section, desc, value = NLIST.unpack_from(image, offset + index * NLIST.size)
        assert 0 < strx < length and desc == 0
        assert kind == (0xe if index < ranges[1] else 0xf)
        assert 0 < section <= len(sections_by_number)
        name, address, size, _ = sections_by_number[section - 1]
        assert address <= value <= address + size, (name, address, size, value)
        end = image.index(0, strings + strx, strings + length)
        entries.append((image[strings + strx:end], kind, name, value))
    return entries


def object_symbols(image):
    """Return the defined symbols at their object section-relative offsets."""
    object_sections = list(sections(image))
    at = dict(mach_commands(image))[2]
    first, count, strings, _ = struct.unpack_from("<4I", image, at + 8)
    for index in range(count):
        strx, kind, section, _, value = NLIST.unpack_from(image, first + index * NLIST.size)
        if section:
            name, address, _, _ = object_sections[section - 1]
            symbol = image[strings + strx:image.index(0, strings + strx)]
            yield symbol, kind, name, value - address


def same_layout(plain, debug):
    plain_commands, debug_commands = dict(mach_commands(plain)), dict(mach_commands(debug))
    assert not {2, 0xb} & plain_commands.keys()
    assert list(debug_commands) == [*plain_commands, 2, 0xb]
    for image in (plain, debug):
        segments = {name_at(image, at + 8): struct.unpack_from("<QQ", image, at + 24)
                    for kind, at in mach_commands(image) if kind == 0x19}
        assert segments[b"__PAGEZERO"] == (0, IMAGE_BASE)
        assert segments[b"__TEXT"][0] == IMAGE_BASE
    plain_entry, stack = struct.unpack_from("<QQ", plain, plain_commands[0x80000028] + 8)
    assert struct.unpack_from("<QQ", debug, debug_commands[0x80000028] + 8) == (plain_entry + VM_PAGE, stack)
    for kind in (0xe, 0xc):
        at, debug_at = plain_commands[kind], debug_commands[kind]
        size, = struct.unpack_from("<I", plain, at + 4)
        assert plain[at:at + size] == debug[debug_at:debug_at + size]
    ordinary_streams = struct.unpack_from("<4I", plain, plain_commands[0x80000022] + 8)
    debug_streams = struct.unpack_from("<4I", debug, debug_commands[0x80000022] + 8)
    slid = slide_rebased_pointers(plain, *ordinary_streams[:2])
    expected = [(name, address + VM_PAGE, size, contents) for name, address, size, contents in sections(slid)]
    assert list(sections(debug)) == expected
    linkedit = next(at for kind, at in mach_commands(debug) if kind == 0x19 and name_at(debug, at + 8) == b"__LINKEDIT")
    cursor, = struct.unpack_from("<Q", debug, linkedit + 40)
    for index in (0, 2):
        start, size = ordinary_streams[index:index + 2]
        actual, padded = debug_streams[index:index + 2]
        if size:
            assert actual == cursor == start + VM_PAGE
            assert padded == ((size + 7) & ~7)
            assert plain[start:start + size] == debug[actual:actual + size]
            assert debug[actual + size:actual + padded] == bytes(padded - size)
            cursor += padded
        else:
            assert (actual, padded) == (0, 0)
    table, _, strings, length = struct.unpack_from("<4I", debug, debug_commands[2] + 8)
    sign, _ = struct.unpack_from("<II", debug, debug_commands[0x1d] + 8)
    assert cursor == table < strings < strings + length <= sign
    plain_uuid, debug_uuid = plain_commands[0x1b] + 8, debug_commands[0x1b] + 8
    assert plain[plain_uuid:plain_uuid + 16] != debug[debug_uuid:debug_uuid + 16]
    return symbols(debug)


def run_without_aslr(image):
    """Exercise the loader in the same launch mode used by LLDB by default."""
    libc = ctypes.CDLL(None)
    attrs = ctypes.c_void_p()
    pid = ctypes.c_int()
    path = os.fsencode(image)
    argv = (ctypes.c_char_p * 2)(path, None)
    env = [os.fsencode(f"{key}={value}") for key, value in os.environ.items()]
    envp = (ctypes.c_char_p * (len(env) + 1))(*env, None)
    assert libc.posix_spawnattr_init(ctypes.byref(attrs)) == 0
    try:
        assert libc.posix_spawnattr_setflags(ctypes.byref(attrs), ctypes.c_short(0x0100)) == 0
        error = libc.posix_spawn(ctypes.byref(pid), path, None, ctypes.byref(attrs), argv, envp)
        if error:
            raise OSError(error, os.strerror(error), image)
    finally:
        libc.posix_spawnattr_destroy(ctypes.byref(attrs))
    return os.waitstatus_to_exitcode(os.waitpid(pid.value, 0)[1])


def run():
    compiler, target, arch, directory, clang, *extra = sys.argv[1:]
    root = Path(directory)
    root.mkdir()
    target_flag = f"--target={target}"
    binary_pairs = []

    def compile_to(output, *args):
        subprocess.run([compiler, *args, "-o", output], check=True)
        return output.read_bytes()

    def executable(name, *args):
        plain, debug = (root / suffix for suffix in (name, name + ".debug"))
        table = same_layout(compile_to(plain, *args), compile_to(debug, *args, "-g"))
        binary_pairs.append((plain, debug))
        return debug, table

    source = root / "sample.ccx"
    source.write_text("""module tests.mach_symbols;
extern "C" long write(int fd, const char *text, unsigned long length);
extern "C" const int named_const = 11;
extern "C" int named_data = 15;
static int named_bss;
static int hidden(int n) { return n + 16; }
int main(void)
{
    if (write(1, (const char *)&named_const, 0) != 0) return 1;
    return hidden(named_const + named_data + named_bss);
}
""")
    debug, table = executable("direct", target_flag, "--emit=exe", source)
    binding = {name: (kind, section) for name, kind, section, _ in table}
    assert binding == {
        b"_main": (0xf, b"__text"),
        b"_ccx.module.tests.mach_symbols.hidden": (0xe, b"__text"),
        b"_named_const": (0xf, b"__const"),
        b"_named_data": (0xf, b"__data"),
        b"_ccx.module.tests.mach_symbols.named_bss": (0xe, b"__bss"),
    }, binding
    obj, sidecar = root / "sample.o", root / "sample.map"
    ordinary_obj = compile_to(obj, target_flag, "--emit=obj", source, f"--meta-map={sidecar}")
    assert compile_to(root / "sample-debug.o", target_flag, "--emit=obj", source, "-g") == ordinary_obj
    # For this unpadded, single-object link, each output symbol retains its section-relative offset.
    section_bases = {name: address for name, address, _, _ in sections(debug.read_bytes())}
    assert set(table) == {(symbol, kind, name, section_bases[name] + offset)
                          for symbol, kind, name, offset in object_symbols(ordinary_obj)}
    main_address, = (value for name, _, _, value in table if name == b"_main")
    image = debug.read_bytes()
    commands = dict(mach_commands(image))
    entry, = struct.unpack_from("<Q", image, commands[0x80000028] + 8)
    text_address, text_offset = next(
        (struct.unpack_from("<Q", image, at + 24)[0], struct.unpack_from("<Q", image, at + 40)[0])
        for kind, at in mach_commands(image) if kind == 0x19 and name_at(image, at + 8) == b"__TEXT"
    )
    assert main_address == text_address + entry - text_offset
    mapped = root / "mapped"
    mapped_syms = same_layout((root / "direct").read_bytes(), compile_to(mapped, target_flag, "--emit=exe", "-g",
                               obj, f"--input-meta-map=1:{sidecar}", f"--meta-map={root / 'linked.map'}"))
    assert mapped_syms == table
    assert mapped.read_bytes() == debug.read_bytes()
    ir = root / "sample.ir"
    compile_to(ir, target_flag, "--emit=ir", source)
    assert compile_to(root / "sample-ir.debug", "--emit=exe", "-g", ir) == debug.read_bytes()

    strip_source = root / "strip.ccx"
    strip_source.write_text(source.read_text().replace(
        "static int named_bss;", "static int named_bss;\nstatic const int *saved = &named_const;").replace(
        "hidden(named_const + named_data + named_bss)", "hidden(*saved + named_data + named_bss)"))
    strip_debug, _ = executable("strip-pointers", target_flag, "--emit=exe", strip_source)
    strip_commands = dict(mach_commands(strip_debug.read_bytes()))
    _, rebased, _, bound = struct.unpack_from("<4I", strip_debug.read_bytes(), strip_commands[0x80000022] + 8)
    assert rebased and bound

    build = ("build", "tests/modules/build.ccx", f"--target-file=targets/{target}.target", "-O1")
    _, modules = executable("modules", *build, f"--cache-dir={root / 'cache'}", f"--stats={root / 'stats'}")
    assert any(name == b"_main" for name, _, _, _ in modules)
    assert any(line.startswith("reused ") and int(line.split()[1]) > 0
               for line in (root / "stats").read_text().splitlines())

    _, covered = executable("coverage", target_flag, "--emit=exe", source, f"--coverage-map={root / 'coverage.map'}")
    assert any(name == b"_ccx.coverage.start" for name, _, _, _ in covered)
    assert binding[b"_main"] in [(kind, section) for name, kind, section, _ in covered if name == b"_main"]
    _, covered_modules = executable("coverage-modules", *build, f"--coverage-map={root / 'coverage-modules.map'}")
    assert any(name == b"_ccx.coverage.start" for name, _, _, _ in covered_modules)
    elf = ("--target=riscv64-linux-lp64", "--emit=exe", Path("tests/language/compile.ccx"))
    assert compile_to(root / "plain.elf", *elf) == compile_to(root / "debug.elf", *elf, "-g")

    if clang:
        helpers = []
        for index, increment in enumerate((2, 3)):
            helper = root / f"helper{index}.c"
            helper.write_text(f"""static int shared(int n) {{ return n + {increment}; }}
int wrapper{index}(int n) {{ return shared(n); }}
int common{index};
const char *string{index} = "hello";
""")
            output = helper.with_suffix(".o")
            subprocess.run([clang, "-target", f"{arch}-apple-macos11.0", "-O0", "-fcommon", "-c", helper, "-o", output], check=True)
            helpers.append(output)
        labels = root / "labels.s"
        labels.write_text(".text\nltmp999:\n.space 4\nplain_label:\n.space 4\n")
        labels_obj = labels.with_suffix(".o")
        subprocess.run([clang, "-target", f"{arch}-apple-macos11.0", "-c", labels, "-o", labels_obj], check=True)
        mixed_source = root / "mixed-main.ccx"
        mixed_source.write_text(source.read_text().replace(
            "int main(void)",
            'extern "C" int wrapper0(int n);\nextern "C" int wrapper1(int n);\nint main(void)'
        ).replace("    if (write", "    if (wrapper0(8) != 10 || wrapper1(11) != 14) return 2;\n    if (write"))
        mixed_main = root / "mixed-main.o"
        compile_to(mixed_main, target_flag, "--emit=obj", mixed_source)
        _, mixed = executable("mixed", target_flag, "--emit=exe", mixed_main, *helpers, labels_obj)
        matching = [(kind, section, value) for name, kind, section, value in mixed if name == b"_shared"]
        assert len(matching) == 2 and len(set(matching)) == 2 and all(
            kind == 0xe and section == b"__text" for kind, section, _ in matching), matching
        for index in (0, 1):
            assert any(name == f"_common{index}".encode() and section == b"__bss" for name, _, section, _ in mixed)
        assert any(name == b"plain_label" and kind == 0xe for name, kind, _, _ in mixed)
        assert all(b"ltmp" not in name and name != b"_section" for name, _, _, _ in mixed)
        assert {name for name, _, _, _ in table} < {name for name, _, _, _ in mixed}

    if "--run" in extra:
        if arch == "arm64":
            assert run_without_aslr(strip_debug) == 42
        for plain, debug in binary_pairs:
            for path in (plain, debug):
                subprocess.run(["codesign", "--verify", "--strict", path], check=True)
                env = dict(os.environ, CCX_PROFILE_FILE=str(root / f"{path.name}.profile"))
                result = subprocess.run(["/usr/bin/arch", f"-{arch}", path], env=env, check=False)
                assert result.returncode == 42, (path, result.returncode)
        assert (root / "coverage.profile").read_bytes() == (root / "coverage.debug.profile").read_bytes()
        stripped = root / "stripped"
        stripped.write_bytes(strip_debug.read_bytes())
        stripped.chmod(0o755)
        subprocess.run(["strip", stripped], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", stripped], check=True)
        subprocess.run(["codesign", "--verify", "--strict", stripped], check=True)
        assert subprocess.run(["/usr/bin/arch", f"-{arch}", stripped], check=False).returncode == 42
        for name, _, section, value in table:
            if section == b"__text":
                output = subprocess.check_output(["atos", "-o", root / "direct.debug", hex(value)], text=True)
                assert name[1:].decode() in output, (name, value, output)
        data = bytearray((root / "direct.debug").read_bytes())
        symtab = dict(mach_commands(data))[2]
        string_table, = struct.unpack_from("<I", data, symtab + 16)
        data[string_table + 1] ^= 1
        tampered = root / "symbols-tampered"
        tampered.write_bytes(data)
        result = subprocess.run(["codesign", "--verify", "--strict", tampered], capture_output=True)
        assert result.returncode != 0


if __name__ == "__main__":
    run()
