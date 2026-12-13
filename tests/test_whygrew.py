import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from whygrew import budget, cli
from whygrew.diff import diff, why
from whygrew.elf import ELF
from whygrew.graph import Graph

FW = os.path.join(os.path.dirname(__file__), "..", "examples", "fw")


def g(name, **kw):
    m = os.path.join(FW, name.replace(".relocs", "").replace(".elf", ".map"))
    return Graph(ELF.load(os.path.join(FW, name)), map_path=m if kw.pop("map", True) else None, **kw)


def edges(gr):
    return {(gr.nodes[a].name, gr.nodes[b].name) for a, bs in gr.edges.items() for b in bs}


class GraphTest(unittest.TestCase):
    def test_code_graph_matches_relocations(self):
        for v in ("v1", "v2"):
            e = ELF.load(os.path.join(FW, f"{v}.relocs.elf"))
            code = edges(Graph(e, use_relocs=False))
            rel = edges(Graph(e, use_code=False))
            self.assertEqual(rel - code, set(), v)          # nothing the linker saw is missed
            self.assertLessEqual(len(code - rel), 2, v)    # libgcc asm branches with no reloc

    def test_only_entry_and_vectors_are_roots_with_map(self):
        gr = g("v2.elf")
        self.assertEqual({gr.nodes[r].name for r in gr.roots}, {"vectors", "Reset_Handler"})

    def test_why_chain(self):
        self.assertEqual(why(g("v2.elf"), "_dtoa_r"),
                         ["Reset_Handler", "main", "snprintf", "_svfprintf_r", "_printf_float", "__cvt", "_dtoa_r"])

    def test_retained_sizes(self):
        gr = g("v2.elf")
        size, _ = gr.retained()
        snp = gr.by_name["snprintf"]
        self.assertGreater(size[snp.id], 12000)
        self.assertLessEqual(size[snp.id], size[gr.by_name["main"].id])


class DiffTest(unittest.TestCase):
    def setUp(self):
        self.rep = diff(g("v1.elf"), g("v2.elf"))

    def test_snprintf_group_holds_most_of_the_growth(self):
        top = self.rep.clusters[0]
        self.assertEqual(top.head, "snprintf")
        self.assertEqual(top.culprits[0][1], ["Reset_Handler", "main"])
        self.assertGreater(top.bytes, 0.95 * sum(c.bytes for c in self.rep.clusters))

    def test_rollup_names_main(self):
        r = self.rep.rollup[0]
        self.assertEqual(r.culprits, ["main"])
        self.assertIn("snprintf", r.targets)
        self.assertEqual(sum(x.bytes for x in self.rep.rollup), sum(c.bytes for c in self.rep.clusters))

    def test_reverse_diff_reports_removal(self):
        back = diff(g("v2.elf"), g("v1.elf"))
        self.assertEqual(back.clusters, [])
        self.assertEqual(back.removed[0].head, "snprintf")

    def test_budget(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[limits]\nflash = "64K"\n[growth]\ntotal = "1K"\n[deny]\nsymbols = ["malloc", "nope"]\n')
        try:
            fails = budget.check(budget.load(f.name), self.rep, g("v2.elf"))
        finally:
            os.unlink(f.name)
        rules = [r for r, _ in fails]
        self.assertEqual(rules, ["growth.total", "deny"])
        self.assertIn("main -> snprintf", fails[1][1])

    def test_bytes_parser(self):
        self.assertEqual(budget._bytes("1.5K"), 1536)
        self.assertEqual(budget._bytes("0x400"), 1024)
        self.assertEqual(budget._bytes(7), 7)


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(list(args))
        return rc, buf.getvalue()

    def test_markdown_and_json(self):
        a, b = os.path.join(FW, "v1.elf"), os.path.join(FW, "v2.elf")
        rc, md = self.run_cli("diff", a, b, "--format", "md")
        self.assertEqual(rc, 0)
        self.assertIn("Who pulled the new bytes in", md)
        rc, js = self.run_cli("diff", a, b, "--format", "json")
        self.assertEqual(json.loads(js)["clusters"][0]["head"], "snprintf")

    def test_why_unknown_symbol(self):
        rc, out = self.run_cli("why", os.path.join(FW, "v1.elf"), "malloc")
        self.assertEqual(rc, 1)
        self.assertIn("not in the image", out)


if __name__ == "__main__":
    unittest.main()
