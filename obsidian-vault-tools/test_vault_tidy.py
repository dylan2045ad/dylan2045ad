"""Run: python3 -m unittest test_vault_tidy -v"""
import tempfile
import unittest
from pathlib import Path

import vault_tidy as vt


def make_vault(files: dict) -> Path:
    root = Path(tempfile.mkdtemp())
    (root / ".obsidian").mkdir()
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body) if isinstance(body, bytes) else p.write_text(body, "utf-8")
    return root


def run(root, *args):
    vt.main([str(root), *args])


class TidyTest(unittest.TestCase):
    def setUp(self):
        self.root = make_vault({
            # identical root copy of a clipping -> trash, link keeps working
            "Network identities.md": "same body",
            "Clippings/Network identities.md": "same body",
            # same name, different content -> left alone, reported
            "Sweden abandoned socialism.md": "root version",
            "Clippings/Sweden abandoned socialism.md": "clipping version",
            # Untitled with a title -> renamed, inbound link follows
            "Untitled 3.md": "---\ntitle: Fusion replaces oil\n---\nbody",
            "Index.md": "See [[Untitled 3]] and [[Clippings/Old/Moved note|alias]]\n"
                        "![](pic.png) and ![x](<my pic.png>)\n"
                        "```\n[[Not a link]]\n```\n`[[inline code]]` [[Ghost]]",
            # empty, unlinked -> trash
            "Untitled 7.md": "---\ntags: []\n---\n  \n",
            # path wikilink to a moved note -> [[Moved note]]
            "Clippings/Moved note.md": "x",
            # attachments moved into Attachments/ -> md links repointed
            "Attachments/pic.png": b"\x89PNG",
            "Attachments/my pic.png": b"\x89PNG2",
            "Attachments/orphan.jpg": b"\xff\xd8",
            # sync-breaking names
            "Q&A: what's next?.md": "linked from [[Q&A: what's next?]]",
            # sync conflict copy identical -> trash
            "Ideas.md": "idea",
            "Ideas.sync-conflict-20261220-101010-ABCDEF.md": "idea",
            "Plans.md": "plan v1",
            "Plans (Dylan's conflicted copy 2026-12-20).md": "plan v2",
        })

    def test_dry_run_changes_nothing(self):
        before = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*"))
        run(self.root)
        after = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*")
                       if p.name != vt.REPORT_NAME)
        self.assertEqual(before, after)
        self.assertIn("DRY RUN", (self.root / vt.REPORT_NAME).read_text())

    def test_apply_then_undo(self):
        run(self.root, "--apply")
        r = self.root
        self.assertFalse((r / "Network identities.md").exists())
        self.assertTrue((r / ".trash/Network identities.md").exists())
        self.assertTrue((r / "Sweden abandoned socialism.md").exists())
        self.assertTrue((r / "Fusion replaces oil.md").exists())
        self.assertFalse((r / "Untitled 7.md").exists())
        self.assertFalse((r / "Ideas.sync-conflict-20261220-101010-ABCDEF.md").exists())
        self.assertTrue((r / "Plans (Dylan's conflicted copy 2026-12-20).md").exists())
        self.assertTrue((r / "Q&A- what's next-.md").exists())

        idx = (r / "Index.md").read_text()
        self.assertIn("[[Fusion replaces oil]]", idx)
        self.assertIn("[[Moved note|alias]]", idx)
        self.assertIn("![](Attachments/pic.png)", idx)
        self.assertIn("![x](Attachments/my%20pic.png)", idx)
        self.assertIn("[[Not a link]]", idx)       # code untouched
        self.assertIn("`[[inline code]]`", idx)
        self.assertIn("[[Q&A- what's next-]]", (r / "Q&A- what's next-.md").read_text())

        report = (r / vt.REPORT_NAME).read_text()
        self.assertIn("Sweden abandoned socialism", report)
        self.assertIn("conflicted copy", report)
        self.assertIn("orphan.jpg", report)
        self.assertIn("`Ghost` ×1", report)

        # second run finds nothing left to do
        plan = vt.Plan(vt.Vault(r).scan()).build()
        self.assertEqual((plan.trash, plan.rename), ({}, {}))
        self.assertFalse(any(plan.edits.values()))

        vt.undo(r)
        self.assertTrue((r / "Network identities.md").exists())
        self.assertTrue((r / "Untitled 3.md").exists())
        self.assertIn("[[Untitled 3]]", (r / "Index.md").read_text())
        self.assertTrue((r / "Q&A: what's next?.md").exists())


if __name__ == "__main__":
    unittest.main()
