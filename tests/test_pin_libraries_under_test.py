"""CI pins repro.lock to exactly the library commits it is testing.

ci/pin-libraries-under-test.py rewrites the revision and the integrity of the
two library entries of repro.lock to the HEAD of the sibling checkouts, and
nothing else: not the other library's entry, not this repository's own entry,
not a byte of the rest of the lock. It prints each entry it changed, exits 0
whether or not anything changed, and refuses a lock it cannot pin unambiguously
or a HEAD that is not a commit id.

No mocks: this runs the real script, with the real repro.lock, in a scratch
workspace laid out like the real one, whose siblings are real Git checkouts.
"""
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
LIBRARIES = ("codetracer-trace-format", "codetracer-trace-format-nim")
ENTRY = r'\{ name = "%s", coord_kind = "vcs",[^}]*?revision = "([0-9a-f]+)", integrity = "git-sha1:([0-9a-f]+)"'


def git(directory, *argv):
    return subprocess.run(
        ["git", "-C", str(directory), "-c", "user.name=conformance", "-c",
         "user.email=conformance@example.invalid", "-c", "commit.gpgsign=false", *argv],
        check=True, capture_output=True, text=True).stdout.strip()


def pinned(text, name):
    """The (revision, integrity) of the one locked entry of `name`."""
    found = re.findall(ENTRY % re.escape(name), text)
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
        self.heads = {}
        for name in LIBRARIES:
            self.heads[name] = self.commit(name)

    def commit(self, name, message="change under test", object_format=None):
        sibling = self.workspace / name
        if not (sibling / ".git").exists():
            sibling.mkdir(exist_ok=True)
            init = ["init", "-q"] + (["--object-format=" + object_format] if object_format else [])
            git(sibling, *init)
        git(sibling, "commit", "-q", "--allow-empty", "-m", message)
        return git(sibling, "rev-parse", "HEAD")

    def pin(self):
        return subprocess.run([sys.executable, "-B", str(self.root / "ci" / SCRIPT.name)],
                              cwd=self.root, capture_output=True, text=True, timeout=60, check=False)

    def test_both_library_entries_name_the_sibling_heads(self):
        before = self.lock.read_text()
        run = self.pin()
        self.assertEqual(run.returncode, 0, run.stderr)
        after = self.lock.read_text()
        for name in LIBRARIES:
            self.assertEqual(pinned(after, name), (self.heads[name], self.heads[name]),
                             f"{name} must be pinned, revision and integrity, to its sibling's HEAD")
        # Nothing but the four pinned commit ids may change: not the
        # conformance entry, not the packages, not the formatting.
        mask = before
        for name in LIBRARIES:
            for old in pinned(before, name):
                mask = mask.replace(old, "<pinned>")
        masked_after = after
        for name in LIBRARIES:
            masked_after = masked_after.replace(self.heads[name], "<pinned>")
        self.assertEqual(masked_after, mask)

    def test_reports_each_changed_entry_once_and_nothing_when_pinned(self):
        old = {name: pinned(self.lock.read_text(), name)[0] for name in LIBRARIES}
        first = self.pin()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.splitlines(),
                         [f"{name}: {old[name]} -> {self.heads[name]}" for name in LIBRARIES])
        pinned_text = self.lock.read_text()
        second = self.pin()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout, "", "an already pinned lock must report no change")
        self.assertEqual(self.lock.read_text(), pinned_text)

    def test_only_the_moved_library_is_reported(self):
        self.assertEqual(self.pin().returncode, 0)
        before = self.heads["codetracer-trace-format-nim"]
        moved = self.commit("codetracer-trace-format-nim", "next change")
        run = self.pin()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), [f"codetracer-trace-format-nim: {before} -> {moved}"])
        self.assertEqual(pinned(self.lock.read_text(), "codetracer-trace-format-nim"), (moved, moved))
        self.assertEqual(pinned(self.lock.read_text(), "codetracer-trace-format"),
                         (self.heads["codetracer-trace-format"],) * 2)

    def assertRefused(self, run, message, lock_before):
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(message, run.stderr)
        self.assertEqual(self.lock.read_text(), lock_before, "a refused pin must leave the lock alone")

    def test_a_missing_library_entry_is_refused(self):
        text = re.sub(r'\{ name = "codetracer-trace-format-nim", coord_kind = "vcs",[^}]*\}, ?', "",
                      self.lock.read_text())
        text = re.sub(r', \{ name = "codetracer-trace-format-nim", coord_kind = "vcs",[^}]*\}', "", text)
        self.lock.write_text(text)
        self.assertRefused(self.pin(), "codetracer-trace-format-nim: expected exactly one locked entry, found 0",
                           text)

    def test_a_duplicated_library_entry_is_refused(self):
        text = self.lock.read_text()
        entry = re.search(r'\{ name = "codetracer-trace-format", coord_kind = "vcs",[^}]*\}', text).group(0)
        text = text.replace(entry, entry + ", " + entry)
        self.lock.write_text(text)
        self.assertRefused(self.pin(), "codetracer-trace-format: expected exactly one locked entry, found 2",
                           text)

    def test_a_head_that_is_not_a_sha1_commit_id_is_refused(self):
        shutil.rmtree(self.workspace / "codetracer-trace-format")
        head = self.commit("codetracer-trace-format", object_format="sha256")
        self.assertEqual(len(head), 64)
        self.assertRefused(self.pin(), f"codetracer-trace-format: HEAD {head!r} is not a commit id",
                           LOCK.read_text())


if __name__ == "__main__":
    unittest.main()
