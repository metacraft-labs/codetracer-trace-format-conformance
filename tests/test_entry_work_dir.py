"""The entry gate keeps its work directory inside the checkout's build output.

tests/run_entry_coupled.py retains the producers, their images and the Nim
cache it builds them with. Without --work-root it used to create a fresh
`entry-coupled-XXXXXXXX` directory in the checkout's parent (the workspace
root) on every run and never removed it, so each `just test` left another
directory outside the repository. The default must be one fixed directory in
the checkout's ignored `target/`, replaced by each run; --work-root still
names a separate, fresh directory.

No mocks: this runs the script's own work-directory selection (the
`if args.work_root:` statement, with the script's imports), not a copy of it,
in a scratch workspace laid out like the real one.
"""
import argparse
import ast
import os
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "run_entry_coupled.py"


def selection_code():
    """The script's imports and its work-directory selection, compiled."""
    tree = ast.parse(SCRIPT.read_text(), str(SCRIPT))
    imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    found = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.If) and ast.unparse(node.test) == "args.work_root"
    ]
    if len(found) != 1:
        raise AssertionError("run_entry_coupled.py must select its work directory in "
                             "exactly one `if args.work_root:` statement; found %d" % len(found))
    module = ast.Module(body=imports + found, type_ignores=[])
    return compile(ast.fix_missing_locations(module), str(SCRIPT), "exec")


def select(root, work_root=None):
    scope = {"args": argparse.Namespace(work_root=work_root), "root": root}
    exec(selection_code(), scope)
    return Path(scope["work"])


class EntryWorkDirectory(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name).resolve()
        self.root = self.workspace / "codetracer-trace-format-conformance"
        (self.root / "tests").mkdir(parents=True)

    def test_default_runs_leave_nothing_outside_the_checkout(self):
        before = sorted(os.listdir(self.workspace))
        first = select(self.root)
        self.assertTrue(first.is_dir())
        (first / "nim-images").mkdir()
        (first / "nim-images" / "stale.ct").write_bytes(b"previous run")
        second = select(self.root)
        self.assertEqual(sorted(os.listdir(self.workspace)), before,
                         "the entry gate wrote work directories into the workspace root")
        self.assertEqual(first, second, "each run must reuse one fixed work directory")
        self.assertEqual(second, self.root / "target" / "entry-coupled")
        self.assertEqual(os.listdir(second), [], "a run must start from an empty work directory")

    def test_explicit_work_root_is_fresh_and_kept_where_named(self):
        named = self.workspace / "separate-copy"
        self.assertEqual(select(self.root, named), named)
        self.assertTrue(named.is_dir())
        with self.assertRaises(FileExistsError):
            select(self.root, named)


if __name__ == "__main__":
    unittest.main()
