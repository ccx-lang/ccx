#!/usr/bin/env python3
"""Compare one executed ARM64 function path with a fixed LLVM CPU model."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import sys


TRIPLE = "arm64-apple-macos"
RETURN_OPS = {"ret", "retaa", "retab"}


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def trace_in_lldb(config_path):
    """Run inside LLDB's embedded Python interpreter."""
    import lldb

    config = json.loads(Path(config_path).read_text())
    try:
        write_json(Path(config["trace"]), capture_path(lldb, config))
    except (OSError, ValueError) as error:
        print(f"Cycle trace: {error}", flush=True)


def capture_path(lldb, config):
    binary = Path(config["image"])
    debugger = lldb.debugger
    debugger.SetAsync(False)
    debugger.HandleCommand("settings set target.skip-prologue false")
    target = debugger.CreateTarget(str(binary))
    if not target.IsValid() or not target.GetTriple().startswith(("arm64-", "aarch64-")):
        raise ValueError(f"{binary}: an ARM64 executable is required")
    breakpoint = target.BreakpointCreateByName(config["symbol"], binary.name)
    if breakpoint.GetNumLocations() != 1:
        raise ValueError(f"{binary}: expected one location for {config['symbol']}")

    target.SetLaunchInfo(lldb.SBLaunchInfo(config["arguments"]))
    launched = lldb.SBCommandReturnObject()
    debugger.GetCommandInterpreter().HandleCommand("process launch", launched)
    if not launched.Succeeded():
        raise ValueError(f"{binary}: {launched.GetError()}")
    return read_path(lldb, target, breakpoint, target.GetProcess(), config)


def read_path(lldb, target, breakpoint, process, config):
    binary = config["image"]
    thread = process.GetSelectedThread()
    if (process.GetState() != lldb.eStateStopped
        or thread.GetStopReason() != lldb.eStopReasonBreakpoint
        or thread.GetStopReasonDataAtIndex(0) != breakpoint.GetID()):
        raise ValueError(f"{binary}: the program did not reach {config['symbol']}")

    frame = thread.GetFrameAtIndex(0)
    symbol = frame.GetSymbol()
    start = symbol.GetStartAddress().GetLoadAddress(target)
    end = symbol.GetEndAddress().GetLoadAddress(target)
    if not symbol.IsValid() or frame.GetPC() != start or end == lldb.LLDB_INVALID_ADDRESS or end <= start:
        raise ValueError(f"{binary}: missing exact entry or extent for {config['symbol']}")
    breakpoint.SetEnabled(False)

    trace = []
    error = lldb.SBError()
    for _ in range(config["max_instructions"]):
        frame = thread.GetFrameAtIndex(0)
        pc = frame.GetPC()
        if not start <= pc < end:
            raise ValueError(f"{binary}: control left {config['symbol']} before return")
        instructions = target.ReadInstructions(frame.GetPCAddress(), 1)
        instruction = instructions.GetInstructionAtIndex(0)
        if not instruction.IsValid() or instruction.GetByteSize() != 4:
            raise ValueError(f"{binary}: could not decode instruction at +0x{pc - start:x}")
        mnemonic = instruction.GetMnemonic(target)
        operands = instruction.GetOperands(target)
        if mnemonic == "bl" or mnemonic.startswith("blr"):
            raise ValueError(f"{binary}: {config['symbol']} calls another function at +0x{pc - start:x}")
        word = instruction.GetData(target).GetUnsignedInt32(error, 0)
        if error.Fail():
            raise ValueError(f"{binary}: could not read instruction at +0x{pc - start:x}")
        trace.append({
            "offset": pc - start, "bytes": word.to_bytes(4, "little").hex(),
            "mnemonic": mnemonic, "operands": operands,
        })
        if mnemonic in RETURN_OPS:
            return trace
        thread.StepInstruction(False)
        if process.GetState() != lldb.eStateStopped or thread.GetStopReason() not in (
            lldb.eStopReasonPlanComplete, lldb.eStopReasonTrace
        ):
            raise ValueError(f"{binary}: execution stopped after +0x{pc - start:x}")
    raise ValueError(f"{binary}: exceeded the limit of {config['max_instructions']} instructions")


def model_instruction(row):
    mnemonic, operands = row["mnemonic"], row["operands"]
    word = int.from_bytes(bytes.fromhex(row["bytes"]), "little")
    displacement = 0
    label = "Lcycle_end"
    if mnemonic == "b":
        displacement = 0x03ffffff
    elif mnemonic.startswith(("b.", "bc.")) or mnemonic in {"cbz", "cbnz"}:
        displacement = 0x00ffffe0
    elif mnemonic in {"tbz", "tbnz"}:
        displacement = 0x0007ffe0
    elif mnemonic in {"adr", "adrp"}:
        displacement = 0x60ffffe0
        if mnemonic == "adrp":
            label += "@PAGE"
    elif word & 0x3b000000 == 0x18000000:  # AArch64 PC-relative literal load or prefetch.
        displacement = 0x00ffffe0
    if displacement:
        prefix, comma, _ = operands.rpartition(",")
        operands = f"{prefix}{comma} {label}".strip()
    return f"    {mnemonic} {operands}".rstrip(), displacement


def analyze(args, image, output, program_args):
    image_digest = hashlib.sha256(image.read_bytes()).hexdigest()
    output.mkdir()
    config_path = output / "launch.json"
    trace_path = output / "trace.json"
    write_json(config_path, {
        "image": str(image), "symbol": args.symbol, "arguments": program_args,
        "trace": str(trace_path), "max_instructions": args.max_instructions,
    })
    script = str(Path(__file__).resolve())
    command = f"script import runpy; runpy.run_path({script!r})['trace_in_lldb']({str(config_path)!r})"
    log_path = output / "lldb.log"
    with log_path.open("w") as stream:
        debug = subprocess.run([args.lldb, "--batch", "--no-lldbinit", "-o", command],
                               stdout=stream, stderr=subprocess.STDOUT, timeout=args.timeout)
    if debug.returncode != 0 or not trace_path.is_file():
        raise ValueError(f"{image}: capture failed. See {log_path}")
    trace = json.loads(trace_path.read_text())
    model = [model_instruction(row) for row in trace]
    assembly = output / "path.s"
    assembly.write_text(".text\n" + "\n".join(line for line, _ in model) + "\nLcycle_end:\n")

    run = subprocess.run([
        args.llvm_mca, f"-mtriple={TRIPLE}", f"-mcpu={args.cpu}", "-iterations=1",
        "--show-encoding", assembly,
    ], capture_output=True, text=True, timeout=args.timeout)
    report_path = output / "llvm-mca.txt"
    report_path.write_text(run.stdout)
    (output / "llvm-mca.stderr").write_text(run.stderr)
    if run.returncode:
        raise ValueError(f"{image}: llvm-mca failed. See {output / 'llvm-mca.stderr'}")
    report = run.stdout
    counts = re.search(r"^Instructions:\s+(\d+)\nTotal Cycles:\s+(\d+)$", report, re.M)
    if not counts or int(counts[1]) != len(trace):
        raise ValueError(f"{image}: the report does not cover the full trace. See {report_path}")

    info = report.partition("Instruction Info:")[2].partition("Resources:")[0]
    encodings = re.findall(r"\s([0-9a-f]{2}(?: [0-9a-f]{2}){3})\s{2,}\S", info)
    if len(encodings) != len(trace):
        raise ValueError(f"{image}: missing instruction encodings. See {report_path}")
    for row, (_, displacement), encoding in zip(trace, model, encodings):
        original = int.from_bytes(bytes.fromhex(row["bytes"]), "little")
        modeled = int.from_bytes(bytes.fromhex(encoding), "little")
        if (original ^ modeled) & ~displacement:
            raise ValueError(f"{image}: model encoding changed at +0x{row['offset']:x}. See {report_path}")

    if hashlib.sha256(image.read_bytes()).hexdigest() != image_digest:
        raise ValueError(f"{image}: executable changed during analysis")
    return {
        "image": str(image), "sha256": image_digest,
        "instructions": int(counts[1]), "cycles": int(counts[2]),
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    program_args = []
    if "--" in argv:
        boundary = argv.index("--")
        program_args = argv[boundary + 1:]
        argv = argv[:boundary]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path, help="baseline executable")
    parser.add_argument("after", type=Path, help="candidate executable")
    parser.add_argument("output", type=Path, help="new directory for trace, assembly, and reports")
    parser.add_argument("--symbol", required=True, help="function entered by both executables")
    parser.add_argument("--cpu", required=True, help="fixed llvm-mca CPU model, such as apple-m1")
    parser.add_argument("--llvm-mca", default="llvm-mca", help="LLVM Machine Code Analyzer executable")
    parser.add_argument("--lldb", default="lldb", help="LLDB executable with its Python module")
    parser.add_argument("--max-instructions", type=int, default=4096, help="trace limit per executable")
    parser.add_argument("--timeout", type=int, default=120, help="time limit in seconds for each subprocess")
    args = parser.parse_args(argv)
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        parser.error("tracing requires macOS ARM64")
    if not args.cpu.strip() or args.cpu in {"native", "help"}:
        parser.error("--cpu must name a fixed LLVM scheduling model")
    if args.max_instructions < 1 or args.timeout < 1:
        parser.error("--max-instructions and --timeout must be positive")

    try:
        images = {key: getattr(args, key).resolve(strict=True) for key in ("before", "after")}
        output = args.output.resolve()
        mca_version = subprocess.check_output([args.llvm_mca, "--version"], text=True, timeout=args.timeout)
        lldb_version = subprocess.check_output([args.lldb, "--version"], text=True, timeout=args.timeout)
        output.mkdir(parents=True)
        report = {
            "target": TRIPLE, "cpu": args.cpu,
            "llvm_mca": mca_version.strip(), "lldb": lldb_version.strip(),
            "symbol": args.symbol, "arguments": program_args,
        }
        for key, image in images.items():
            report[key] = analyze(args, image, output / key, program_args)
        write_json(output / "report.json", report)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    before, after = report["before"], report["after"]
    print(f"Instructions  {before['instructions']} -> {after['instructions']}")
    print(f"Model cycles  {before['cycles']} -> {after['cycles']}")
    print(output / "report.json")


if __name__ == "__main__":
    main()
