"""CI pins repro.lock to the library commits it is testing.

ci/pin-libraries-under-test.py rewrites the revision and the integrity of the
one `coord_kind = "vcs"` entry of each library in repro.lock to the HEAD of
the sibling checkout. These tests check, byte for byte against the real
repro.lock, that nothing else changes: not the other library's entry, not
this repository's own entry, not an entry whose name merely contains a
library's name, not a non-vcs entry of the same name. They also check that
the script prints each entry whose revision it changed, exits 0 whether or not
anything changed, and refuses, before writing anything, a lock without exactly
one entry for either library and a HEAD of either sibling that is not a SHA-1
commit id.

No mocks: this runs the real script, with the real repro.lock, in a scratch
workspace laid out like the real one, whose siblings are real Git checkouts.
Every git process here, the script's included, runs without the caller's
GIT_* variables, global or system config and init templates, so a test run
from a hook or under GIT_DIR cannot reach any repository outside the scratch
workspace.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
SCRIPT = REPOSITORY / "ci" / "pin-libraries-under-test.py"
LOCK = REPOSITORY / "repro.lock"
RUST, NIM = "codetracer-trace-format", "codetracer-trace-format-nim"
LIBRARIES = (RUST, NIM)
ENTRY = r'", coord_kind = "vcs",[^}]*?revision = "([0-9a-f]+)", integrity = "git-sha1:([0-9a-f]+)"'


def isolated_environment():
    """os.environ without GIT_*, with no global or system Git config."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


GIT_ENV = isolated_environment()


def git(directory, *argv):
    return subprocess.run(
        ["git", "-C", str(directory), "-c", "user.name=conformance", "-c",
         "user.email=conformance@example.invalid", "-c", "commit.gpgsign=false",
         "-c", "core.hooksPath=" + os.devnull, *argv],
        check=True, capture_output=True, text=True, env=GIT_ENV, timeout=60).stdout.strip()


def pinned(text, name):
    """The (revision, integrity) of the one locked vcs entry of `name`."""
    found = re.findall(r'\{ name = "' + re.escape(name) + ENTRY, text)
    if len(found) != 1:
        raise AssertionError(f"{name}: {len(found)} locked entries")
    return found[0]


def entry(text, name):
    found = re.findall(r'\{ name = "' + re.escape(name) + r'", coord_kind = "vcs",[^}]*\}', text)
    if len(found) != 1:
        raise AssertionError(f"{name}: {len(found)} locked entries")
    return found[0]


class PinLibrariesUnderTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name).resolve()
        self.root = self.workspace / "codetracer-trace-format-conformance"
        (self.root / "ci").mkdir(parents=True)
        shutil.copy2(SCRIPT, self.root / "ci" / SCRIPT.name)
        self.lock = self.root / "repro.lock"
        shutil.copy2(LOCK, self.lock)
        self.original = LOCK.read_bytes()
        self.heads = {name: self.commit(name) for name in LIBRARIES}
        self.assertNotEqual(self.heads[RUST], self.heads[NIM])

    def commit(self, name, message=None, object_format="sha1"):
        sibling = self.workspace / name
        if not (sibling / ".git").exists():
            sibling.mkdir(exist_ok=True)
            git(sibling, "init", "-q", "--template=", "--object-format=" + object_format)
        # The library's name in the message: the two siblings never share a HEAD.
        git(sibling, "commit", "-q", "--allow-empty", "-m", message or ("change under test in " + name))
        return git(sibling, "rev-parse", "HEAD")

    def pin(self):
        return subprocess.run([sys.executable, "-B", str(self.root / "ci" / SCRIPT.name)],
                              cwd=self.root, capture_output=True, text=True, timeout=60,
                              env=GIT_ENV, check=False)

    def expected(self, lock, heads):
        """`lock` with the vcs entry of each library in `heads` pinned to it, as bytes."""
        text = lock.decode()
        for name, head in heads.items():
            old = entry(text, name)
            revision, integrity = pinned(old, name)
            new = old.replace(f'revision = "{revision}"', f'revision = "{head}"')
            new = new.replace(f'integrity = "git-sha1:{integrity}"', f'integrity = "git-sha1:{head}"')
            text = text.replace(old, new)
        return text.encode()

    def test_both_library_entries_name_their_own_sibling_heads(self):
        run = self.pin()
        self.assertEqual(run.returncode, 0, run.stderr)
        after = self.lock.read_text()
        self.assertEqual(pinned(after, RUST), (self.heads[RUST],) * 2)
        self.assertEqual(pinned(after, NIM), (self.heads[NIM],) * 2)
        # Nothing but the four pinned commit ids may change, as bytes.
        self.assertEqual(self.lock.read_bytes(), self.expected(self.original, self.heads))

    def test_reports_each_changed_entry_once_and_nothing_when_pinned(self):
        old = {name: pinned(self.original.decode(), name)[0] for name in LIBRARIES}
        first = self.pin()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.splitlines(),
                         [f"{name}: {old[name]} -> {self.heads[name]}" for name in LIBRARIES])
        pinned_bytes = self.lock.read_bytes()
        second = self.pin()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout, "", "an already pinned lock must report no change")
        self.assertEqual(self.lock.read_bytes(), pinned_bytes)

    def test_only_the_moved_library_is_reported(self):
        self.assertEqual(self.pin().returncode, 0)
        before = self.heads[NIM]
        moved = self.commit(NIM, "next change in " + NIM)
        run = self.pin()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), [f"{NIM}: {before} -> {moved}"])
        self.assertEqual(self.lock.read_bytes(), self.expected(self.original, {RUST: self.heads[RUST], NIM: moved}))

    def test_entries_that_only_resemble_a_library_entry_are_left_alone(self):
        one, two = "1" * 40, "2" * 40
        decoys = ('{ name = "fork-codetracer-trace-format", coord_kind = "vcs", url = "u", '
                  f'revision = "{one}", integrity = "git-sha1:{one}", version = "" }}, '
                  '{ name = "codetracer-trace-format", coord_kind = "path", url = "u", '
                  f'revision = "{two}", integrity = "git-sha1:{two}", version = "" }}, ')
        lock = self.original.replace(b"deps = [", b"deps = [" + decoys.encode(), 1)
        self.assertNotEqual(lock, self.original)
        self.lock.write_bytes(lock)
        run = self.pin()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.lock.read_bytes(), self.expected(lock, self.heads))
        self.assertIn(decoys.encode(), self.lock.read_bytes())

    def assertRefused(self, run, message, lock_before):
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(message, run.stderr)
        self.assertEqual(self.lock.read_bytes(), lock_before, "a refused pin must leave the lock alone")

    def without_entry(self, name):
        text = self.original.decode()
        return text.replace(entry(text, name), "").replace("[, ", "[").replace(", , ", ", ").replace(", ]", "]").encode()

    def test_a_missing_entry_of_either_library_is_refused(self):
        for name in LIBRARIES:
            with self.subTest(name):
                lock = self.without_entry(name)
                self.lock.write_bytes(lock)
                self.assertRefused(self.pin(), f"{name}: expected exactly one locked entry, found 0", lock)

    def test_a_duplicated_entry_of_either_library_is_refused(self):
        for name in LIBRARIES:
            with self.subTest(name):
                text = self.original.decode()
                old = entry(text, name)
                lock = text.replace(old, old + ", " + old).encode()
                self.lock.write_bytes(lock)
                self.assertRefused(self.pin(), f"{name}: expected exactly one locked entry, found 2", lock)

    def test_a_head_of_either_sibling_that_is_not_a_sha1_commit_id_is_refused(self):
        for name in LIBRARIES:
            with self.subTest(name):
                shutil.rmtree(self.workspace / name)
                head = self.commit(name, object_format="sha256")
                self.assertEqual(len(head), 64)
                self.assertRefused(self.pin(), f"{name}: HEAD {head!r} is not a commit id", self.original)
                shutil.rmtree(self.workspace / name)
                self.heads[name] = self.commit(name)


if __name__ == "__main__":
    unittest.main()
