"""The runtime constructor's failure report prints only allow-listed fields.

ci/acquire-entry-runtime.sh prints ci/report-runtime-constructor-failure.py's
summary of the constructor's receipts into the public CI log when the entry
runtime cannot be prepared. The receipts are written by code that has seen
diagnostic bodies, so the summary copies a value only when it is of the
expected kind and, for names, drawn from the script's allow-lists: booleans
for the outcome flags and the classifiers, any integer for a stage's exit
status and byte count, integers from 0 to 1000000 for the observation counts,
exact lowercase SHA-256 digests, and exception types, refusal messages, stage
names, classifier names, Nix activity and result names and command names that
the script lists. Every other key and value is left out.

These tests check that filtering with values the producers really write
(literal names, not entries read back from the allow-lists) and with
well-formed values the allow-lists do not hold. They do not check which
names the allow-lists hold: whether those match what the producers raise and
name is a separate question.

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
    # Leave no ci/__pycache__ in the checkout, with or without `python3 -B`.
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


REPORT = load()
SECRET = "ghp_" + "S3cr3tDiagnosticBodyThatMustNotLeak"
DIGEST = "0123456789abcdef" * 4
# Values the producers (ci/prepare-*-runtime.py) really write.
REFUSAL = "Changed peer index"
STAGE = "actual-locked-peer-cache-constructor"
ACTIVITIES = ["copyPath", "fileTransfer", "realise", "copyPaths", "builds", "build", "optimiseStore",
              "verifyPaths", "substitute", "queryPathInfo", "postBuildHook", "buildWaiting", "fetchTree"]
RESULTS = ["fileLinked", "buildLogLine", "untrustedPath", "corruptedPath", "setPhase", "progress",
           "setExpected", "postBuildLogLine", "fetchStatus"]
COMMANDS = ["bash", "python3", "git", "nix", "direnv", "jq", "curl", "dirname", "basename", "readlink",
            "sort", "sha256sum", "cut", "head", "sed", "grep", "tr", "mkdir", "cp", "chmod", "touch",
            "printf", "env"]
TOP_KEYS = {"receipt", "available", "finished", "success", "finalGuards", "failureType", "failureId",
            "failureMessage", "stages"}
STAGE_KEYS = {"stageId", "exit", "exitCode", "stderrBytes", "stderrSha256", "fixedFailureClasses",
              "nixStructuredObservation", "knownMissingCommands"}


def stage_rows(**stage):
    return REPORT.summarize({"stages": [stage]}, "runtime/constructor.json")["stages"]


def classification(**fields):
    return stage_rows(nonsecretFailureClassification=fields)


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

    def test_a_known_failure_is_reported_with_its_type_message_and_id(self):
        summary = REPORT.summarize({"failureType": "RuntimeError", "failure": REFUSAL}, "r")
        self.assertEqual(summary["failureType"], "RuntimeError")
        self.assertEqual(summary["failureMessage"], REFUSAL)
        # The id is the message's position in the report's own table.
        self.assertEqual(summary["failureId"], f"constant-refusal-{REPORT.MESSAGES.index(REFUSAL)}")
        self.assertEqual(REPORT.summarize({"failure": REPORT.MESSAGES[0]}, "r")["failureId"],
                         "constant-refusal-0")

    def test_unknown_failure_types_and_messages_are_left_out(self):
        for failure_type, failure in (("CalledProcessError", REFUSAL + ": " + SECRET),
                                      (SECRET, "Changed peer index and more"),
                                      (7, None)):
            summary = REPORT.summarize({"failureType": failure_type, "failure": failure}, "r")
            self.assertEqual(summary, {"receipt": "r", "available": True, "stages": []}, failure_type)

    def test_stage_names_are_known_stage_ids_from_name_or_role(self):
        self.assertEqual(stage_rows(name=STAGE), [{"stageId": STAGE}])
        self.assertEqual(stage_rows(role=STAGE), [{"stageId": STAGE}],
                         "run_child records its stage under `role`")
        for name in ("unknown-stage", SECRET):
            self.assertEqual(stage_rows(name=name, exitCode=1), [{"exitCode": 1}], name)

    def test_exit_statuses_and_byte_counts_are_any_integer(self):
        rows = stage_rows(exit=-9, exitCode=1, stderrBytes=10**12, stderrSha256=DIGEST)
        self.assertEqual(rows, [{"exit": -9, "exitCode": 1, "stderrBytes": 10**12, "stderrSha256": DIGEST}])
        rows = stage_rows(exitCode=True, stderrBytes="40", exit=1.0, stdoutBytes=3)
        self.assertEqual(rows, [], "a boolean, a string or a float is not an exit status or a count")

    def test_a_digest_is_exactly_64_lowercase_hex_digits(self):
        for digest in (DIGEST + DIGEST, DIGEST[:40], "g" * 64, DIGEST.upper(), DIGEST + SECRET,
                       DIGEST + "\n"):
            self.assertEqual(stage_rows(stderrSha256=digest, exit=0), [{"exit": 0}], digest)

    def test_failure_classes_are_known_classifiers_with_boolean_values(self):
        classes = {"permissionDenied": True, "nixHttp403Reported": False, "hashMismatch": 1,
                   "fallback": "yes", "nixHttp500Reported": True, SECRET: True}
        self.assertEqual(classification(classes=classes),
                         [{"fixedFailureClasses": {"permissionDenied": True, "nixHttp403Reported": False}}])
        rows = stage_rows(exit=1, nonsecretFailureClassification={"classes": {SECRET: True}})
        self.assertEqual(rows, [{"exit": 1}], "no known class, no class field")

    def test_observation_counts_are_integers_from_0_to_1000000(self):
        counts = {"jsonRecords": 0, "malformedRecords": 1000000, "errorMessages": 3,
                  "errorsWithPosition": 2, "errorsWithTrace": 1}
        self.assertEqual(classification(nixStructuredObservation=counts),
                         [{"nixStructuredObservation": counts}])
        out_of_range = {"jsonRecords": -1, "malformedRecords": 1000001, "errorMessages": True,
                        "errorsWithPosition": "2", "errorsWithTrace": 1.0, "unknownCount": 4}
        self.assertEqual(classification(nixStructuredObservation=out_of_range),
                         [{"nixStructuredObservation": {}}],
                         "an observation with nothing allow-listed still shows it was made")

    def test_observation_names_are_known_sorted_and_unique(self):
        observation = {"activitiesObserved": ACTIVITIES[::-1] + ["build", SECRET, "buildLogLine", 7],
                       "resultsObserved": RESULTS[::-1] + ["setPhase", "copyPath", "nixHttp404Reported"]}
        self.assertEqual(classification(nixStructuredObservation=observation),
                         [{"nixStructuredObservation": {"activitiesObserved": sorted(ACTIVITIES),
                                                        "resultsObserved": sorted(RESULTS)}}])

    def test_missing_commands_are_known_commands_sorted_and_unique(self):
        self.assertEqual(classification(knownMissingCommands=COMMANDS[::-1] + ["nix", "nimble", SECRET]),
                         [{"knownMissingCommands": sorted(COMMANDS)}])
        rows = stage_rows(exit=1, nonsecretFailureClassification={"knownMissingCommands": ["nimble", SECRET]})
        self.assertEqual(rows, [{"exit": 1}])

    def test_stages_that_carry_nothing_allow_listed_are_left_out(self):
        summary = REPORT.summarize({"stages": [{"name": SECRET}, "text", 3, {"exitCode": 1}]}, "r")
        self.assertEqual(summary["stages"], [{"exitCode": 1}])
        for stages in ({"name": STAGE}, None):
            self.assertEqual(REPORT.summarize({"stages": stages}, "r")["stages"], [])

    def test_every_key_the_producers_write_is_filtered(self):
        """A receipt with every key ci/prepare-entry-runtime.py and
        ci/prepare-cross-reader-runtime.py write, the allow-listed ones with
        allowed values and every other string leaf set to the secret."""
        nested = {"pid": SECRET, "sid": SECRET, "alive": [SECRET], "unknown": [SECRET]}
        receipt = {
            "finished": True, "success": False, "finalGuards": False, "failureType": "RuntimeError",
            "failure": REFUSAL, "scope": SECRET, "schema": SECRET, "guardErrorType": SECRET,
            "publicationErrorType": SECRET, "peerRevision": SECRET,
            **{key: {"path": SECRET, "sha256": SECRET} for key in (
                "selectedNimbleSource", "selectedRoleConstructors", "selectedRuntimeRegisteredClosure",
                "activatedSelectedImages", "actualMetadataRuntimeRegisteredClosure",
                "actualNimbleMetadataConstructor", "authorityGuards", "declaredHookInstallation",
                "declaredReaderConstructor", "expectedSeedInstalledPackages", "expectedSelectedImages",
                "generatedInputBefore", "generatedOutputAfter", "initialHookAuthorityVerified",
                "loadedRcDirectory", "mandatoryNimbleMetadataSlots", "nativeHookConstructor",
                "ordinarySourceNamespace", "prospectiveGeneratedRoots", "selectedDirenvImage",
                "selectedNixDirenvModuleImage")},
            "stages": [
                {"name": STAGE, "argv": [SECRET], "cwd": SECRET, "leader": nested, "drain": nested,
                 "exit": 1, "stdoutBytes": 5, "stderrBytes": 6, "stderrSha256": DIGEST, "terminal": True,
                 "narHash": SECRET, "narSize": 9, "references": [SECRET]},
                {"role": STAGE, "pid": 4, "birth": 5, "sid": 6, "exitCode": 1, "remaining": [nested],
                 "unknown": [nested], "stdoutBytes": 1, "stderrBytes": 2, "stderrSha256": DIGEST,
                 "nonsecretFailureClassification": {
                     "sourceRefusalPrefixes": [{"source": SECRET, "literalRefusalPrefix": SECRET}],
                     "knownMissingCommands": ["git"], "classes": {"fallback": True, SECRET: True},
                     "scope": SECRET,
                     "nixStructuredObservation": {"jsonRecords": 1, "activitiesObserved": ["build", SECRET]}}},
            ],
        }
        summary = REPORT.summarize(receipt, "r")
        self.assertNotIn("S3cr3t", json.dumps(summary))
        self.assertEqual(set(summary), TOP_KEYS)
        self.assertEqual(set().union(*summary["stages"]), STAGE_KEYS)
        self.assertEqual(summary["stages"][1]["nixStructuredObservation"],
                         {"jsonRecords": 1, "activitiesObserved": ["build"]})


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

    def test_each_available_receipt_is_reported_in_order_with_sorted_keys(self):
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
