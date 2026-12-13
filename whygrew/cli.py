import argparse
import sys

from . import __version__, budget, report
from .diff import diff, why
from .elf import ELF
from .graph import Graph


def _graph(path, mapfile, args):
    return Graph(ELF.load(path), use_code=not args.relocs_only, use_relocs=not args.code_only, map_path=mapfile)


def main(argv=None):
    p = argparse.ArgumentParser(prog="whygrew", description="Explain firmware size growth by the reference that pulled the bytes in.")
    p.add_argument("--version", action="version", version=f"whygrew {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--code-only", action="store_true", help="ignore relocations even if the ELF has them")
        sp.add_argument("--relocs-only", action="store_true", help="only use relocations (needs -Wl,--emit-relocs)")

    d = sub.add_parser("diff", help="compare two builds")
    d.add_argument("old")
    d.add_argument("new")
    d.add_argument("--old-map")
    d.add_argument("--new-map")
    d.add_argument("--budget", help="TOML file with limits / growth / deny")
    d.add_argument("--format", choices=["text", "md", "json"], default="text")
    d.add_argument("--top", type=int, default=8)
    common(d)

    w = sub.add_parser("why", help="show the reference chain that keeps a symbol in the image")
    w.add_argument("elf")
    w.add_argument("symbol", nargs="+")
    w.add_argument("--map")
    common(w)

    t = sub.add_parser("top", help="symbols ranked by retained size (what would go away with them)")
    t.add_argument("elf")
    t.add_argument("--map")
    t.add_argument("-n", type=int, default=20)
    common(t)

    a = p.parse_args(argv)
    if a.cmd == "diff":
        old, new = _graph(a.old, a.old_map, a), _graph(a.new, a.new_map, a)
        rep = diff(old, new)
        fails = budget.check(budget.load(a.budget), rep, new) if a.budget else None
        if a.format == "md":
            print(report.markdown(rep, fails, top=a.top))
        elif a.format == "json":
            print(report.as_json(rep, fails))
        else:
            print(report.text(rep, top=a.top))
            if fails is not None:
                print("\nBudget: " + ("ok" if not fails else "FAILED"))
                for r, m in fails:
                    print(f"  {r}: {m}")
        return 1 if fails else 0
    if a.cmd == "why":
        g = _graph(a.elf, a.map, a)
        rc = 0
        for s in a.symbol:
            try:
                chain = why(g, s)
            except KeyError:
                print(f"{s}: not in the image")
                rc = 1
                continue
            print(f"{s}: " + (" -> ".join(chain) if chain else "kept, but no reference chain found (KEEP / unseen reference)"))
        return rc
    if a.cmd == "top":
        g = _graph(a.elf, a.map, a)
        size, _ = g.retained()
        rows = sorted(((size.get(n.id, 0), n) for n in g.nodes), key=lambda x: (-x[0], x[1].name))[:a.n]
        print(f"{'retained':>9} {'self':>7}  symbol")
        for r, n in rows:
            print(f"{r:9,} {n.size:7,}  {n.name}" + (f"  [{n.origin}]" if n.origin else ""))
        return 0


if __name__ == "__main__":
    sys.exit(main())
