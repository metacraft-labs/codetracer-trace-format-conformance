"""The runtime constructor's failure diagnostics: what they name, what they hide.

When a stage of ci/prepare-cross-reader-runtime.py fails, it appends the
cause to the file named by ENTRY_RUNTIME_NIX_DIAGNOSTICS, which
ci/acquire-entry-runtime.sh prints into the public CI log: a Nix
constructor's numbered error messages and the last (at most 40) build log
lines of the derivations they name, or else the last (at most 40) lines of
the stage's stderr, without ANSI escapes. A message keeps its first 8000
characters and a stderr tail its last 8000. A final cut keeps the file's
size within 65536 (bytes, from the file's position; the cut itself counts
characters, so the tests here, which check it, write ASCII only). Before
anything is written, credentials are masked: the values (eight characters or
more) of variables whose names say they carry one, in the process
environment and in the stage's own; each stripped line of eight characters or
more of such a value; the unpadded base64 forms of the value and of
`x-access-token:<value>`; GitHub token shapes, URL userinfo, the credential
of an Authorization header and an access-tokens setting. Cuts are made after
masking, so none leaves part of a credential.

The fixed classifiers record only booleans and counts: `nix_failure_classes`
matches thirteen Nix error formats in the text it is given, and
`nix_structured_observation` counts and names the `@nix` JSON records. The
nine non-HTTP formats are checked here in the coloured form Nix writes into
its `--log-format internal-json` records; the four HTTP formats only in plain
text.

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
from types import MappingProxyType

SCRIPT = Path(__file__).resolve().parent.parent / "ci" / "prepare-cross-reader-runtime.py"
FUNCTIONS = {"_secret_forms", "secret_values", "nix_failure_classes", "nix_structured_observation",
             "redact", "publish_failure_diagnostics"}
TABLES = {"NIX_DIAGNOSTICS", "SECRET_VALUES", "ACTIVITIES", "RESULTS", "SECRET_PATTERNS", "ANSI"}
DRV = "/nix/store/" + "0123456789abcdfghijklmnpqrsvwxyz" + "-peer-runtime.drv"
OTHER_DRV = "/nix/store/" + "zyxwvsrqpnmlkjihgfdcba9876543210" + "-unrelated.drv"
# How Nix colours a message and the values quoted in it.
ERROR, MAGENTA, RESET = "\x1b[31;1merror:\x1b[0m ", "\x1b[35;1m", "\x1b[0m"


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
        missing = sorted((FUNCTIONS | TABLES) - names)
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


def quoted(value):
    return "'" + MAGENTA + value + RESET + "'"


class SecretCollection(unittest.TestCase):
    def setUp(self):
        self.secret_values = load()["secret_values"]

    def test_variables_named_as_credentials_are_secret(self):
        named = {"GITHUB_TOKEN": "token-value-1", "db_password": "password-value-2",
                 "DB_PASSWD": "passwd-value-3", "DEPLOY_KEY": "deploy-key-value-4",
                 "KEYRING_PATH": "keyring-value-5", "GIT_CONFIG_VALUE_0": "header-value-6",
                 "NPM_AUTH": "auth-value-7", "CLIENT_SECRET": "secret-value-8",
                 "SSH_PRIVATE": "private-value-9", "GIT_CREDENTIAL": "credential-value-10"}
        plain = {"HOME": "/home/conformance", "MONKEY_ID": "not-a-key-value", "EDITOR": "editor-value",
                 "GIT_CONFIG_KEY_0": "http.extraheader"}
        secrets = self.secret_values({**named, **plain})
        for name, value in named.items():
            self.assertIn(value, secrets, name)
        for name, value in plain.items():
            self.assertNotIn(value, secrets, name)

    def test_values_shorter_than_eight_characters_are_not_masked(self):
        self.assertEqual(self.secret_values({"API_TOKEN": "1234567"}), set())
        self.assertIn("12345678", self.secret_values({"API_TOKEN": "12345678"}))

    def test_each_line_of_a_multiline_secret_is_masked_on_its_own(self):
        value = "-----BEGIN PRIVATE KEY-----\n    MIIEowIBAAKCAQEAx9\n12345678\nab\n 1234567 \n"
        secrets = self.secret_values({"SIGNING_KEY": value})
        self.assertIn("MIIEowIBAAKCAQEAx9", secrets, "a line is masked without its indentation")
        self.assertIn("12345678", secrets, "an eight-character line is masked")
        for short in ("ab", "1234567", " 1234567 "):
            self.assertNotIn(short, secrets, "a line under eight characters is not masked on its own")

    def test_the_value_and_its_x_access_token_form_are_masked_in_unpadded_base64(self):
        value = "a-token-of-length-20"
        secrets = self.secret_values({"GH_TOKEN": value})
        self.assertEqual(secrets, {value, b64(value), b64("x-access-token:" + value)})
        self.assertNotIn("=", b64(value) + b64("x-access-token:" + value))


class Redaction(unittest.TestCase):
    def test_process_and_stage_credentials_are_both_masked(self):
        redact = load({"GITHUB_TOKEN": "process-credential"})["redact"]
        text = redact("clone with process-credential, activate with stage-credential, again process-credential",
                      {"PEER_TOKEN": "stage-credential"})
        self.assertEqual(text, "clone with ***, activate with ***, again ***")

    def test_a_secret_is_never_left_half_masked_by_one_it_contains(self):
        # Four chains of secrets, each holding the one before it, inside
        # (not only at the start of) the next.
        env, text = {}, []
        for chain in "abcd":
            value = chain * 8
            for depth in range(5):
                if depth:
                    value = f"<{depth}{value}{depth}>"
                env[f"T{chain}{depth}_TOKEN"] = value
            text.append(value)
        redact = load(env)["redact"]
        self.assertEqual(redact(" | ".join(text)), "*** | *** | *** | ***")

    def test_a_credential_holding_a_token_shape_is_masked_whole(self):
        value = "prefix-ghs_" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
        redact = load({"DEPLOY_TOKEN": value})["redact"]
        self.assertEqual(redact("using " + value + " now"), "using *** now")

    def test_the_base64_forms_are_masked_without_a_header(self):
        for value in ("a-token-of-length-20", "token>>>???-value"):
            redact = load({"GH_TOKEN": value})["redact"]
            for form in (b64(value), b64("x-access-token:" + value)):
                self.assertEqual(redact("trace: sending " + form + "== to the remote"),
                                 "trace: sending ***== to the remote", form)
        self.assertRegex(b64("token>>>???-value"), r"[+/]")

    def test_token_shapes_are_masked_without_a_variable(self):
        redact = load()["redact"]
        body = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
        for prefix in ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"):
            self.assertEqual(redact(f"token {prefix}{body} expired"), "token *** expired", prefix)
        self.assertEqual(redact("token github_pat_" + "Ab1_" * 10 + " expired"), "token *** expired")
        self.assertEqual(redact(f"two tokens ghs_{body} and ghs_{body[::-1]}"), "two tokens *** and ***")

    def test_url_userinfo_is_masked_in_any_scheme_case(self):
        redact = load()["redact"]
        cases = {
            "fetching https://user:pass@example.invalid/repo.git": "fetching https://***@example.invalid/repo.git",
            "fetching https://bare-token@example.invalid/repo.git": "fetching https://***@example.invalid/repo.git",
            "fetching HTTPS://user:pass@example.invalid/repo.git": "fetching HTTPS://***@example.invalid/repo.git",
            "fetching git+ssh://git@example.invalid/repo.git": "fetching git+ssh://***@example.invalid/repo.git",
        }
        for text, expected in cases.items():
            self.assertEqual(redact(text), expected, text)

    def test_the_credential_of_an_authorization_header_is_masked(self):
        redact = load()["redact"]
        cases = {
            "Authorization: Basic dXNlcjpwYXNzd29yZA==": "Authorization: Basic ***",
            "Authorization: Bearer abc.def": "Authorization: Bearer ***",
            "authorization: token abc123": "authorization: token ***",
            "AUTHORIZATION: raw-value trailing": "AUTHORIZATION: *** trailing",
            "access-tokens = github.com=abc example.invalid=def": "access-tokens = ***",
        }
        for text, expected in cases.items():
            self.assertEqual(redact(text), expected, text)


class FailureClasses(unittest.TestCase):
    # One message per non-HTTP format, coloured as Nix colours it.
    COLOURED = MappingProxyType({
        "nixFileOpenReported": "opening file " + quoted("/source/flake.nix") + ": No such file or directory",
        "nixShowUnsupportedInputReported": "cannot show unsupported input " + quoted("tarball+https://x"),
        "nixPathStatusReported": "getting status of " + quoted("/nix/store/x-source") + ": Permission denied",
        "nixUnsupportedInputReported": "cannot fetch unsupported input " + quoted("tarball+https://x"),
        "nixIfdDisabledReported": "cannot build " + quoted(DRV + "^out")
        + " during evaluation because the option 'allow-import-from-derivation' is disabled",
        "nixSubstitutionDisabledReported": "dependency " + quoted("/nix/store/a") + " of "
        + quoted("/nix/store/b") + " does not exist, and substitution is disabled",
        "nixStoreWriteDeniedReported": "cannot substitute path " + quoted("/nix/store/a")
        + " - no write access to the Nix store",
        "nixMissingDerivationReported": "cannot build missing derivation " + quoted(DRV),
        "nixInvalidStorePathReported": "path " + quoted("/nix/store/a") + " is not valid",
    })

    def setUp(self):
        self.classes = load()["nix_failure_classes"]

    def seen(self, text):
        return {name for name, seen in self.classes(text).items() if seen}

    def test_each_class_is_a_boolean_observation(self):
        classes = self.classes("")
        self.assertEqual(len(classes), 13)
        self.assertEqual(set(classes.values()), {False})

    def test_each_coloured_nix_message_sets_its_own_class(self):
        for name, message in self.COLOURED.items():
            with self.subTest(name):
                # The decoded message of a record, and the record's raw stderr line.
                self.assertEqual(self.seen(ERROR + message), {name})
                self.assertEqual(self.seen("warning: earlier\n" + nix(action="msg", level=0, msg=ERROR + message)),
                                 {name})

    def test_each_plain_http_status_sets_its_own_class(self):
        for status in (401, 403, 404, 429):
            text = f"warning: earlier\nerror: unable to download 'https://example.invalid/x': HTTP error {status}"
            self.assertEqual(self.seen(text + "\n"), {f"nixHttp{status}Reported"})
            self.assertEqual(self.seen(text + " (curl error: none)"), {f"nixHttp{status}Reported"})
            self.assertEqual(self.seen(text + "0\n"), set(), "a longer status is not that status")


class StructuredObservation(unittest.TestCase):
    def setUp(self):
        scope = load()
        self.observe = scope["nix_structured_observation"]
        self.activities, self.results = scope["ACTIVITIES"], scope["RESULTS"]

    def test_only_text_is_observed(self):
        for value in ([], None, b"@nix {}"):
            with self.assertRaises(TypeError):
                self.observe(value)

    def test_records_are_counted_and_named(self):
        lines = ["plain stderr", "warning: @nix {\"action\": \"msg\"}",
                 "@nix [1, 2]", "@nix {not json", "@nix \"text\"",
                 nix(action="msg", level=0, msg="e1", line=3, column=5, trace=["frame"]),
                 nix(action="msg", level=0, msg="e2", line=0, column=1, trace=[]),
                 nix(action="msg", level=0, msg="e3", line=1, column=0),
                 nix(action="msg", level=0, msg="e4", line=None, column=None),
                 nix(action="msg", level=0, msg="e5", line=None, column=5),
                 nix(action="msg", level=0, msg="e6", line=-1, column=5),
                 nix(action="msg", level=1, msg="w", line=3, column=5, trace=["frame"]),
                 nix(action="msg", level=False, msg="f", line=3, column=5, trace=["frame"]),
                 nix(action="msg", level=0.0, msg="g", line=3, column=5, trace=["frame"]),
                 nix(action="start", type=999), nix(action="start", type=105.0),
                 nix(action="result", type=101.0), nix(action="result", type=True)]
        lines += [nix(action="start", id=code, type=code) for code in sorted(self.activities, reverse=True)]
        lines += [nix(action="result", id=1, type=code) for code in sorted(self.results, reverse=True)]
        observed = self.observe("\n".join(lines))
        records = 13 + len(self.activities) + len(self.results)
        self.assertEqual(observed, {
            "jsonRecords": records, "malformedRecords": 3, "errorMessages": 6,
            "errorsWithPosition": 1, "errorsWithTrace": 1,
            "activitiesObserved": sorted(self.activities.values()),
            "resultsObserved": sorted(self.results.values()),
        })

    def test_only_integer_codes_name_an_activity_or_a_result(self):
        lines = [nix(action="start", type=105.0), nix(action="start", type=True),
                 nix(action="result", type=101.0), nix(action="result", type=True),
                 nix(action="start", type="105"), nix(action="result", type=[101])]
        observed = self.observe("\n".join(lines))
        self.assertEqual((observed["jsonRecords"], observed["activitiesObserved"], observed["resultsObserved"]),
                         (6, [], []))


class PublishedDiagnostics(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.path = self.scratch / "nix-diagnostics.txt"
        self.scope = load({"ENTRY_RUNTIME_NIX_DIAGNOSTICS": str(self.path),
                           "GITHUB_TOKEN": "process-credential"})
        self.publish = self.scope["publish_failure_diagnostics"]

    def test_the_destination_is_taken_out_of_the_environment(self):
        self.assertEqual(self.scope["NIX_DIAGNOSTICS"], str(self.path))
        self.assertNotIn("ENTRY_RUNTIME_NIX_DIAGNOSTICS", self.scope["environment after load"])

    def test_without_a_destination_nothing_is_published(self):
        publish = load()["publish_failure_diagnostics"]
        empty = self.scratch / "working-directory"
        empty.mkdir()
        saved = os.getcwd()
        os.chdir(empty)
        try:
            self.assertIsNone(publish("stage", 1, nix(action="msg", level=0, msg="failed") + "\nerror: failed\n"))
        finally:
            os.chdir(saved)
        self.assertEqual(sorted(os.listdir(self.scratch)), ["working-directory"])
        self.assertEqual(os.listdir(empty), [])

    def test_nix_error_messages_are_numbered_and_plain(self):
        text = "\n".join([nix(action="msg", level=0, msg=ERROR + "first " + quoted("value") + "\x1b[K"),
                          nix(action="msg", level=1, msg="a warning"),
                          "plain stderr line",
                          nix(action="msg", level=0, msg="second\n")])
        self.publish("constructor", 1, text)
        self.assertEqual(self.path.read_text(),
                         "--- constructor error 1 of 2\nerror: first 'value'\n--- constructor error 2 of 2\nsecond\n")

    def build_log(self, activity, drv, lines):
        return ([nix(action="start", id=activity, type=105, fields=[drv])]
                + [nix(action="result", id=activity, type=101, fields=[line]) for line in lines])

    def test_the_last_40_build_log_lines_of_each_named_derivation_follow(self):
        lines = self.build_log(1, DRV, [f"\x1b[1mbuild line {n}\x1b[0m\x1b[K" for n in range(45)])
        lines += self.build_log(2, OTHER_DRV, ["unrelated line"])
        lines += [nix(action="result", id=1, type=104, fields=["a phase"]),
                  nix(action="msg", level=0, msg="builder for '" + DRV + "' failed with exit code 1")]
        self.publish("constructor", 1, "\n".join(lines))
        self.assertEqual(self.path.read_text(),
                         "--- constructor error 1 of 1\nbuilder for '" + DRV + "' failed with exit code 1\n"
                         "--- constructor: last 40 build log lines of " + DRV + "\n"
                         + "".join(f"build line {n}\n" for n in range(5, 45)))

    def test_a_short_build_log_is_published_whole(self):
        lines = self.build_log(3, DRV, ["one", "two", "three"])
        lines.append(nix(action="msg", level=0, msg="build of " + DRV + " failed"))
        self.publish("constructor", 1, "\n".join(lines))
        self.assertEqual(self.path.read_text(), "--- constructor error 1 of 1\nbuild of " + DRV + " failed\n"
                         "--- constructor: last 3 build log lines of " + DRV + "\none\ntwo\nthree\n")

    def test_without_a_nix_error_the_last_40_stderr_lines_are_published(self):
        lines = [f"\x1b[33mstderr line {n}\x1b[0m\x1b[K" for n in range(45)]
        lines.insert(10, nix(action="msg", level=1, msg="not an error"))
        self.publish("activation", 2, "\n".join(lines))
        self.assertEqual(self.path.read_text(),
                         "--- activation error 1 of 1 (exit 2; last 40 stderr lines)\n"
                         + "".join(f"stderr line {n}\n" for n in range(5, 45)))

    def test_a_short_stderr_is_published_whole(self):
        self.publish("activation", 127, "one\ntwo\nthree")
        self.assertEqual(self.path.read_text(),
                         "--- activation error 1 of 1 (exit 127; last 3 stderr lines)\none\ntwo\nthree\n")

    def test_a_message_keeps_its_first_8000_characters(self):
        self.publish("constructor", 1, nix(action="msg", level=0, msg="a" * 7999 + "bc"))
        self.assertEqual(self.path.read_text(), "--- constructor error 1 of 1\n" + "a" * 7999 + "b\n")

    def test_a_stderr_tail_keeps_its_last_8000_characters(self):
        self.publish("activation", 1, "b" * 1000 + "c" * 8000)
        self.assertEqual(self.path.read_text(),
                         "--- activation error 1 of 1 (exit 1; last 1 stderr lines)\n" + "c" * 8000 + "\n")

    def test_the_8000_character_cuts_never_leave_part_of_a_credential(self):
        self.publish("constructor", 1, nix(action="msg", level=0, msg="a" * 7995 + "process-credential"))
        self.assertEqual(self.path.read_text(), "--- constructor error 1 of 1\n" + "a" * 7995 + "***\n")
        self.path.unlink()
        self.publish("activation", 1, "process-credential" + "b" * 7990)
        self.assertEqual(self.path.read_text(),
                         "--- activation error 1 of 1 (exit 1; last 1 stderr lines)\n***" + "b" * 7990 + "\n")

    def test_the_file_stays_within_65536_bytes_across_stages(self):
        text = "\n".join(nix(action="msg", level=0, msg="m" * 8000) for _ in range(5))
        self.publish("first", 1, text)
        self.assertLess(self.path.stat().st_size, 65536)
        self.publish("second", 1, text)
        self.assertEqual(self.path.stat().st_size, 65536)
        self.publish("third", 1, text)
        self.assertEqual(self.path.stat().st_size, 65536)

    def test_the_final_cut_never_leaves_part_of_a_credential(self):
        # Earlier stages left room for the header, the message and the
        # build log line up to the first three characters of the credential.
        lines = self.build_log(4, DRV, ["using process-credential here"])
        lines.append(nix(action="msg", level=0, msg="build of " + DRV + " failed"))
        body_before_credential = ("--- constructor error 1 of 1\nbuild of " + DRV + " failed\n"
                                  "--- constructor: last 1 build log lines of " + DRV + "\nusing ")
        earlier = 65536 - len(body_before_credential) - 3
        self.path.write_text("e" * earlier)
        self.publish("constructor", 1, "\n".join(lines))
        published = self.path.read_text()
        self.assertEqual(published, "e" * earlier + body_before_credential + "***")
        self.assertNotIn("pro", published[earlier:])

    def test_credentials_never_reach_the_file(self):
        lines = self.build_log(7, DRV, ["using process-credential", "using stage-credential"])
        lines.append(nix(action="msg", level=0, msg="build of " + DRV + " failed: stage-credential"))
        self.publish("constructor", 1, "\n".join(lines), {"PEER_TOKEN": "stage-credential"})
        self.publish("activation", 1, "process-credential\nstage-credential",
                     {"PEER_TOKEN": "stage-credential"})
        published = self.path.read_text()
        self.assertNotIn("credential", published)
        self.assertEqual(published.count("***"), 5)

    def test_malformed_records_are_skipped(self):
        lines = ["@nix {not json", "@nix [1]", "@nix \"text\"",
                 nix(action="msg", level=0, msg=7), nix(action="msg", level="0", msg="no"),
                 nix(action="start", id=1, type=105, fields="not a list"),
                 nix(action="start", id=2, type=105, fields=[]),
                 nix(action="start", id=3, type=105, fields=[7]),
                 nix(action="start", id=4, type=105, fields={"0": DRV}),
                 nix(action="result", id=4, type=101, fields={"0": "line"}),
                 nix(action="result", id=1, type=101, fields="not a list"),
                 nix(action="result", id=2, type=101, fields=[]),
                 nix(action="result", id=3, type=101, fields=[None]),
                 "plain line"]
        self.publish("constructor", 1, "\n".join(lines))
        self.assertEqual(self.path.read_text(),
                         "--- constructor error 1 of 1 (exit 1; last 1 stderr lines)\nplain line\n")


if __name__ == "__main__":
    unittest.main()
