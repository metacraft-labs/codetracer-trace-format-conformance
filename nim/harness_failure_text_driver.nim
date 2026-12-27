## Minimal driver for `test_crossread_harness_failure_text`.
##
## That test compiles this file with `-d:release` and points `generator` at a
## program that exits non-zero with more than 2 KB of output. It calls
## `streamCrossRead`, the helper the real cross-reads use. `just test-nim`
## globs `nim/test_*.nim` only, and this driver is meant to fail, so it lives
## outside that glob.

import std/os
import crossread_harness

if paramCount() != 1:
  stderr.writeLine "usage: harness_failure_text_driver <repository-relative generator>"
  quit 2

streamCrossRead(
  label = "harness_failure_text",
  generator = paramStr(1),
  rustTest = "not_reached",
  sidecarSuffix = ".sidecar",
  fixtureVar = "CT_HARNESS_FAILURE_FIXTURE",
  sidecarVar = "CT_HARNESS_FAILURE_SIDECAR",
  failure = "Rust reader failed")
