"""Budgets from a small TOML file (tomllib, Python 3.11+).

    [limits]            # absolute bytes after the change
    flash = "60K"
    ram = 12288
    [growth]            # what one change may add
    total = "1K"
    cluster = 512
    [deny]              # symbols that must never become reachable
    symbols = ["malloc", "_dtoa_r", "__aeabi_dmul"]
"""
import tomllib


def _bytes(v):
    if isinstance(v, int):
        return v
    s = str(v).strip().upper()
    mult = 1
    if s.endswith("K"):
        mult, s = 1024, s[:-1]
    elif s.endswith("M"):
        mult, s = 1024 * 1024, s[:-1]
    return int(float(s) * mult) if "." in s else int(s, 0) * mult


def load(path):
    with open(path, "rb") as f:
        return tomllib.load(f)


def check(cfg, report, new_graph):
    """List of (rule, message). Empty means pass."""
    fails = []
    lim = cfg.get("limits", {})
    used = {"flash": report.new_total["flash"] + report.new_total["data"],
            "ram": report.new_total["ram"] + report.new_total["data"]}
    for k in ("flash", "ram"):
        if k in lim and used[k] > _bytes(lim[k]):
            fails.append((f"limits.{k}", f"{k} {used[k]:,} B > limit {_bytes(lim[k]):,} B"))
    gr = cfg.get("growth", {})
    d = report.delta
    added = d.get("flash", 0) + d.get("data", 0)
    if "total" in gr and added > _bytes(gr["total"]):
        fails.append(("growth.total", f"flash grew {added:+,} B > allowed {_bytes(gr['total']):,} B"))
    if "cluster" in gr:
        for c in report.clusters:
            if c.bytes > _bytes(gr["cluster"]):
                via = c.culprits[0][0] if c.culprits else "?"
                fails.append(("growth.cluster", f"{c.head} (+{c.bytes:,} B, via {via}) > allowed {_bytes(gr['cluster']):,} B"))
    deny = cfg.get("deny", {}).get("symbols", [])
    reach = new_graph.reachable()
    for name in deny:
        n = new_graph.by_name.get(name)
        if n is not None and n.id in reach:
            p = new_graph.path_to(n.id)
            chain = " -> ".join(new_graph.nodes[i].name for i in p) if p else name
            fails.append(("deny", f"{name} is linked: {chain}"))
    return fails
