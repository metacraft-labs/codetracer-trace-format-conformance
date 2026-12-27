## A failed half must still be diagnosable when the harness is built `-d:release`.
##
## The cross-read drivers are compiled that way (`just test-nim`). Nim's
## unhandled-exception report then keeps the message in a fixed buffer of
## about 2000 bytes and, when the message does not fit, omits it. The run
## prints `Error: unhandled exception:  [AssertionDefect]` and nothing about
## the half, the reader or the reason. That is the report on the runs whose
## captured output is long enough to need reading.
##
## This compiles `harness_failure_text_driver.nim` (it calls `streamCrossRead`)
## with `-d:release`, forces fixture generation to exit with more than 2 KB of
## output, and requires that output, the half's name and the exit code on the
## driver's stderr.

import std/[os, osproc, strtabs, strutils]
import crossread_harness
import runtime_nim_compile

const
  marker = "HARNESS_FAILURE_OUTPUT_MARKER"
  halfExit = 23
  # Past the release-mode buffer, so a message that embeds this output is
  # dropped whole rather than truncated.
  payloadBytes = 4096
  halfName = "fixture generation"

proc capturedOutput(): string =
  result = marker & "\n"
  for _ in 1 .. payloadBytes:
    result.add 'x'
  result.add '\n'

proc writeGenerator(path: string) =
  var src = ""
  src.add "stdout.write(\"" & marker & "\\n\")\n"
  src.add "for _ in 1 .. " & $payloadBytes & ":\n"
  src.add "  stdout.write(\"x\")\n"
  src.add "stdout.write(\"\\n\")\n"
  src.add "stdout.flushFile()\n"
  src.add "quit(" & $halfExit & ")\n"
  writeFile(path, src)

proc fail(msg, err: string) {.noreturn.} =
  stderr.writeLine "release driver stderr (" & $err.len & " bytes) follows:"
  stderr.write err
  if err.len == 0 or err[^1] != '\n':
    stderr.write '\n'
  stderr.flushFile()
  doAssert false, msg

proc main() =
  doAssert payloadBytes > 2048
  doAssert capturedOutput().len > 2048

  let root = conformanceRoot()
  let scratchName = "harness_failure_text_" & $getCurrentProcessId()
  let scratch = root / "build" / scratchName
  createDir(scratch)
  try:
    let relGen = "build" / scratchName / "gen_fail.nim"
    writeGenerator(root / relGen)

    # Built as the cross-read drivers are: release, with this test's own
    # toolchain (`runtime_nim_compile.nim`), not whatever `nim` is ambient.
    let driverSrc = currentSourcePath().parentDir() /
      "harness_failure_text_driver.nim"
    let bin = scratch / "driver"
    let compile = compileWithTestToolchain(driverSrc, bin,
      scratch / "nimcache", flags = "-d:release")
    if compile.exitCode != 0:
      fail("release driver failed to compile (exit " & $compile.exitCode & ")",
        compile.output)

    # The driver fails by design, so `streamCrossRead` never removes its
    # temporary directory. Root that directory in `scratch`, which is removed.
    var env = newStringTable(modeCaseSensitive)
    for k, v in envPairs():
      env[k] = v
    for k in ["TMPDIR", "TMP", "TEMP"]:
      env[k] = scratch
    let errPath = scratch / "stderr.txt"
    let run = execCmdEx(quoteShell(bin) & " " & quoteShell(relGen) &
      " > " & quoteShell(scratch / "stdout.txt") &
      " 2> " & quoteShell(errPath), env = env, workingDir = root)
    let err = readFile(errPath)
    if run.exitCode == 0:
      fail("the release driver exited 0; fixture generation must fail", err)

    var missing: seq[string]
    if capturedOutput() notin err:
      missing.add "the failed half's output"
    if halfName notin err:
      missing.add "the half name"
    if ("exit code " & $halfExit) notin err:
      missing.add "the exit code"
    if missing.len != 0:
      fail("stderr is missing " & missing.join(" and "), err)
  finally:
    removeDir(scratch)

  echo "PASS: release-mode cross-read failure keeps the half's output, name and exit code"

main()
