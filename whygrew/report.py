"""Text, Markdown (PR comment / step summary) and JSON output."""
import json
from dataclasses import asdict


def _sz(n):
    return f"{n:+,} B" if n else "0 B"


def _flash(t):
    return t["flash"] + t["data"]


def _n(k, word="symbol"):
    return f"{k} {word}" + ("" if k == 1 else "s")


def short_path(path, keep=4):
    return path if len(path) <= keep else ["…"] + path[-keep:]


def _rollup_text(rep, top):
    out = []
    if rep.rollup:
        out.append("Who pulled the new bytes in:")
        for r in rep.rollup[:top]:
            who = " + ".join(r.culprits)
            out.append(f"  +{r.bytes:,} B  {who}  ->  {', '.join(r.targets) or '-'}  ({_n(r.n_symbols)})")
            if r.path and len(r.culprits) == 1:
                out.append(f"      {' -> '.join(short_path(r.path))}")
        out.append("")
    return out


def text(rep, top=8, limit_syms=6):
    d = rep.delta
    out = [f"flash {_flash(rep.old_total):,} -> {_flash(rep.new_total):,} B ({_sz(d['flash'] + d['data'])}), "
           f"ram {rep.old_total['ram'] + rep.old_total['data']:,} -> {rep.new_total['ram'] + rep.new_total['data']:,} B "
           f"({_sz(d['ram'] + d['data'])})", ""]
    out += _rollup_text(rep, top)
    if rep.clusters:
        out.append("New symbols in groups (first new symbol on the way in):")
    for c in rep.clusters[:top]:
        via = c.culprits[0] if c.culprits else None
        head = f"  +{c.bytes:,} B  {c.head}  ({_n(len(c.symbols))})"
        out.append(head)
        if via and not c.direct:
            out.append(f"      needed below: {' -> '.join(short_path(via[1]))}, through {', '.join(c.shared_with) or 'several paths'}")
        elif via:
            out.append(f"      pulled in by: {' -> '.join(short_path(via[1]))} -> {c.head}")
            for other in c.culprits[1:]:
                out.append(f"      also from:    {other[0]}")
            if c.shared_with:
                out.append(f"      also via:     {', '.join(c.shared_with)}")
        else:
            out.append("      no reference found (KEEP section, or referenced in a way whygrew cannot see)")
        for name, size, origin in c.symbols[:limit_syms]:
            out.append(f"        {size:7,}  {name}" + (f"  [{origin}]" if origin else ""))
        if len(c.symbols) > limit_syms:
            rest = sum(s for _, s, _ in c.symbols[limit_syms:])
            out.append(f"        {rest:7,}  ... {len(c.symbols) - limit_syms} more")
    if len(rep.clusters) > top:
        out.append(f"  ... {len(rep.clusters) - top} smaller groups, {sum(c.bytes for c in rep.clusters[top:]):,} B")
    if rep.grown:
        out.append("")
        out.append("Grew in place:")
        for name, a, b in rep.grown[:top]:
            out.append(f"  {b - a:+7,}  {name} ({a} -> {b})")
    if rep.removed:
        out.append("")
        out.append("Gone:")
        for c in rep.removed[:top]:
            out.append(f"  -{c.bytes:,} B  {c.head} ({_n(len(c.symbols))})")
    if rep.shrunk:
        out.append("")
        out.append("Shrank in place:")
        for name, a, b in rep.shrunk[:top]:
            out.append(f"  {b - a:+7,}  {name} ({a} -> {b})")
    return "\n".join(out)


def markdown(rep, fails=None, top=8, limit_syms=5):
    d = rep.delta
    fl = d["flash"] + d["data"]
    ram = d["ram"] + d["data"]
    status = "" if fails is None else (" :white_check_mark: budget ok" if not fails else " :x: budget failed")
    out = [f"### whygrew: flash {_sz(fl)}, RAM {_sz(ram)}{status}", "",
           "| | before | after | change |", "|---|---:|---:|---:|",
           f"| flash (text + rodata + data) | {_flash(rep.old_total):,} | {_flash(rep.new_total):,} | {_sz(fl)} |",
           f"| RAM (data + bss) | {rep.old_total['ram'] + rep.old_total['data']:,} | {rep.new_total['ram'] + rep.new_total['data']:,} | {_sz(ram)} |", ""]
    if fails:
        out += ["**Budget**", ""] + [f"- `{r}`: {m}" for r, m in fails] + [""]
    if rep.rollup:
        out += ["**Who pulled the new bytes in**", "", "| bytes | existing symbol | now references | symbols | reached via |", "|---:|---|---|---:|---|"]
        for r in rep.rollup[:top]:
            via = " → ".join(f"`{x}`" for x in short_path(r.path)) if len(r.culprits) == 1 else "_shared_"
            out.append(f"| +{r.bytes:,} | {' + '.join(f'`{c}`' for c in r.culprits)} | {', '.join(f'`{t}`' for t in r.targets[:4])}{' …' if len(r.targets) > 4 else ''} | {r.n_symbols} | {via} |")
        out.append("")
    if rep.clusters:
        out += ["<details><summary>new symbols in groups</summary>", "", "| bytes | first new symbol | pulled in by | symbols |", "|---:|---|---|---:|"]
        for c in rep.clusters[:top]:
            via = " → ".join(f"`{x}`" for x in short_path(c.culprits[0][1])) if c.culprits else "_no reference found_"
            if c.shared_with:
                via += (" (also via " if c.direct else " (through ") + ", ".join(f"`{x}`" for x in c.shared_with[:3]) + ")"
            out.append(f"| +{c.bytes:,} | `{c.head}` | {via} | {len(c.symbols)} |")
        out.append("")
        for c in rep.clusters[:top]:
            syms = ", ".join(f"`{n}` {s:,}" for n, s, _ in c.symbols[:limit_syms])
            out.append(f"- `{c.head}`: {syms}{' …' if len(c.symbols) > limit_syms else ''}")
        out.append("\n</details>\n")
    if rep.grown:
        out += ["**Grew in place:** " + ", ".join(f"`{n}` {b - a:+,}" for n, a, b in rep.grown[:top]), ""]
    if rep.removed:
        out += ["**Gone:** " + ", ".join(f"`{c.head}` -{c.bytes:,}" for c in rep.removed[:top]), ""]
    return "\n".join(out)


def as_json(rep, fails=None):
    o = asdict(rep)
    o["delta"] = rep.delta
    if fails is not None:
        o["budget_failures"] = [{"rule": r, "message": m} for r, m in fails]
    return json.dumps(o, indent=2)
