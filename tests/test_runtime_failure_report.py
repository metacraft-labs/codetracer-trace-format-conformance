"""The runtime constructor's failure report prints only audited public fields.

ci/acquire-entry-runtime.sh prints ci/report-runtime-constructor-failure.py's
summary of the constructor's receipts into the public CI log when the entry
runtime cannot be prepared. The receipts are written by code that has seen
diagnostic bodies, so the summary may carry only values drawn from fixed sets:
booleans, the known exception types and refusal messages, the known stage
names, bounded integers, SHA-256 digests, the fixed classifier names and the
known Nix activities, results and commands. Anything else is left out, never
copied through.

No mocks: this loads the real script and runs its `summarize` and its
command line on receipts written into a scratch directory.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "ci" / "report-runtime-constructor-failure.py"


def load():
    spec = importlib.util.spec_from_file_location("report_runtime_constructor_failure", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REPORT = load()
SECRET = "ghp_" + "S3cr3tDiagnosticBodyThatMustNotLeak"
DIGEST = "0123456789abcdef" * 4


def stage_rows(**stage):
    return REPORT.summarize({"stages": [stage]}, "runtime/constructor.json")["stages"]


class Summary(unittest.TestCase):
    def test_a_receipt_that_is_not_an_object_is_reported_as_unaccepted(self):
        for value in ([], "text", 7, None):
            self.assertEqual(REPORT.summarize(value, "runtime/constructor.json"),
                             {"receipt": "runtime/constructor.json", "available": True,
                              "schemaAccepted": False})

    def test_outcome_flags_are_copied_only_as_booleans(self):
        summary = REPORT.summarize({"finished": True, "success": False, "finalGuards": True}, "r")
        self.assertEqual(summary, {"receipt": "r", "available": True, "finished": True,
                                   "success": False, "finalGuards": True, "stages": []})
        summary = REPORT.summarize({"finished": 1, "success": "false", "finalGuards": SECRET}, "r")
        self.assertEqual(summary, {"receipt": "r", "available": True, "stages": []})

    def test_failure_type_and_message_are_reported_only_when_known(self):
        message = REPORT.MESSAGES[5]
        summary = REPORT.summarize({"failureType": "RuntimeError", "failure": message}, "r")
        self.assertEqual(summary["failureType"], "RuntimeError")
        self.assertEqual(summary["failureMessage"], message)
        self.assertEqual(summary["failureId"], "constant-refusal-5")
        self.assertEqual(REPORT.summarize({"failure": REPORT.MESSAGES[0]}, "r")["failureId"],
                         "constant-refusal-0")
        summary = REPORT.summarize({"failureType": SECRET, "failure": "Changed peer index: " + SECRET}, "r")
        self.assertEqual(summary, {"receipt": "r", "available": True, "stages": []})

    def test_stage_names_are_known_stage_ids_from_name_or_role(self):
        stage = REPORT.STAGES[3]
        self.assertEqual(stage_rows(name=stage), [{"stageId": stage}])
        self.assertEqual(stage_rows(role=stage), [{"stageId": stage}],
                         "run_child records its stage under `role`")
        self.assertEqual(stage_rows(name=SECRET, exitCode=1), [{"exitCode": 1}])

    def test_stage_numbers_are_integers_and_digests_are_exact(self):
        rows = stage_rows(exit=2, exitCode=1, stderrBytes=40, stderrSha256=DIGEST)
        self.assertEqual(rows, [{"exit": 2, "exitCode": 1, "stderrBytes": 40, "stderrSha256": DIGEST}])
        rows = stage_rows(exitCode=True, stderrBytes="40", stderrSha256=DIGEST + SECRET, exit=1)
        self.assertEqual(rows, [{"exit": 1}], "a boolean is not an exit code; a digest is exactly 64 hex digits")
        self.assertEqual(stage_rows(stderrSha256=DIGEST.upper(), exit=0), [{"exit": 0}])

    def test_stages_that_carry_nothing_audited_are_left_out(self):
        summary = REPORT.summarize({"stages": [{"name": SECRET}, "text", 3, {"exitCode": 1}]}, "r")
        self.assertEqual(summary["stages"], [{"exitCode": 1}])
        for stages in ({"name": REPORT.STAGES[0]}, None):
            self.assertEqual(REPORT.summarize({"stages": stages}, "r")["stages"], [])

    def test_failure_classes_are_the_fixed_classifiers_with_boolean_values(self):
        classes = {"permissionDenied": True, "nixHttp403Reported": False, "hashMismatch": "yes",
                   SECRET: True}
        rows = stage_rows(nonsecretFailureClassification={"classes": classes})
        self.assertEqual(rows, [{"fixedFailureClasses": {"permissionDenied": True,
                                                         "nixHttp403Reported": False}}])
        rows = stage_rows(exit=1, nonsecretFailureClassification={"classes": {SECRET: True}})
        self.assertEqual(rows, [{"exit": 1}], "no audited class, no class field")

    def test_structured_observation_counts_are_bounded_integers(self):
        observation = {"jsonRecords": 0, "malformedRecords": 1000000, "errorMessages": 1000001,
                       "errorsWithPosition": -1, "errorsWithTrace": True}
        rows = stage_rows(nonsecretFailureClassification={"nixStructuredObservation": observation})
        self.assertEqual(rows, [{"nixStructuredObservation": {"jsonRecords": 0, "malformedRecords": 1000000}}])

    def test_structured_observation_names_are_known_sorted_and_unique(self):
        observation = {"activitiesObserved": ["realise", "build", SECRET, "build", 7],
                       "resultsObserved": ["setPhase", "buildLogLine", "copyPath"]}
        rows = stage_rows(nonsecretFailureClassification={"nixStructuredObservation": observation})
        self.assertEqual(rows, [{"nixStructuredObservation": {"activitiesObserved": ["build", "realise"],
                                                              "resultsObserved": ["buildLogLine", "setPhase"]}}])

    def test_an_observation_with_nothing_audited_still_shows_it_was_made(self):
        rows = stage_rows(nonsecretFailureClassification={"nixStructuredObservation": {"jsonRecords": SECRET}})
        self.assertEqual(rows, [{"nixStructuredObservation": {}}])

    def test_missing_commands_are_known_commands_only(self):
        rows = stage_rows(nonsecretFailureClassification={"knownMissingCommands": ["nix", SECRET, "git", "nix"]})
        self.assertEqual(rows, [{"knownMissingCommands": ["git", "nix"]}])
        rows = stage_rows(exit=1, nonsecretFailureClassification={"knownMissingCommands": [SECRET]})
        self.assertEqual(rows, [{"exit": 1}])

    def test_nothing_unaudited_reaches_the_summary(self):
        receipt = {
            "finished": True, "success": False, "failureType": "OSError", "failure": SECRET,
            "diagnostics": SECRET,
            "stages": [{"role": REPORT.STAGES[1], "exitCode": 1, "stderr": SECRET,
                        "nonsecretFailureClassification": {
                            "sourceRefusalPrefixes": [{"literalRefusalPrefix": SECRET}],
                            "classes": {"fallback": True}, "scope": SECRET}}],
        }
        self.assertNotIn("S3cr3t", json.dumps(REPORT.summarize(receipt, "r")))


class CommandLine(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        (self.base / "runtime").mkdir()

    def report(self):
        run = subprocess.run([sys.executable, "-B", str(SCRIPT), str(self.base)],
                             capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.splitlines()

    def test_each_receipt_is_reported_in_order_with_sorted_keys(self):
        (self.base / "runtime" / "constructor.json").write_text(json.dumps({"success": False, "finished": True}))
        (self.base / "runtime" / "peer-runtime-proof.json").write_text(json.dumps(["not", "an", "object"]))
        self.assertEqual(self.report(), [
            ('{"available": true, "finished": true, "receipt": "runtime/constructor.json", '
             '"stages": [], "success": false}'),
            '{"available": true, "receipt": "runtime/peer-runtime-proof.json", "schemaAccepted": false}',
        ])

    def test_absent_and_linked_receipts_are_unavailable(self):
        outside = self.base / "outside.json"
        outside.write_text(json.dumps({"success": True}))
        os.symlink(outside, self.base / "runtime" / "peer-runtime-proof.json")
        self.assertEqual([json.loads(line) for line in self.report()], [
            {"receipt": "runtime/constructor.json", "available": False},
            {"receipt": "runtime/peer-runtime-proof.json", "available": False},
        ])


if __name__ == "__main__":
    unittest.main()
