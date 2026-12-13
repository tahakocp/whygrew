#!/usr/bin/env python3
"""Compare the graph whygrew reads from machine code with the one from relocations.

Link once more with -Wl,--emit-relocs and pass that ELF. Prints JSON with edge counts,
edges only the relocations have (missed) and edges only the code scan has (extra)."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from whygrew.elf import ELF  # noqa: E402
from whygrew.graph import Graph  # noqa: E402


def names(g):
    return {(g.nodes[a].name, g.nodes[b].name) for a, bs in g.edges.items() for b in bs}


def check(path):
    e = ELF.load(path)
    t = time.perf_counter()
    code = Graph(e, use_relocs=False)
    ms = (time.perf_counter() - t) * 1000
    rel = Graph(e, use_code=False)
    c, r = names(code), names(rel)
    return {"elf": os.path.basename(path), "symbols": len(code.nodes), "code_edges": len(c), "reloc_edges": len(r),
            "shared": len(c & r), "missed": sorted(r - c), "extra": sorted(c - r), "code_graph_ms": round(ms, 1)}


if __name__ == "__main__":
    out = [check(p) for p in sys.argv[1:]]
    print(json.dumps(out, indent=2))
    sys.exit(1 if any(o["missed"] for o in out) else 0)
