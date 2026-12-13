"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const directory = process.argv[2];

function exportsOf(file, names, sectionsExpected = [1, 3, 7, 10]) {
    const bytes = fs.readFileSync(`${directory}/${file}.wasm`);
    assert(WebAssembly.validate(bytes));
    const module = new WebAssembly.Module(bytes);
    assert.deepEqual(WebAssembly.Module.imports(module), []);
    assert.deepEqual(WebAssembly.Module.exports(module), names.map(name => ({
        name, kind: name === "memory" ? "memory" : "function"
    })));

    // Check section order and absence of implicit startup or storage.
    const sections = [];
    for (let position = 8; position < bytes.length;) {
        sections.push(bytes[position++]);
        let size = 0, shift = 0, octet;
        do {
            octet = bytes[position++];
            size += (octet & 127) * 2 ** shift;
            shift += 7;
        } while (octet & 128);
        position += size;
    }
    assert.deepEqual(sections, sectionsExpected);
    return new WebAssembly.Instance(module).exports;
}

for (const name of ["core", "optimized", "roundtrip"]) {
    const core = exportsOf(name, ["sum", "wide", "truncate_pointer", "widen_pointer", "offsets"]);
    assert.equal(core.sum(10), 55);
    assert.equal(core.sum(-3), -1);
    assert.equal(core.sum(0), 0);
    assert.equal(core.wide(0n), -(1n << 63n));
    assert.equal(core.wide(-1n), (1n << 63n) - 1n);
    assert.equal(core.truncate_pointer(0x1abcdef01n) >>> 0, 0xabcdef01);
    assert.equal(core.widen_pointer(-1), 0xffffffffn);
    assert.equal(core.offsets(104), -7);
}

for (const name of ["boolean", "nullptr", "empty_initializers", "static_assertions"]) {
    const program = new WebAssembly.Module(fs.readFileSync(`${directory}/${name}.wasm`));
    assert.equal(new WebAssembly.Instance(program).exports.run(), 42);
}

for (const name of ["dead-parameters-0", "dead-parameters-1"]) {
    const program = exportsOf(name, ["run", "checked"], [1, 3, 5, 6, 7, 10]);
    assert.equal(program.run(), 42);
    assert.equal(program.checked(7n), 42);
    assert.throws(() => program.checked(0n), WebAssembly.RuntimeError);
}

for (const name of ["constant-normalization-0", "constant-normalization-1"]) {
    assert.equal(exportsOf(name, ["run"]).run(), 42);
}

const span = exportsOf("span", ["read"], [1, 3, 5, 6, 7, 10]);
assert.equal(span.read(1), 42);
assert.throws(() => span.read(3), WebAssembly.RuntimeError);

const unreachable = new WebAssembly.Module(fs.readFileSync(`${directory}/unreachable.wasm`));
const unreachableExports = new WebAssembly.Instance(unreachable).exports;
assert.equal(unreachableExports.probe(0), 42);
assert.throws(() => unreachableExports.probe(1), WebAssembly.RuntimeError);
assert.throws(() => unreachableExports.run(), WebAssembly.RuntimeError);

const flow = exportsOf("flow", ["exchange", "wide_condition", "trap"]);
assert.equal(flow.exchange(3, 7, 5), 73);
assert.equal(flow.exchange(3, 7, 6), 37);
assert.equal(flow.wide_condition(0n), 0);
assert.equal(flow.wide_condition(-1n), 42);
assert.throws(() => flow.trap(), WebAssembly.RuntimeError);

const dispatch = exportsOf("dispatch", ["dispatch", "repeat", "iterations"], [1, 3, 5, 7, 10]);
const expectedTable = [0x0e];
const labels = [256, ...Array.from({ length: 256 }, (_, i) => i), 257];
for (const label of labels) {
    if (label < 128)
        expectedTable.push(label);
    else
        expectedTable.push(0x80 | (label & 0x7f), label >> 7);
}
assert(fs.readFileSync(`${directory}/dispatch.wasm`).includes(Buffer.from(expectedTable)));
assert.equal(dispatch.dispatch(0, 0), 0);
assert.equal(dispatch.dispatch(9, 0), 45);
assert.equal(dispatch.dispatch(9, 1), 255);
assert.equal(dispatch.iterations(), 0);
assert.throws(() => dispatch.repeat(), WebAssembly.RuntimeError);
assert.equal(dispatch.iterations(), 5);

for (const name of ["stack-operands-0", "stack-operands-1"]) {
    const ops = exportsOf(name, ["chain", "mixed", "values", "earlier", "ordered", "observed", "framed", "recurrence", "wide_locals"],
        [1, 3, 5, 6, 7, 10]);
    const bytes = fs.readFileSync(`${directory}/${name}.wasm`);
    // chain: no declared locals, two parameter reads, and the result left on the operand stack.
    assert(bytes.includes(Buffer.from([0x00, 0x20, 0x00, 0xad, 0x42, 0x05, 0x7e, 0x20, 0x01, 0x7d, 0x0f, 0x0b])));
    assert.equal(ops.chain(-1, 9n), 21474836466n);
    const wide = 0x200000005n;
    for (let i = 0; i < 4100; ++i) {
        const swapped = (i & 1) ? 0x100000007n : wide;
        assert.equal(ops.mixed(i & 1, wide, 129), (wide ^ swapped) + 129n);
    }
    assert.equal(ops.values(100, 4), 31);
    assert.equal(ops.observed(), 103);
    assert.equal(ops.earlier(0), 0);
    assert.equal(ops.earlier(12), 41);
    assert.throws(() => ops.ordered(0), WebAssembly.RuntimeError);
    assert.equal(ops.observed(), 13);
    assert.equal(ops.ordered(3), 33);
    assert.equal(ops.observed(), 33);
    assert.equal(ops.framed(29), 29);
    assert.equal(ops.recurrence(0, 0x521), 0x521);
    assert.equal(ops.recurrence(1, 0x521), -1640530214);
    assert.equal(ops.wide_locals(19), 10855);
    if (name === "stack-operands-0") {
        assert(bytes.includes(Buffer.from([0x01, 0x82, 0x01, 0x7f]))); // 130 declared i32 locals.
        assert(bytes.includes(Buffer.from([0x20, 0x82, 0x01])));       // local.get 130.
    }
}

const full = exportsOf("full-locals", ["run", "memory"], [1, 3, 5, 6, 7, 10]);
const fullBytes = fs.readFileSync(`${directory}/full-locals.wasm`);
assert(fullBytes.includes(Buffer.from([0x20, 0x80, 0x20]))); // local.get 4096.
assert(fullBytes.includes(Buffer.from([0x20, 0x81, 0x20]))); // local.get 4097.
const high = 0x71234567abcdef01n;
const fullMemory = new DataView(full.memory.buffer);
fullMemory.setBigUint64(16, high, true);
fullMemory.setBigUint64(24, high + 1n, true);
assert.equal(full.run(16, 42n, 24), high + 1n);
assert.equal(fullMemory.getBigUint64(16, true), high);

const moduleExports = exportsOf("module", ["answer", "alias"]);
assert.equal(moduleExports.answer(41), 42);
assert.equal(moduleExports.alias(-1), 0);
const privateExports = exportsOf("private", ["answer", "alias"]);
assert.equal(privateExports.answer(41), 42);
assert.equal(privateExports.alias(-1), 0);

const encoding = exportsOf("encoding", ["compute", "alias"]);
assert.equal(encoding.compute(255, 65539), 1);
assert.equal(encoding.alias(2, 1), 4);

const memorySections = [1, 3, 5, 6, 7, 10, 11];
for (const name of ["memory", "memory-optimized"]) {
    const memory = exportsOf(name, ["step", "widths", "current_total", "byte_at", "memory"], memorySections);
    assert.equal(memory.current_total(), 0);
    assert.equal(memory.step(3), 80);
    assert.equal(memory.current_total(), 37);
    assert.equal(memory.step(-1), 103);
    assert.equal(memory.current_total(), 67);
    assert.equal(memory.widths(), 65782);
    const bytes = new Uint8Array(memory.memory.buffer);
    assert.equal(bytes.length, 17 * 65536);
    bytes[bytes.length - 1] = 173;
    assert.equal(memory.byte_at(bytes.length - 1), 173);
    assert.throws(() => memory.byte_at(bytes.length), WebAssembly.RuntimeError);
    assert.throws(() => memory.memory.grow(1), RangeError);
}

const objectModules = exportsOf("modules-object", ["step"], memorySections);
assert.equal(objectModules.step(3), 80);
for (const name of ["objects", "reversed"]) {
    const linked = exportsOf(name, ["answer"], [1, 3, 5, 7, 10, 11]);
    assert.equal(linked.answer(), 25);
}
const privateC = exportsOf("private-c", ["helper"], [1, 3, 5, 7, 10, 11]);
assert.equal(privateC.helper(), 8);
const large = exportsOf("large", ["answer"], [1, 3, 5, 7, 10, 11]);
assert.equal(large.answer(), 240);
const single = exportsOf("single", ["answer", "run"]);
assert.equal(single.answer(), 42);
assert.equal(single.run(), 0);

const memoryEncoding = exportsOf("memory-encoding", ["read", "memory"], memorySections);
assert.equal(memoryEncoding.read(), 256);
const view = new DataView(memoryEncoding.memory.buffer);
assert.equal(view.getUint8(17), 255);
assert.equal(view.getUint16(24, true), 2);
assert.equal(view.getUint32(36, true), 17);

const stack = exportsOf("stack", ["recurse"], [1, 3, 5, 6, 7, 10]);
assert.equal(stack.recurse(15), 120);
assert.equal(stack.recurse(15), 120);
assert.throws(() => stack.recurse(16), WebAssembly.RuntimeError);
