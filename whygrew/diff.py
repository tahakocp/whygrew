"""Group the bytes a change added by the new reference that pulled them in."""
from dataclasses import dataclass, field


@dataclass
class Cluster:
    head: str                 # first new symbol on the way in (top of the new dominator subtree)
    bytes: int
    symbols: list             # [(name, size, origin)] largest first
    culprits: list            # [(old symbol, path from root to it)] that now reference head
    shared_with: list = field(default_factory=list)  # other groups that also lead here
    regions: dict = field(default_factory=dict)
    direct: bool = True       # False: no old symbol references it directly; culprit is the dominator


@dataclass
class Rollup:
    culprits: list            # old symbols whose new references lead here (one, or several when shared)
    bytes: int
    targets: list             # new symbols those old symbols now reference directly
    path: list                # root -> first culprit
    n_symbols: int


@dataclass
class Report:
    old_total: dict
    new_total: dict
    clusters: list            # Cluster, largest first
    grown: list               # [(name, old size, new size)] for symbols present in both
    removed: list             # Cluster-like groups of bytes that went away (computed old-wise)
    shrunk: list
    rollup: list = field(default_factory=list)

    @property
    def delta(self):
        return {k: self.new_total.get(k, 0) - self.old_total.get(k, 0) for k in set(self.old_total) | set(self.new_total)}


def totals(g):
    """Bytes per region from the section headers (not just sized symbols)."""
    from .elf import SHF_ALLOC
    from .graph import _region
    t = {"flash": 0, "data": 0, "ram": 0}
    for s in g.elf.sections:
        if s.flags & SHF_ALLOC and s.size and not s.name.startswith((".stack", "._user_heap", ".heap")):
            t[_region(s)] += s.size
    return t


def _clusters(old, new):
    """Clusters of symbols that exist in `new` but not in `old`."""
    old_names = {n.name for n in old.nodes} | {a for n in old.nodes for a in n.aliases}
    is_new = {n.id: (n.name not in old_names and not any(a in old_names for a in n.aliases)) for n in new.nodes}
    idom = new.dominators()
    heads = {}
    for n in new.nodes:
        if not is_new[n.id]:
            continue
        h = n.id
        while True:
            d = idom.get(h)
            if d is None or d < 0 or not is_new[d]:
                break
            h = d
        heads.setdefault(h, []).append(n.id)
    top = {m: h for h, ms in heads.items() for m in ms}
    preds = {}
    for u, vs in new.edges.items():
        for v in vs:
            preds.setdefault(v, set()).add(u)
    out = []
    for h, members in heads.items():
        culprits = []
        # old symbols that reference anything in this cluster; prefer edges into the head
        mset = set(members)
        refs = sorted({u for m in members for u in preds.get(m, ()) if not is_new[u]},
                      key=lambda u: (h not in new.edges.get(u, ()), new.nodes[u].name))
        for u in refs[:4]:
            path = new.path_to(u) or [u]
            culprits.append((new.nodes[u].name, [new.nodes[p].name for p in path]))
        shared = sorted({new.nodes[top[u]].name for m in members for u in preds.get(m, ())
                         if is_new[u] and top.get(u) not in (None, h)})
        direct = bool(culprits)
        if not culprits and idom.get(h, -1) >= 0:
            # only reachable through several new groups: the old symbol that dominates all of them
            d = idom[h]
            path = new.path_to(d) or [d]
            culprits.append((new.nodes[d].name, [new.nodes[p].name for p in path]))
        syms = sorted(((new.nodes[m].name, new.nodes[m].size, new.nodes[m].origin) for m in members),
                      key=lambda x: (-x[1], x[0]))
        regions = {}
        for m in members:
            regions[new.nodes[m].region] = regions.get(new.nodes[m].region, 0) + new.nodes[m].size
        out.append(Cluster(new.nodes[h].name, sum(s for _, s, _ in syms), syms, culprits, shared_with=shared, regions=regions, direct=direct))
    out.sort(key=lambda c: (-c.bytes, c.head))
    return out


def _new_ids(old, new):
    old_names = {n.name for n in old.nodes} | {a for n in old.nodes for a in n.aliases}
    return {n.id for n in new.nodes if n.name not in old_names and not any(a in old_names for a in n.aliases)}


def rollup(old, new):
    """Attribute every new byte to the old symbol(s) whose new references are the only way to reach it.

    Dominators on a graph made of the new symbols plus one entry node per old symbol that points into
    them: what an entry node dominates exists only because that old symbol now references it."""
    from .graph import Graph  # noqa: F401  (type only)
    newset = _new_ids(old, new)
    reach = new.reachable()
    entries = {}
    for u, vs in new.edges.items():
        if u in newset or u not in reach:
            continue
        t = sorted(v for v in vs if v in newset)
        if t:
            entries[u] = t
    # node ids: new symbols keep their id, entry nodes get ("E", u), virtual root "R"
    succ = {"R": [("E", u) for u in sorted(entries)]}
    for u, t in entries.items():
        succ[("E", u)] = t
    for u in newset:
        succ[u] = sorted(v for v in new.edges.get(u, ()) if v in newset)
    idom = _dominators(succ, "R")
    groups = {}
    for v in newset:
        if v not in idom:
            key = ("unreached",)
        else:
            d = v
            while idom[d] != "R" and not (isinstance(idom[d], tuple)):
                d = idom[d]
            key = (idom[d][1],) if isinstance(idom[d], tuple) else None
            if key is None:
                # shared: collect every old symbol that can reach v
                key = tuple(sorted(u for u, t in entries.items() if _reaches(succ, t, v)))
        groups.setdefault(key, []).append(v)
    out = []
    for key, members in groups.items():
        size = sum(new.nodes[m].size for m in members)
        if key == ("unreached",):
            out.append(Rollup(["(no reference found)"], size, [], [], len(members)))
            continue
        mset = set(members)
        targets = sorted({new.nodes[t].name for u in key for t in entries[u] if t in mset})
        path = new.path_to(key[0]) or [key[0]]
        out.append(Rollup([new.nodes[u].name for u in key], size, targets, [new.nodes[p].name for p in path], len(members)))
    out.sort(key=lambda r: (-r.bytes, r.culprits))
    return out


def _reaches(succ, starts, goal):
    seen, stack = set(starts), list(starts)
    while stack:
        x = stack.pop()
        if x == goal:
            return True
        for y in succ.get(x, ()):
            if y not in seen:
                seen.add(y)
                stack.append(y)
    return False


def _dominators(succ, root):
    order, seen = [], {root}
    stack = [(root, iter(succ.get(root, ())))]
    while stack:
        u, it = stack[-1]
        for v in it:
            if v not in seen:
                seen.add(v)
                stack.append((v, iter(succ.get(v, ()))))
                break
        else:
            order.append(u)
            stack.pop()
    rpo = order[::-1]
    num = {u: i for i, u in enumerate(rpo)}
    preds = {}
    for u in rpo:
        for v in succ.get(u, ()):
            preds.setdefault(v, []).append(u)
    idom = {root: root}

    def meet(a, b):
        while a != b:
            while num[a] > num[b]:
                a = idom[a]
            while num[b] > num[a]:
                b = idom[b]
        return a

    changed = True
    while changed:
        changed = False
        for u in rpo[1:]:
            new = None
            for p in preds.get(u, ()):
                if p in idom:
                    new = p if new is None else meet(p, new)
            if idom.get(u) != new:
                idom[u] = new
                changed = True
    return idom


def diff(old, new):
    oldby = {n.name: n for n in old.nodes}
    newby = {n.name: n for n in new.nodes}
    grown, shrunk = [], []
    for name, n in newby.items():
        o = oldby.get(name)
        if o and n.size != o.size:
            (grown if n.size > o.size else shrunk).append((name, o.size, n.size))
    grown.sort(key=lambda x: x[1] - x[2])
    shrunk.sort(key=lambda x: x[2] - x[1])
    return Report(totals(old), totals(new), _clusters(old, new), grown, _clusters(new, old), shrunk, rollup(old, new))


def why(g, name):
    n = g.by_name.get(name)
    if n is None:
        raise KeyError(name)
    p = g.path_to(n.id)
    return [g.nodes[i].name for i in p] if p else None
