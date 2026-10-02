import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

import link_grove as app


class LinkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "docs"
        self.root.mkdir()

    def page(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def test_handbook(self):
        result = app.check(Path("examples/handbook"), "index.md")
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["links"], 5)
        self.assertEqual(len(result["edges"]), 5)

    def test_unicode_and_duplicates(self):
        self.page("a.md", "# Чай и кофе\n# Чай и кофе\n[ещё](#чай-и-кофе-1)\n"
                          "[top](#%D1%87%D0%B0%D0%B9-и-кофе)\n[wrong](#чай-и-кофе-2)")
        self.assertEqual(app.check(self.root)["issues"], [
            {"line": 5, "page": "a.md", "reason": "missing anchor", "target": "#чай-и-кофе-2"}
        ])

    def test_ignored_content(self):
        self.page("a.md", "~~~\n[x](x)\n~~~\n    [x](x)\n\x60[x](x)\x60\n<!-- [x](x)\n[x](x) -->\n"
                          "[site](https://example.org) [mail](mailto:test@example.org) [cdn](//example.org)\n")
        report = app.check(self.root)
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["links"], 0)

    def test_paths(self):
        self.page("a.md", '[a](dir/a%20b.md?q=123#jump "title") ![asset](dir/plot(2).png)\n'
                          '[b](<dir/a b.md>) [dir](dir/)')
        self.page("dir/a b.md", '<a id="jump"></a>\n[home](/a.md)\n')
        self.page("dir/plot(2).png", "")
        self.page("dir/README.md", "")
        result = app.check(self.root, "a.md")
        self.assertEqual(result["issues"], [])
        self.assertEqual(len(result["edges"]), 3)

    def test_no_escape(self):
        self.page("a.md", "[x](../else.md) [y](%2e%2e/x)")
        self.assertEqual([i["reason"] for i in app.check(self.root)["issues"]], ["outside root"] * 2)

    def test_symlink(self):
        self.page("a.md", "[secret](another.md)")
        try:
            (self.root / "another.md").symlink_to(self.root.parent / "secret.md")
        except OSError:
            self.skipTest("symlinks not available")
        self.assertEqual(app.check(self.root)["issues"][0]["reason"], "outside root")

    def test_references(self):
        self.page("a.md", "[Home][jump   here] [missing][]\n![icon][img]\n"
                          "[JUMP HERE]: a.md\n[img]: none.svg\n")
        report = app.check(self.root)
        self.assertEqual([i["reason"] for i in report["issues"]], ["undefined reference", "missing path"])
        self.assertEqual(report["issues"][0]["target"], "missing")

    def test_unreachable_cycles(self):
        self.page("a.md", "[home](a.md)")
        self.page("b.md", "[c](c.md)")
        self.page("c.md", "[b](b.md)")
        self.assertEqual(app.check(self.root)["issues"], [])
        result = app.check(self.root, "a.md")
        self.assertEqual([d["page"] for d in result["issues"]], ["b.md", "c.md"])
        self.assertNotIn(("a.md", "a.md"), result["edges"])

    def test_dot_quoting(self):
        result = {"pages": ['x"y.md'], "issues": [], "edges": []}
        self.assertIn(r'"x\"y.md"', "\n".join(app.dot(result)))

    def test_cli_codes_and_json(self):
        self.page("a.md", "[x](missing.md)")
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(app.main([str(self.root), "--format", "json"]), 1)
            self.assertEqual(app.main([str(self.root), "--entry", "unknown.md"]), 2)
        self.assertEqual(json.loads(out.getvalue())["issues"][0]["target"], "missing.md")
