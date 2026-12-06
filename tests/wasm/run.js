"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");

function exportsOf(path, names) {
    const bytes = fs.readFileSync(path);
    assert(WebAssembly.validate(bytes));
    const module = new WebAssembly.Module(bytes);
    assert.deepEqual(WebAssembly.Module.imports(module), []);
    assert.deepEqual(WebAssembly.Module.exports(module), names.map(name => ({name, kind: "function"})));

    // Check the section list, including the absence of a start function or linear memory.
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
    assert.deepEqual(sections, [1, 3, 7, 10]);
    return new WebAssembly.Instance(module).exports;
}

for (const path of process.argv.slice(2, 5)) {
    const core = exportsOf(path, ["sum", "wide", "truncate_pointer", "widen_pointer", "offsets"]);
    assert.equal(core.sum(10), 55);
    assert.equal(core.sum(-3), -1);
    assert.equal(core.sum(0), 0);
    assert.equal(core.wide(0n), -(1n << 63n));
    assert.equal(core.wide(-1n), (1n << 63n) - 1n);
    assert.equal(core.truncate_pointer(0x1abcdef01n) >>> 0, 0xabcdef01);
    assert.equal(core.widen_pointer(-1), 0xffffffffn);
    assert.equal(core.offsets(104), -7);
}

const flow = exportsOf(process.argv[5], ["exchange", "wide_condition", "trap"]);
assert.equal(flow.exchange(3, 7, 5), 73);
assert.equal(flow.exchange(3, 7, 6), 37);
assert.equal(flow.wide_condition(0n), 0);
assert.equal(flow.wide_condition(-1n), 42);
assert.throws(() => flow.trap(), WebAssembly.RuntimeError);

const moduleExports = exportsOf(process.argv[6], ["answer", "alias"]);
assert.equal(moduleExports.answer(41), 42);
assert.equal(moduleExports.alias(-1), 0);

const encoding = exportsOf(process.argv[7], ["compute", "alias"]);
assert.equal(encoding.compute(255, 65539), 1);
assert.equal(encoding.alias(2, 1), 4);
