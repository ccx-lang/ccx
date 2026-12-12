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
