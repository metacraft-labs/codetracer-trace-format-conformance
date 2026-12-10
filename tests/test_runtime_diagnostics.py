"""The runtime constructor's failure diagnostics: what they name, what they hide.

When a stage of ci/prepare-cross-reader-runtime.py fails, it appends the
cause to the file named by ENTRY_RUNTIME_NIX_DIAGNOSTICS, which
ci/acquire-entry-runtime.sh prints into the public CI log: a Nix
constructor's error messages and the last build log lines of the derivations
they name, or else the last lines of the stage's stderr, each cut to a bound,
the whole file to 64 KiB. Every credential is masked first: the values of
variables whose names say they carry one (in the process environment and in
the stage's own), each line of a multi-line one, the base64 forms Git sends
them in, and credential shapes that no variable names. The fixed classifiers
(`nix_failure_classes`, `nix_structured_observation`) record only booleans,
counts and names from fixed tables.

No mocks: this runs the script's own definitions of those functions and
tables (its imports, and the named top-level statements, with the script's
own environment handling), not a copy of them. The rest of the script, which
prepares the real runtime, is not run.
"""
import ast
import base64
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "ci" / "prepare-cross-reader-runtime.py"
FUNCTIONS = {"_secret_forms", "secret_values", "nix_failure_classes", "nix_structured_observation",
             "redact", "publish_failure_diagnostics"}
TABLES = {"NIX_DIAGNOSTICS", "SECRET_VALUES", "ACTIVITIES", "RESULTS", "SECRET_PATTERNS", "ANSI"}
DRV = "/nix/store/" + "0123456789abcdfghijklmnpqrsvwxyz" + "-peer-runtime.drv"
OTHER_DRV = "/nix/store/" + "zyxwvsrqpnmlkjihgfdcba9876543210" + "-unrelated.drv"


def diagnostics_code():
    tree = ast.parse(SCRIPT.read_text(), str(SCRIPT))
    body = []
    for node in tree.body:
        wanted = (isinstance(node, (ast.Import, ast.ImportFrom))
                  or (isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS)
                  or (isinstance(node, ast.Assign) and len(node.targets) == 1
                      and isinstance(node.targets[0], ast.Name) and node.targets[0].id in TABLES))
        if wanted:
            body.append(node)
    names = {n.name for n in body if isinstance(n, ast.FunctionDef)}
    names |= {n.targets[0].id for n in body if isinstance(n, ast.Assign)}
    if names != FUNCTIONS | TABLES:
        missing = sorted(FUNCTIONS | TABLES - names)
        raise AssertionError(f"prepare-cross-reader-runtime.py no longer defines {missing} at top level")
    return compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(SCRIPT), "exec")


CODE = diagnostics_code()


@contextmanager
def environment(values):
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(values)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def load(env=None):
    """The script's diagnostics, evaluated in a process environment of `env` alone."""
    scope = {"__name__": "prepare_cross_reader_runtime_diagnostics"}
    with environment(env or {}):
        exec(CODE, scope)
        scope["environment after load"] = dict(os.environ)
    return scope


def b64(text):
    return base64.b64encode(text.encode()).decode().rstrip("=")


def nix(**record):
    return "@nix " + json.dumps(record)


class SecretCollection(unittest.TestCase):
    def setUp(self):
        self.secret_values = load()["secret_values"]

    def test_variables_named_as_credentials_are_secret(self):
        named = {"GITHUB_TOKEN": "token-value-1", "db_password": "password-value-2",
                 "DEPLOY_KEY": "deploy-key-value-3", "KEYRING_PATH": "keyring-value-4",
                 "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic value-5", "NPM_AUTH": "auth-value-6",
                 "CLIENT_SECRET": "secret-value-7", "SSH_PRIVATE": "private-value-8",
                 "CREDENTIALS_JSON": "credential-value-9"}
        plain = {"HOME": "/home/conformance", "MONKEY_ID": "not-a-key-value", "EDITOR": "editor-value"}
        secrets = self.secret_values({**named, **plain})
        for name, value in named.items():
            self.assertIn(value, secrets, name)
        for name, value in plain.items():
            self.assertNotIn(value, secrets, name)

    def test_values_shorter_than_eight_characters_are_not_masked(self):
        self.assertNotIn("1234567", self.secret_values({"API_TOKEN": "1234567"}))
        self.assertIn("12345678", self.secret_values({"API_TOKEN": "12345678"}))

    def test_each_line_of_a_multiline_secret_is_masked_on_its_own(self):
        value = "-----BEGIN PRIVATE KEY-----\n    MIIEowIBAAKCAQEAx9\n12345678\nshort\n"
        secrets = self.secret_values({"SIGNING_KEY": value})
        self.assertIn("MIIEowIBAAKCAQEAx9", secrets, "a line is masked without its indentation")
        self.assertIn("12345678", secrets, "an eight-character line is masked")
        self.assertNotIn("short", secrets)

    def test_the_base64_forms_git_sends_are_masked(self):
        value = "a-token-of-length-20"
        secrets = self.secret_values({"GH_TOKEN": value})
        self.assertIn(b64(value), secrets)
        self.assertIn(b64("x-access-token:" + value), secrets)
        self.assertNotIn("=", "".join(s for s in secrets if s != value),
                         "base64 forms are masked without their padding")


class Redaction(unittest.TestCase):
    def test_process_and_stage_credentials_are_both_masked(self):
        redact = load({"GITHUB_TOKEN": "process-credential"})["redact"]
        text = redact("clone with process-credential, activate with stage-credential",
                      {"PEER_TOKEN": "stage-credential"})
        self.assertEqual(text, "clone with ***, activate with ***")

    def test_a_secret_is_never_left_half_masked_by_one_it_contains(self):
        redact = load({"SHORT_TOKEN": "abcdefgh", "LONG_TOKEN": "abcdefgh-ijklmnop"})["redact"]
        self.assertEqual(redact("value abcdefgh-ijklmnop end"), "value *** end")

    def test_a_base64_authorization_value_is_masked_without_its_header(self):
        value = "a-token-of-length-20"
        redact = load({"GH_TOKEN": value})["redact"]
        for form in (b64(value), b64("x-access-token:" + value)):
            self.assertEqual(redact("trace: sending " + form + " to the remote"),
                             "trace: sending *** to the remote")

    def test_credential_shapes_are_masked_without_a_variable(self):
        redact = load()["redact"]
        cases = {
            "token ghs_" + "A" * 36 + " expired": "token *** expired",
            "token github_pat_" + "B1_" * 10 + " expired": "token *** expired",
            "fetching https://user:pass@example.invalid/repo.git": "fetching https://***@example.invalid/repo.git",
            "fetching https://bare-token@example.invalid/repo.git": "fetching https://***@example.invalid/repo.git",
            "Authorization: Bearer abc.def": "Authorization: Bearer ***",
            "authorization: raw-value": "authorization: ***",
            "access-tokens = github.com=abc example.invalid=def": "access-tokens = ***",
        }
        for text, expected in cases.items():
            self.assertEqual(redact(text), expected, text)


class FailureClasses(unittest.TestCase):
    def setUp(self):
        self.classes = load()["nix_failure_classes"]

    def test_each_class_is_a_boolean_observation(self):
        classes = self.classes("")
        self.assertEqual(len(classes), 13)
        self.assertEqual(set(classes.values()), {False})

    def test_a_message_is_found_anywhere_in_the_stderr(self):
        text = ("warning: something else\n"
                "error: unable to download 'https://example.invalid/x': HTTP error 404 (curl error: none)\n")
        classes = self.classes(text)
        self.assertEqual({name for name, seen in classes.items() if seen}, {"nixHttp404Reported"})

    def test_each_http_status_has_its_own_class(self):
        for status in (401, 403, 404, 429):
            classes = self.classes(f"error: unable to download 'u': HTTP error {status}\n")
            self.assertEqual({name for name, seen in classes.items() if seen}, {f"nixHttp{status}Reported"})


class StructuredObservation(unittest.TestCase):
    def setUp(self):
        scope = load()
        self.observe = scope["nix_structured_observation"]
        self.activities, self.results = scope["ACTIVITIES"], scope["RESULTS"]

    def test_only_text_is_observed(self):
        with self.assertRaises(TypeError):
            self.observe(b"@nix {}")

    def test_records_are_counted_and_named(self):
        lines = ["plain stderr", "warning: @nix {\"action\": \"msg\"}",
                 "@nix [1, 2]", "@nix {not json",
                 nix(action="msg", level=0, msg="e1", line=3, column=5, trace=["frame"]),
                 nix(action="msg", level=0, msg="e2", line=0, column=1, trace=[]),
                 nix(action="msg", level=1, msg="w", line=3, column=5, trace=["frame"]),
                 nix(action="start", type=999), nix(action="result", type=True)]
        lines += [nix(action="start", id=code, type=code) for code in sorted(self.activities, reverse=True)]
        lines += [nix(action="result", id=1, type=code) for code in sorted(self.results, reverse=True)]
        observed = self.observe("\n".join(lines))
        records = 5 + len(self.activities) + len(self.results)
        self.assertEqual(observed, {
            "jsonRecords": records, "malformedRecords": 2, "errorMessages": 2,
            "errorsWithPosition": 1, "errorsWithTrace": 1,
            "activitiesObserved": sorted(self.activities.values()),
            "resultsObserved": sorted(self.results.values()),
        })


class PublishedDiagnostics(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "nix-diagnostics.txt"
        self.scope = load({"ENTRY_RUNTIME_NIX_DIAGNOSTICS": str(self.path),
                           "GITHUB_TOKEN": "process-credential"})
        self.publish = self.scope["publish_failure_diagnostics"]

    def test_the_destination_is_taken_out_of_the_environment(self):
        self.assertEqual(self.scope["NIX_DIAGNOSTICS"], str(self.path))
        self.assertNotIn("ENTRY_RUNTIME_NIX_DIAGNOSTICS", self.scope["environment after load"])

    def test_without_a_destination_nothing_is_published(self):
        publish = load()["publish_failure_diagnostics"]
        self.assertIsNone(publish("stage", 1, "error: failed\n"))

    def test_nix_error_messages_are_numbered_and_plain(self):
        text = "\n".join([nix(action="msg", level=0, msg="\x1b[31;1merror:\x1b[0m first"),
                          nix(action="msg", level=1, msg="a warning"),
                          "plain stderr line",
                          nix(action="msg", level=0, msg="second\n")])
        self.publish("constructor", 1, text)
        self.assertEqual(self.path.read_text(),
                         "--- constructor error 1 of 2\nerror: first\n--- constructor error 2 of 2\nsecond\n")

    def test_the_last_build_log_lines_of_each_named_derivation_follow(self):
        lines = [nix(action="start", id=1, type=105, fields=[DRV]),
                 nix(action="start", id=2, type=105, fields=[OTHER_DRV])]
        lines += [nix(action="result", id=1, type=101, fields=[f"build line {n}"]) for n in range(45)]
        lines += [nix(action="result", id=1, type=104, fields=["a phase"]),
                  nix(action="result", id=2, type=101, fields=["unrelated line"]),
                  nix(action="msg", level=0, msg="builder for '" + DRV + "' failed with exit code 1")]
        self.publish("constructor", 1, "\n".join(lines))
        self.assertEqual(self.path.read_text(),
                         "--- constructor error 1 of 1\nbuilder for '" + DRV + "' failed with exit code 1\n"
                         "--- constructor: last 40 build log lines of " + DRV + "\n"
                         + "".join(f"build line {n}\n" for n in range(5, 45)))

    def test_without_a_nix_error_the_stderr_tail_is_published(self):
        lines = [f"stderr line {n}" for n in range(45)]
        lines.insert(10, nix(action="msg", level=1, msg="not an error"))
        self.publish("activation", 2, "\n".join(lines))
        self.assertEqual(self.path.read_text(),
                         "--- activation error 1 of 1 (exit 2; last 40 stderr lines)\n"
                         + "".join(f"stderr line {n}\n" for n in range(5, 45)))

    def test_a_message_keeps_its_first_8000_characters(self):
        self.publish("constructor", 1, nix(action="msg", level=0, msg="a" * 7999 + "bc"))
        self.assertEqual(self.path.read_text(), "--- constructor error 1 of 1\n" + "a" * 7999 + "b\n")

    def test_a_stderr_tail_keeps_its_last_8000_characters(self):
        self.publish("activation", 1, "b" * 1000 + "c" * 8000)
        self.assertEqual(self.path.read_text(),
                         "--- activation error 1 of 1 (exit 1; last 1 stderr lines)\n" + "c" * 8000 + "\n")

    def test_the_whole_file_stays_within_64_kib_across_stages(self):
        text = "\n".join(nix(action="msg", level=0, msg="m" * 8000) for _ in range(5))
        self.publish("first", 1, text)
        self.assertLess(self.path.stat().st_size, 65536)
        self.publish("second", 1, text)
        self.assertEqual(self.path.stat().st_size, 65536)
        self.publish("third", 1, text)
        self.assertEqual(self.path.stat().st_size, 65536)

    def test_credentials_never_reach_the_file(self):
        lines = [nix(action="start", id=7, type=105, fields=[DRV]),
                 nix(action="result", id=7, type=101, fields=["using process-credential"]),
                 nix(action="result", id=7, type=101, fields=["using stage-credential"]),
                 nix(action="msg", level=0, msg="build of " + DRV + " failed: stage-credential")]
        self.publish("constructor", 1, "\n".join(lines), {"PEER_TOKEN": "stage-credential"})
        self.publish("activation", 1, "process-credential\nstage-credential",
                     {"PEER_TOKEN": "stage-credential"})
        published = self.path.read_text()
        self.assertNotIn("credential", published)
        self.assertEqual(published.count("***"), 5)


if __name__ == "__main__":
    unittest.main()
