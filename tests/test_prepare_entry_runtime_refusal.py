"""Early runtime-constructor refusals must say why, and leftover receipts
must not be reported as this run's failure.

ci/prepare-entry-runtime.py writes its receipt only after it has created the
output folder. A check that refuses before that used to exit 1 with nothing
on stderr and nothing in a receipt. ci/acquire-entry-runtime.sh then ran
ci/report-runtime-constructor-failure.py, which summarised whatever receipts
already lay in the output folder. After one failed run left that folder
behind, every later run refused in the reuse check ("Existing runtime output
has no owned manifest") and printed the first run's report as if it were its
own failure.

No mocks: this runs the real constructor and the real failure reporter
against a temporary folder laid out like the checkout the constructor
admits.
"""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PREPARE = REPO / "ci" / "prepare-entry-runtime.py"
REPORT = REPO / "ci" / "report-runtime-constructor-failure.py"

OLD_FAILURE = "Nonunique locked runtime supplier"


def constructor_args(root, output=None):
    dummy = root / "unused-runtime-role"
    output = output if output is not None else root / ".repro" / "build" / "entry-runtime"
    return [
        sys.executable, "-B", str(PREPARE),
        "--root", str(root),
        "--output", str(output),
        "--python-profile", str(dummy),
        "--direnv-profile", str(dummy),
        "--just-profile", str(dummy),
        "--git", str(dummy),
        "--nix", str(dummy),
        "--nimble-source", str(dummy),
        "--nix-version", "0",
    ]


def run_prepare(root, output=None):
    return subprocess.run(
        constructor_args(root, output),
        capture_output=True, text=True, check=False,
    )


def receipt_digest(path):
    if path.is_symlink() or not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_reporter(output, prior_constructor="", prior_peer=""):
    argv = [sys.executable, "-B", str(REPORT), str(output)]
    if prior_constructor or prior_peer:
        argv.extend([
            "--prior-constructor-sha256", prior_constructor,
            "--prior-peer-proof-sha256", prior_peer,
        ])
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def refusal_line(stderr):
    lines = [line for line in stderr.splitlines() if line]
    return lines


class PrepareEntryRuntimeRefusal(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()

    def test_refusal_before_the_receipt_prints_its_reason(self):
        result = run_prepare(self.root, self.root / "undeclared-output")
        self.assertEqual(result.returncode, 1)
        lines = refusal_line(result.stderr)
        self.assertEqual(
            lines,
            ["prepare-entry-runtime: refused: Undeclared runtime output root"],
            "a refusal before the receipt must print its reason on stderr",
        )
        self.assertFalse(
            (self.root / ".repro" / "build" / "entry-runtime").exists(),
            "an early refusal must not create the runtime output",
        )

    def test_leftover_output_names_the_folder_and_does_not_reuse_the_old_receipt(self):
        output = self.root / ".repro" / "build" / "entry-runtime"
        runtime = output / "runtime"
        runtime.mkdir(parents=True)
        old_receipt = {
            "finished": True,
            "success": False,
            "finalGuards": True,
            "failureType": "RuntimeError",
            "failure": OLD_FAILURE,
            "stages": [],
        }
        receipt_path = runtime / "constructor.json"
        receipt_path.write_text(json.dumps(old_receipt, indent=2) + "\n")
        prior_constructor = receipt_digest(receipt_path)
        prior_peer = receipt_digest(runtime / "peer-runtime-proof.json")

        result = run_prepare(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(output.is_dir(), "the leftover folder must be left in place")
        self.assertFalse(
            (output / "runtime-owner.json").exists(),
            "the constructor must not write an owner record onto a leftover folder",
        )
        self.assertEqual(
            receipt_path.read_text(),
            json.dumps(old_receipt, indent=2) + "\n",
            "the leftover receipt must be left unchanged",
        )
        lines = refusal_line(result.stderr)
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertTrue(
            lines[0].startswith("prepare-entry-runtime: refused: "),
            lines[0],
        )
        self.assertIn("Existing runtime output has no owned manifest", lines[0])
        self.assertIn(
            str(output), lines[0],
            "the leftover-output refusal must name the folder to delete",
        )

        report = run_reporter(output, prior_constructor, prior_peer)
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertNotIn(
            OLD_FAILURE, report.stdout,
            "the old receipt must not be reported as this run's failure",
        )
        reported = [json.loads(line) for line in report.stdout.splitlines() if line]
        constructor_rows = [row for row in reported if row.get("receipt") == "runtime/constructor.json"]
        self.assertEqual(len(constructor_rows), 1, report.stdout)
        row = constructor_rows[0]
        leftover = row.get("leftoverFromEarlierRun") is True
        omitted = row.get("available") is False
        self.assertTrue(
            leftover or omitted,
            "a receipt this run did not write must be reported as leftover or not at all: "
            + report.stdout,
        )
        self.assertNotEqual(row.get("failureMessage"), OLD_FAILURE)

    def test_refusal_after_the_receipt_is_opened_still_reports_as_today(self):
        output = self.root / ".repro" / "build" / "entry-runtime"
        prior_constructor = receipt_digest(output / "runtime" / "constructor.json")
        prior_peer = receipt_digest(output / "runtime" / "peer-runtime-proof.json")

        result = run_prepare(self.root)
        self.assertEqual(result.returncode, 1)
        receipt_path = output / "runtime" / "constructor.json"
        self.assertTrue(receipt_path.is_file(), "a refusal after open must leave this run's receipt")
        receipt = json.loads(receipt_path.read_text())
        self.assertIs(receipt.get("finished"), True)
        self.assertIs(receipt.get("success"), False)
        self.assertEqual(receipt.get("failureType"), "FileNotFoundError")
        self.assertEqual(receipt.get("failure"), "Nonconstant details suppressed")
        self.assertFalse(
            any(line.startswith("prepare-entry-runtime: refused: ")
                for line in result.stderr.splitlines()),
            "a refusal after the receipt is opened is reported from the receipt, as today",
        )

        report = run_reporter(output, prior_constructor, prior_peer)
        self.assertEqual(report.returncode, 0, report.stderr)
        reported = [json.loads(line) for line in report.stdout.splitlines() if line]
        constructor_rows = [row for row in reported if row.get("receipt") == "runtime/constructor.json"]
        self.assertEqual(len(constructor_rows), 1, report.stdout)
        row = constructor_rows[0]
        self.assertIs(row.get("available"), True)
        self.assertIs(row.get("finished"), True)
        self.assertIs(row.get("success"), False)
        self.assertEqual(row.get("failureType"), "FileNotFoundError")
        self.assertNotEqual(row.get("leftoverFromEarlierRun"), True)


if __name__ == "__main__":
    unittest.main()
