"""Reference graph between the sized symbols of a linked image, plus dominators.

Edges come from two places:
  * the machine code itself (ARM/Thumb: BL, BLX, B.W, B<cond>.W and literal-pool words;
    any architecture: pointer-sized words in data objects), which needs no extra build flags;
  * relocations kept with -Wl,--emit-relocs (or -q), which work for any architecture.
"""
import bisect
import re
import struct
from collections import defaultdict

from .elf import ELF, SHF_ALLOC, SHF_EXECINSTR, SHT_NOBITS, STT_FUNC, STT_OBJECT, STT_SECTION, EM_ARM

ROOT_SECTIONS = ("isr_vector", "vectors", "vector_table", ".init_array", ".preinit_array", ".fini_array", ".init", ".fini")


class Node:
    __slots__ = ("id", "name", "aliases", "addr", "size", "kind", "section", "region", "origin")

    def __repr__(self):
        return f"<{self.name} {self.size}B>"


def _region(sec):
    if sec.type == SHT_NOBITS:
        return "ram"
    if sec.flags & 0x1:  # SHF_WRITE: initialised data lives in flash and RAM
        return "data"
    return "flash"


class Graph:
    def __init__(self, elf: ELF, use_code=True, use_relocs=True, map_path=None):
        self.elf = elf
        self.nodes = []
        self.edges = defaultdict(set)      # node id -> set of node ids
        self.edge_sites = {}               # (src, dst) -> first address that made the edge
        self.edge_kind = {}                # (src, dst) -> "section" for same-input-section ties
        self._build_nodes()
        if use_code:
            self._edges_from_code()
        if use_relocs:
            self.n_relocs = self._edges_from_relocs()
        else:
            self.n_relocs = 0
        self.n_map_links = self._edges_from_map(map_path) if map_path else 0
        self.roots = self._roots()

    # ---- nodes -------------------------------------------------------------
    def _build_nodes(self):
        secs = self.elf.sections
        by_addr = {}
        for s in self.elf.symbols:
            if s.type not in (STT_FUNC, STT_OBJECT) or s.size == 0 or not (0 < s.shndx < len(secs)):
                continue
            sec = secs[s.shndx]
            if not sec.flags & SHF_ALLOC:
                continue
            addr = s.value & ~1 if (s.type == STT_FUNC and self.elf.machine == EM_ARM) else s.value
            key = (addr, sec.index)
            n = by_addr.get(key)
            if n is None:
                n = Node()
                n.id, n.name, n.aliases, n.addr, n.size = len(self.nodes), s.name, [], addr, s.size
                n.kind = "func" if s.type == STT_FUNC else "object"
                n.section, n.region, n.origin = sec.name, _region(sec), None
                by_addr[key] = n
                self.nodes.append(n)
            else:
                # prefer global names over weak/local aliases, keep the rest as aliases
                if s.bind == 1 and n.name not in (x.name for x in self.elf.symbols if x.bind == 1 and x.value == s.value):
                    n.aliases.append(n.name)
                    n.name = s.name
                elif s.name != n.name:
                    n.aliases.append(s.name)
                n.size = max(n.size, s.size)
        self.nodes.sort(key=lambda n: (n.addr, n.section))
        for i, n in enumerate(self.nodes):
            n.id = i
        # unique display names: local statics can share a name
        seen = defaultdict(int)
        for n in self.nodes:
            seen[n.name] += 1
            if seen[n.name] > 1:
                n.name = f"{n.name}#{seen[n.name]}"
        self.by_name = {n.name: n for n in self.nodes}
        for n in self.nodes:
            for a in n.aliases:
                self.by_name.setdefault(a, n)
        # untyped symbols such as _sdata/_ebss from the linker script: a pointer equal to one of
        # these is more likely the linker symbol than the object that happens to start there
        self._script_syms = {s.value for s in self.elf.symbols if s.type == 0 and s.bind == 1 and s.name and not s.name.startswith("$")}
        self._entry = self._find_entry()
        self._starts = [n.addr for n in self.nodes]
        self._start_map = {}
        for n in self.nodes:
            self._start_map.setdefault(n.addr, n)

    def _find_entry(self):
        """Start-up code addresses: the ELF entry point and, on Cortex-M, the reset vector.

        Without an ENTRY() in the linker script ld just uses the start of .text, so e_entry is
        only trusted when no vector table says otherwise."""
        arm = self.elf.machine == EM_ARM
        e = self.elf.entry & ~1 if arm else self.elf.entry
        found = set()
        if arm:
            for sec in self.elf.sections:
                if sec.flags & SHF_ALLOC and any(k in sec.name for k in ("isr_vector", "vectors", "vector_table")) and sec.size >= 8:
                    v = self.elf.word(sec.addr + 4, 4)
                    if v:
                        found.add(v & ~1)
        if not found or e in found:
            found.add(e)
        return found

    def node_at(self, addr):
        """Node whose [addr, addr+size) contains addr."""
        i = bisect.bisect_right(self._starts, addr) - 1
        while i >= 0:
            n = self.nodes[i]
            if n.addr <= addr < n.addr + n.size:
                return n
            if n.addr + 0x10000 < addr:
                break
            i -= 1
        return None

    def _add(self, src, dst, site):
        if src is None or dst is None or src is dst:
            return
        if dst.id not in self.edges[src.id]:
            self.edges[src.id].add(dst.id)
            self.edge_sites[(src.id, dst.id)] = site

    # ---- edges from machine code ---------------------------------------------
    def _mapping(self):
        """ARM mapping symbols ($t, $a, $d) sorted by address: tells code from literal data."""
        m = []
        for s in self.elf.symbols:
            if s.name[:2] in ("$t", "$a", "$d") and (len(s.name) == 2 or s.name[2] == "."):
                m.append((s.value, s.name[1]))
        m.sort()
        return m

    def _edges_from_code(self):
        elf = self.elf
        arm = elf.machine == EM_ARM
        mapping = self._mapping() if arm else []
        maddrs = [a for a, _ in mapping]
        wsize = elf.bits // 8
        wfmt = elf.endian + ("I" if wsize == 4 else "Q")
        for n in self.nodes:
            sec = elf.sections[[s.name for s in elf.sections].index(n.section)] if False else None
        sec_by_name = {s.name: s for s in elf.sections}
        for n in self.nodes:
            sec = sec_by_name[n.section]
            if sec.type == SHT_NOBITS:
                continue
            blob = elf.data[sec.offset + n.addr - sec.addr: sec.offset + n.addr - sec.addr + n.size]
            # split the node into code / data runs
            runs = []
            if arm and n.kind == "func" and mapping:
                i = bisect.bisect_right(maddrs, n.addr) - 1
                state = mapping[i][1] if i >= 0 else "t"
                pos = n.addr
                j = i + 1
                while pos < n.addr + n.size:
                    nxt = maddrs[j] if j < len(maddrs) else n.addr + n.size
                    end = min(max(nxt, pos), n.addr + n.size)
                    if end > pos:
                        runs.append((pos, end, state))
                    if j < len(maddrs) and maddrs[j] < n.addr + n.size:
                        state = mapping[j][1]
                        pos = max(pos, maddrs[j])
                        j += 1
                    else:
                        break
            elif arm and n.kind == "func":
                runs = [(n.addr, n.addr + n.size, "t")]
            elif n.kind == "object":
                runs = [(n.addr, n.addr + n.size, "d")]
            else:
                runs = [(n.addr, n.addr + n.size, "?")]
            for start, end, kind in runs:
                if kind == "t":
                    self._thumb(n, blob, start - n.addr, end - n.addr, n.addr)
                elif kind == "a":
                    self._arm32(n, blob, start - n.addr, end - n.addr, n.addr)
                if kind in ("d", "?") or (kind == "t" and not mapping):
                    # pointer-sized aligned words that point at a node start (thumb bit allowed)
                    a = (start + wsize - 1) & ~(wsize - 1)
                    while a + wsize <= end:
                        v = struct.unpack_from(wfmt, blob, a - n.addr)[0]
                        t = self._ptr_target(v, n)
                        if t is not None:
                            self._add(n, t, a)
                        a += wsize

    def _thumb(self, n, blob, lo, hi, base):
        i = lo
        while i + 2 <= hi:
            hw1 = blob[i] | blob[i + 1] << 8
            if (hw1 >> 11) in (0b11101, 0b11110, 0b11111) and i + 4 <= hi:
                hw2 = blob[i + 2] | blob[i + 3] << 8
                pc = base + i
                if (hw1 & 0xF800) == 0xF000:
                    s = (hw1 >> 10) & 1
                    j1, j2 = (hw2 >> 13) & 1, (hw2 >> 11) & 1
                    op = hw2 & 0xD000
                    tgt = None
                    if op in (0xD000, 0xC000, 0x9000):    # BL, BLX, B.W (T4)
                        i1, i2 = 1 - (j1 ^ s), 1 - (j2 ^ s)
                        imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
                        if s:
                            imm -= 1 << 25
                        tgt = ((pc + 4) & ~3) + imm if op == 0xC000 else pc + 4 + imm
                    elif op == 0x8000 and ((hw1 >> 6) & 0xF) < 14:  # B<cond>.W (T3)
                        imm = (s << 20) | (j2 << 19) | (j1 << 18) | (((hw1 >> 0) & 0x3F) << 12) | ((hw2 & 0x7FF) << 1)
                        if s:
                            imm -= 1 << 21
                        tgt = pc + 4 + imm
                    if tgt is not None:
                        t = self._start_map.get(tgt)
                        if t is not None and t is not n:
                            self._add(n, t, pc)
                i += 4
                continue
            pc = base + i
            tgt = None
            if (hw1 & 0xF800) == 0xE000:            # B (T2)
                imm = (hw1 & 0x7FF) << 1
                tgt = pc + 4 + (imm - (1 << 12) if imm & 0x800 else imm)
            elif (hw1 & 0xF000) == 0xD000 and ((hw1 >> 8) & 0xF) < 14:  # B<cond> (T1)
                imm = (hw1 & 0xFF) << 1
                tgt = pc + 4 + (imm - (1 << 9) if imm & 0x100 else imm)
            elif (hw1 & 0xF800) == 0x4800:          # LDR rX, [pc, #imm] -> literal word
                lit = ((pc + 4) & ~3) + ((hw1 & 0xFF) << 2)
                self._literal(n, lit, pc)
            if tgt is not None and not (n.addr <= tgt < n.addr + n.size):
                t = self._start_map.get(tgt)
                if t is not None:
                    self._add(n, t, pc)
            i += 2
        # 32-bit LDR.W literal (rare in Thumb-2 -Os code) is covered by the $d word scan

    def _literal(self, n, lit, site):
        v = self.elf.word(lit, 4)
        if v is None:
            return
        t = self._ptr_target(v, n)
        if t is not None:
            self._add(n, t, site)

    def _ptr_target(self, v, src=None):
        """Node a pointer value refers to: a function start (Thumb bit allowed) or anywhere inside a data object."""
        arm = self.elf.machine == EM_ARM
        t = self._start_map.get(v & ~1 if arm else v)
        if src is not None and src.addr in self._entry and v in self._script_syms:
            return None   # startup code reading _sdata/_sbss/_ebss, not the object that starts there
        if t is not None and (v == t.addr or (arm and t.kind == "func" and v == t.addr | 1)):
            return t
        t = self.node_at(v)
        if t is not None and t.kind == "object":
            return t
        return None

    def _arm32(self, n, blob, lo, hi, base):
        i = lo & ~3
        while i + 4 <= hi:
            w = struct.unpack_from("<I", blob, i)[0]
            if (w >> 25) & 7 == 0b101:              # B / BL / BLX(imm)
                imm = (w & 0xFFFFFF) << 2
                if imm & (1 << 25):
                    imm -= 1 << 26
                tgt = base + i + 8 + imm
                t = self._start_map.get(tgt)
                if t is not None and t is not n:
                    self._add(n, t, base + i)
            i += 4

    # ---- edges from relocations ---------------------------------------------
    def _edges_from_relocs(self):
        syms = self.elf.symbols
        count = 0
        for r in self.elf.relocations():
            src = self.node_at(r.offset)
            if src is None or r.sym >= len(syms):
                continue
            s = syms[r.sym]
            if s.type == 0 and s.name and src.addr in self._entry:
                continue  # startup code and linker-script symbols such as _sdata
            if self.elf.machine == EM_ARM and r.type == 2 and r.addend is None:
                tgt = self._reloc_target_from_bytes(r)   # R_ARM_ABS32: the word holds symbol + addend
            elif s.type == STT_SECTION or not s.name:
                tgt = self._reloc_target_from_bytes(r)
            else:
                v = s.value & ~1 if self.elf.machine == EM_ARM and s.type == STT_FUNC else s.value
                tgt = self.node_at(v + (r.addend or 0)) if r.addend else self.node_at(v)
            if tgt is not None and tgt is not src:
                count += 1
                self._add(src, tgt, r.offset)
        return count

    def _reloc_target_from_bytes(self, r):
        # section-relative relocation: the final word already holds the resolved address
        if r.type in (2,) or self.elf.machine != EM_ARM:  # R_ARM_ABS32
            v = self.elf.word(r.offset, 4)
            if v is None:
                return None
            t = self.node_at(v)
            if t is None or (t.kind == "func" and v & 1 and t.addr == v):
                t = self.node_at(v & ~1)
            return t
        return None

    # ---- edges from a GNU ld map file ------------------------------------------
    def _edges_from_map(self, path):
        """Symbols that share one input section are linked together: tie them to each other."""
        insecs = parse_map(path)
        links = 0
        ties = []
        for addr, size, origin in insecs:
            members = []
            i = bisect.bisect_left(self._starts, addr)
            while i < len(self.nodes) and self.nodes[i].addr < addr + size:
                members.append(self.nodes[i])
                i += 1
            for m in members:
                m.origin = origin
            ties.append(members)
        indeg = defaultdict(int)
        for u, vs in self.edges.items():
            for v in vs:
                indeg[v] += 1
        for members in ties:
            # members nothing points at were linked only because a sibling in the same input section was
            used = [m for m in members if indeg[m.id]]
            for m in members:
                if not indeg[m.id] and used and not any(k in m.section for k in ROOT_SECTIONS):
                    for u in used:
                        if u is not m:
                            self._add(u, m, u.addr)
                            self.edge_kind[(u.id, m.id)] = "section"
                            links += 1
        return links

    # ---- roots and dominators -----------------------------------------------
    def _roots(self):
        roots = set()
        for e in self._entry:
            entry = self.node_at(e)
            if entry:
                roots.add(entry.id)
        indeg = defaultdict(int)
        for s, ds in self.edges.items():
            for d in ds:
                indeg[d] += 1
        for n in self.nodes:
            if any(k in n.section for k in ROOT_SECTIONS) or indeg[n.id] == 0:
                roots.add(n.id)
        return roots

    def reachable(self):
        seen = set(self.roots)
        stack = list(self.roots)
        while stack:
            u = stack.pop()
            for v in self.edges.get(u, ()):
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        return seen

    def dominators(self):
        """idom per node id (Cooper, Harvey, Kennedy). -1 is the virtual root above all roots."""
        R = -1
        succ = {R: sorted(self.roots)}
        for u, vs in self.edges.items():
            succ[u] = sorted(vs)
        order, seen = [], {R}
        stack = [(R, iter(succ[R]))]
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
        preds = defaultdict(list)
        for u in rpo:
            for v in succ.get(u, ()):
                preds[v].append(u)
        idom = {R: R}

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
                for p in preds[u]:
                    if p in idom:
                        new = p if new is None else meet(p, new)
                if idom.get(u) != new:
                    idom[u] = new
                    changed = True
        return idom

    def retained(self, idom=None):
        idom = idom or self.dominators()
        kids = defaultdict(list)
        for u, d in idom.items():
            if u != -1:
                kids[d].append(u)
        size = {}

        def total(u):
            stack, post = [u], []
            while stack:
                x = stack.pop()
                post.append(x)
                stack.extend(kids[x])
            for x in reversed(post):
                size[x] = (self.nodes[x].size if x >= 0 else 0) + sum(size[k] for k in kids[x])
            return size[u]

        total(-1)
        return size, kids

    def path_to(self, target_id):
        """Shortest reference chain from any root to target (BFS)."""
        prev = {r: None for r in self.roots}
        q = sorted(self.roots)
        qi = 0
        while qi < len(q):
            u = q[qi]
            qi += 1
            if u == target_id:
                break
            for v in sorted(self.edges.get(u, ())):
                if v not in prev:
                    prev[v] = u
                    q.append(v)
        if target_id not in prev:
            return None
        path = []
        u = target_id
        while u is not None:
            path.append(u)
            u = prev[u]
        return path[::-1]


_MAP_FULL = re.compile(r"^ (\S+)\s+0x([0-9a-fA-F]+)\s+0x([0-9a-fA-F]+)\s+(\S.*)$")
_MAP_CONT = re.compile(r"^\s+0x([0-9a-fA-F]+)\s+0x([0-9a-fA-F]+)\s+(\S.*)$")
_MAP_NAME = re.compile(r"^ (\.\S+)\s*$")


def parse_map(path):
    """Input sections (addr, size, origin) from a GNU ld -Map file, memory map part only."""
    out = []
    started = False
    pending = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            if not started:
                started = line.startswith("Linker script and memory map")
                continue
            m = _MAP_FULL.match(line)
            if m and m.group(1).startswith("."):
                addr, size, origin = int(m.group(2), 16), int(m.group(3), 16), m.group(4).strip()
                pending = None
            else:
                m2 = _MAP_CONT.match(line) if pending else None
                if m2:
                    addr, size, origin = int(m2.group(1), 16), int(m2.group(2), 16), m2.group(3).strip()
                    pending = None
                else:
                    pending = _MAP_NAME.match(line)
                    continue
            if size and addr and not origin.startswith("load address"):
                out.append((addr, size, _short_origin(origin)))
    return out


def _short_origin(o):
    m = re.search(r"([^/\\]+\.a)\(([^)]+)\)", o)
    if m:
        return f"{m.group(1)}({m.group(2)})"
    return o.replace("\\", "/").rsplit("/", 1)[-1]
