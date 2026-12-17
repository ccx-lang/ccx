"""Translate weighted executable PCs to CCX source keys or machine loop counts."""

import argparse
from bisect import bisect_right
from binascii import unhexlify
from collections import Counter, defaultdict
from hashlib import sha256
from mmap import ACCESS_READ, mmap
from pathlib import Path
import re
import struct
from tempfile import NamedTemporaryFile


MAX_U32 = (1 << 32) - 1
MAX_U64 = (1 << 64) - 1
INPUT_LIMIT = 128 * 1024 * 1024
PROFILE_LIMIT = 16 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(field, limit=MAX_U64):
    require(field.isdigit() and len(field) <= 20, "invalid decimal field")
    value = int(field)
    require(value <= limit, "numeric field exceeds its limit")
    return value


def hex_field(field, length=None):
    require(field and len(field) % 2 == 0, "invalid hexadecimal field")
    value = unhexlify(field)
    if length is None:
        require(b"\0" not in value, "source name contains NUL")
    else:
        require(len(value) == length, "invalid SHA-256 field")
    return value


def field(line, name):
    label, sep, value = line.partition(b" ")
    require(label == name and sep and value, f"expected {name.decode()} field")
    return value


def read_lines(path):
    with path.open("rb") as stream:
        data = stream.read(INPUT_LIMIT + 1)
    require(len(data) <= INPUT_LIMIT, f"input exceeds size limit: {path}")
    return data.splitlines()


def executable_text(image):
    """Return the executable's text VMA and size from its loadable text section."""
    sections = []
    if image[:4] == b"\x7fELF":
        require(image[4:6] == b"\x02\x01" and struct.unpack_from("<H", image, 16)[0] == 2,
                "expected a little-endian ELF64 executable")
        table, = struct.unpack_from("<Q", image, 40)
        width, count, names = struct.unpack_from("<HHH", image, 58)
        require(width == 64 and names < count and table + width * count <= len(image),
                "invalid ELF section table")
        strings, length = struct.unpack_from("<QQ", image, table + width * names + 24)
        require(strings + length <= len(image), "invalid ELF section names")
        names = image[strings:strings + length]
        for i in range(count):
            name, kind, flags, address, offset, size = struct.unpack_from("<IIQQQQ", image, table + width * i)
            if names[name:name + 6] == b".text\0" and kind == 1 and flags & 6 == 6:
                sections.append((address, offset, size))
    elif image[:4] == b"\xcf\xfa\xed\xfe":
        kind, count, commands_size = struct.unpack_from("<III", image, 12)
        end = 32 + commands_size
        require(kind == 2 and end <= len(image), "expected a Mach-O 64-bit executable")
        cursor = 32
        for _ in range(count):
            require(cursor + 8 <= end, "invalid Mach-O load command")
            command, width = struct.unpack_from("<II", image, cursor)
            require(8 <= width <= end - cursor, "invalid Mach-O load command size")
            if command == 0x19:
                require(width >= 72, "invalid Mach-O segment")
                protection, section_count = struct.unpack_from("<II", image, cursor + 60)
                require(72 + 80 * section_count <= width, "invalid Mach-O section table")
                for i in range(section_count):
                    section = cursor + 72 + i * 80
                    name, segment, address, size, offset = struct.unpack_from("<16s16sQQI", image, section)
                    if (name.rstrip(b"\0") == b"__text" and segment.rstrip(b"\0") == b"__TEXT"
                            and protection & 4):
                        sections.append((address, offset, size))
            cursor += width
    elif image[:2] == b"MZ":
        header, = struct.unpack_from("<I", image, 60)
        require(image[header:header + 4] == b"PE\0\0", "invalid PE signature")
        count, = struct.unpack_from("<H", image, header + 6)
        optional, characteristics = struct.unpack_from("<HH", image, header + 20)
        start = header + 24
        require(optional >= 32 and characteristics & 2 and struct.unpack_from("<H", image, start)[0] == 0x20B,
                "expected a PE32+ executable")
        base, = struct.unpack_from("<Q", image, start + 24)
        table = start + optional
        require(table + 40 * count <= len(image), "invalid PE section table")
        for i in range(count):
            at = table + 40 * i
            name, size, rva, raw_size, offset = struct.unpack_from("<8sIIII", image, at)
            flags, = struct.unpack_from("<I", image, at + 36)
            if name.rstrip(b"\0") == b".text" and flags & 0x20000000 and size <= raw_size:
                sections.append((base + rva, offset, size))
    require(len(sections) == 1, "executable must have one supported text section")
    base, offset, size = sections[0]
    require(size and offset + size <= len(image) and base + size <= MAX_U64,
            "executable text section is out of range")
    return base, size


def map_target(lines, digest, text_base):
    require(hex_field(field(lines[1], b"sha256"), 32) == digest,
            "address map SHA-256 does not match executable")
    target = field(lines[2], b"target")
    require(re.fullmatch(rb"[A-Za-z0-9_][A-Za-z0-9_.-]*", target), "invalid address map target")
    require(field(lines[3], b"address-space") == b"vma", "feedback requires a linked VMA address map")
    require(number(field(lines[4], b"text-base")) == text_base,
            "address map text base does not match executable")
    return target


def source_ranges(lines, digest, text_base, text_size):
    require(len(lines) >= 6, "truncated address map")
    version = field(lines[0], b"ccx-meta-map")
    require(version in (b"1", b"2"), "unsupported address map version")
    target = map_target(lines, digest, text_base)
    if version == b"1":
        hex_field(field(lines[5], b"module"))
    elif lines[5] != b"link":
        hex_field(field(lines[5], b"manifest"))

    ranges = []
    object_base = 0 if version == b"1" else None
    previous = 0
    for line in lines[6:]:
        if version == b"2" and line.startswith(b"object "):
            fields = line.split(b" ")
            require(len(fields) == 3, "invalid address map object header")
            object_base = number(fields[1])
            require(text_base <= object_base <= text_base + text_size, "object text base is out of range")
            hex_field(fields[2])
            previous = 0
            continue
        fields = line.split(b" ")
        require(len(fields) == 8 and object_base is not None, "invalid address map row")
        first, end, anchor = number(fields[0]), number(fields[1]), number(fields[2], MAX_U32)
        first, end = first + object_base - text_base, end + object_base - text_base
        ordinal, row, column = (number(fields[i], MAX_U32) for i in (4, 6, 7))
        require(0 <= first < end <= text_size and anchor > previous and ordinal and row and column,
                "invalid address map range or coordinates")
        previous = anchor
        key = (hex_field(fields[5]), hex_field(fields[3]), ordinal)
        ranges.append((first, end, key))
    ranges.sort()
    require(all(left[1] <= right[0] for left, right in zip(ranges, ranges[1:])),
            "overlapping address map ranges")
    return target, ranges


def loop_ranges(lines, digest, text_base, text_size):
    require(len(lines) >= 5, "truncated loop map")
    version = field(lines[0], b"ccx-loop-map")
    require(version in (b"1", b"2"), "unsupported loop map version")
    target = map_target(lines, digest, text_base)
    grouped = version == b"2"
    if grouped:
        require(len(lines) >= 6, "truncated manifest loop map")
        hex_field(field(lines[5], b"manifest"))
    loops = []
    object_base = None if grouped else 0
    object_end = text_base if grouped else text_base + text_size
    for line in lines[6 if grouped else 5:]:
        fields = line.split(b" ")
        if grouped and fields[0] == b"object":
            require(len(fields) == 4, "invalid loop map object header")
            object_base = number(fields[1])
            require(object_base >= object_end, "loop map object text ranges overlap or are out of order")
            object_end = object_base + number(fields[2])
            require(object_end <= text_base + text_size, "loop map object text is outside the executable")
            hex_field(fields[3])
            continue
        require(len(fields) == 8 and fields[0] == b"loop" and object_base is not None, "invalid loop map row")
        positions = [object_base + number(value) for value in fields[1:5]]
        require(not grouped or positions[3] <= object_end, "loop map range exceeds object text")
        entry, first, head, end = (position - text_base for position in positions)
        ordinal = number(fields[6], MAX_U32)
        require(0 <= entry <= first <= head < end <= text_size and all(p % 4 == 0 for p in positions) and ordinal,
                "invalid loop map range or coordinates")
        key = (hex_field(fields[7]), hex_field(fields[5]), ordinal)
        loops.append((entry, first, end, key))
    loops.sort()
    require(all(left[2] <= right[0] for left, right in zip(loops, loops[1:])), "overlapping loop map ranges")
    key_counts = Counter(loop[3] for loop in loops)
    ranges = []
    for entry, first, end, key in loops:
        if key_counts[key] != 1:
            continue
        if entry < first:
            ranges.append((entry, first, key + (0,)))
        ranges.append((first, end, key + (1,)))
    return target, ranges


def count_samples(lines, digest, text_size, ranges):
    require(len(lines) >= 3 and lines[0] == b"ccx-pc-samples 1", "invalid PC sample header")
    require(hex_field(field(lines[1], b"sha256"), 32) == digest,
            "PC samples SHA-256 does not match executable")
    load_base = number(field(lines[2], b"text-load"))
    require(load_base + text_size <= MAX_U64, "loaded text range overflows")
    starts = [row[0] for row in ranges]
    counts = defaultdict(int)
    for line in lines[3:]:
        fields = line.split()
        require(len(fields) == 2, "each sample needs a runtime address and a count")
        address, count = map(number, fields)
        offset = address - load_base
        require(0 <= offset < text_size, "sample address is outside the loaded text")
        require(count > 0, "sample count must be positive")
        i = bisect_right(starts, offset) - 1
        if i >= 0 and offset < ranges[i][1]:
            key = ranges[i][2]
            counts[key] += count
            require(counts[key] <= MAX_U64, "source sample count overflows")
    return counts


def write_feedback(output, target, digest, counts, loops):
    if loops:
        pairs = defaultdict(lambda: [0, 0])
        for (path, symbol, ordinal, role), weight in counts.items():
            pairs[path, symbol, ordinal][role] = weight
        rows = (f'loop x"{path.hex()}" x"{symbol.hex()}" {ordinal} {entry} {body}\n'
                for (path, symbol, ordinal), (entry, body) in sorted(pairs.items()))
        version = b"ccx-loop-profile 1"
    else:
        rows = (f'sample x"{path.hex()}" x"{symbol.hex()}" {ordinal} {count}\n'
                for (path, symbol, ordinal), count in sorted(counts.items()))
        version = b"ccx-profile 1"
    temporary = None
    try:
        with NamedTemporaryFile(dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(version + b"\ntarget " + target + b'\nsha256 x"' + digest.hex().encode() + b'"\n')
            for row in rows:
                stream.write(row.encode())
                require(stream.tell() <= PROFILE_LIMIT, "profile feedback exceeds size limit")
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("map", type=Path)
    parser.add_argument("samples", type=Path)
    parser.add_argument("-o", "--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        for source in (args.image, args.map, args.samples):
            require(args.output.resolve() != source.resolve() and
                    (not args.output.exists() or not args.output.samefile(source)),
                    "feedback output names an input")
        with args.image.open("rb") as stream, mmap(stream.fileno(), 0, access=ACCESS_READ) as image:
            text_base, text_size = executable_text(image)
            digest = sha256(image).digest()
            lines = read_lines(args.map)
            loops = bool(lines and lines[0].startswith(b"ccx-loop-map "))
            if loops:
                require(image[:4] == b"\x7fELF" and struct.unpack_from("<H", image, 18)[0] == 183,
                        "loop feedback requires an AArch64 ELF executable")
        parse_ranges = loop_ranges if loops else source_ranges
        target, ranges = parse_ranges(lines, digest, text_base, text_size)
        counts = count_samples(read_lines(args.samples), digest, text_size, ranges)
        write_feedback(args.output, target, digest, counts, loops)
    except (OSError, ValueError, struct.error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
