#!/usr/bin/env python3
"""Build and verify CCX RV64 virt images with QEMU's generic ELF loader."""

import argparse
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess


PROGRAM = struct.Struct("<IIQQQQQQ")
QEMU_OPTIONS = ("-machine", "virt", "-accel", "tcg", "-cpu", "rv64", "-smp", "1", "-m", "32M",
                "-bios", "none", "-display", "none", "-monitor", "none", "-serial", "stdio")


def program_headers(image):
    assert image[:7] == b"\x7fELF\x02\x01\x01"
    kind, machine, _, entry, offset = struct.unpack_from("<HHIQQ", image, 16)
    stride, count = struct.unpack_from("<HH", image, 54)
    assert (kind, machine, stride) == (2, 243, PROGRAM.size)
    headers = [PROGRAM.unpack_from(image, offset + index * stride) for index in range(count)]
    for kind, _, file, address, physical, filesz, memsz, align in headers:
        assert kind == 1 and address == physical and align == 4096
        assert file % align == address % align and 0 < memsz and 0 <= filesz <= memsz
        assert file + filesz <= len(image)
    assert headers and headers[0][1] == 5 and entry % 4 == 0
    assert headers[0][3] <= entry < headers[0][3] + headers[0][6]
    return offset, headers


def variants(path, output):
    image = path.read_bytes()
    offset, headers = program_headers(image)
    assert [(hdr[1], hdr[3]) for hdr in headers] == [
        (5, 0x80000000), (4, 0x80040000), (6, 0x80080000), (6, 0x80090000)
    ]
    data, bss = headers[2:]
    assert data[5:7] == (4, 4) and bss[5:7] == (0, 13)
    assert struct.unpack_from("<I", image, data[2]) == (39,)

    # Load nonzero bytes into BSS so that QEMU's zero-filled RAM cannot hide a broken startup loop.
    dirty = bytearray(image)
    payload = (len(dirty) + bss[7] - 1) & -bss[7]
    dirty.extend(bytes(payload - len(dirty)) + bytes([0xA5]) * bss[6])
    bss_header = offset + 3 * PROGRAM.size
    struct.pack_into("<Q", dirty, bss_header + 8, payload)
    struct.pack_into("<Q", dirty, bss_header + 32, bss[6])
    (output / "dirty-bss.elf").write_bytes(dirty)

    bad = bytearray(image)
    struct.pack_into("<I", bad, data[2], 38)
    (output / "bad-data.elf").write_bytes(bad)


def boot(qemu, path, code, uart, timeout):
    command = [qemu, *QEMU_OPTIONS, "-device", f"loader,file={path},cpu-num=0"]
    print(f"$ {shlex.join(command)} (timeout {timeout}s)", flush=True)
    with path.with_suffix(".uart.log").open("wb") as stdout, path.with_suffix(".qemu.log").open("wb") as stderr:
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, timeout=timeout)
            actual = result.returncode
        except subprocess.TimeoutExpired:
            actual = None
    serial = path.with_suffix(".uart.log").read_bytes()
    print(f"{path.name}: {'timed out' if actual is None else f'exited {actual}'}, UART {serial!r}", flush=True)
    if actual != code or serial != uart:
        error = path.with_suffix(".qemu.log").read_text(errors="replace")
        raise SystemExit(f"{path.name}: expected status {code} and UART {uart!r}\n{error}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--compile-only", action="store_true", help="verify ELF artifacts without running QEMU")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    for name in ("boot", "returned", "managed_heap", "heap_parameters"):
        subprocess.run([args.compiler.resolve(), "build", f"tests/virt/{name}.build", "-o", output / f"{name}.elf"],
                       check=True)
    variants(output / "boot.elf", output)
    _, returned = program_headers((output / "returned.elf").read_bytes())
    assert [hdr[1] for hdr in returned] == [5, 4]
    program_headers((output / "managed_heap.elf").read_bytes())
    program_headers((output / "heap_parameters.elf").read_bytes())
    if args.compile_only:
        return
    qemu = shutil.which(os.environ.get("QEMU_SYSTEM_RISCV64", "qemu-system-riscv64"))
    if not qemu:
        parser.error("set QEMU_SYSTEM_RISCV64 to a qemu-system-riscv64 executable")
    subprocess.run([qemu, "--version"], check=True)
    boot(qemu, output / "boot.elf", 0, b"rv64 virt: ok\n", 10)
    boot(qemu, output / "dirty-bss.elf", 0, b"rv64 virt: ok\n", 10)
    boot(qemu, output / "bad-data.elf", 7, b"rv64 virt: failed\n", 10)
    boot(qemu, output / "returned.elf", None, b"rv64 virt: returned\n", 3)
    boot(qemu, output / "managed_heap.elf", 0, b"rv64 virt: managed heap ok\n", 10)
    boot(qemu, output / "heap_parameters.elf", 0, b"rv64 virt: heap parameters ok\n", 10)


if __name__ == "__main__":
    main()
