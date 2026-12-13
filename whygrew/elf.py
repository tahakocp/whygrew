"""Just enough ELF reading for symbols, sections and relocations (stdlib only)."""
import struct

SHT_SYMTAB, SHT_RELA, SHT_REL, SHT_NOBITS = 2, 4, 9, 8
SHF_ALLOC, SHF_EXECINSTR = 0x2, 0x4
STT_OBJECT, STT_FUNC, STT_SECTION = 1, 2, 3
EM_ARM, EM_RISCV = 40, 243


class Section:
    __slots__ = ("index", "name", "type", "flags", "addr", "offset", "size", "link", "info", "entsize")


class Symbol:
    __slots__ = ("name", "value", "size", "type", "bind", "shndx")

    def __repr__(self):
        return f"Symbol({self.name!r}, {self.value:#x}, {self.size})"


class Reloc:
    __slots__ = ("offset", "type", "sym", "addend", "section")


class ELF:
    def __init__(self, data: bytes, path: str = "<bytes>"):
        if data[:4] != b"\x7fELF":
            raise ValueError(f"{path}: not an ELF file")
        self.path = path
        self.data = data
        self.bits = 64 if data[4] == 2 else 32
        self.endian = "<" if data[5] == 1 else ">"
        e = self.endian
        if self.bits == 32:
            (self.type, self.machine, _, self.entry, _, shoff, self.flags, _, _, _, shentsize, shnum, shstrndx) = \
                struct.unpack_from(e + "HHIIIIIHHHHHH", data, 16)
        else:
            (self.type, self.machine, _, self.entry, _, shoff, self.flags, _, _, _, shentsize, shnum, shstrndx) = \
                struct.unpack_from(e + "HHIQQQIHHHHHH", data, 16)
        self.sections = []
        for i in range(shnum):
            o = shoff + i * shentsize
            s = Section()
            s.index = i
            if self.bits == 32:
                (s.name, s.type, s.flags, s.addr, s.offset, s.size, s.link, s.info, _, s.entsize) = \
                    struct.unpack_from(e + "IIIIIIIIII", data, o)
            else:
                (s.name, s.type, s.flags, s.addr, s.offset, s.size, s.link, s.info, _, s.entsize) = \
                    struct.unpack_from(e + "IIQQQQIIQQ", data, o)
            self.sections.append(s)
        if self.sections:
            names = self.sections[shstrndx]
            for s in self.sections:
                s.name = self._str(names, s.name)
        self.symbols = self._symbols()

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls(f.read(), path)

    def _str(self, sec, off):
        start = sec.offset + off
        end = self.data.index(b"\0", start)
        return self.data[start:end].decode("utf-8", "replace")

    def section_bytes(self, sec):
        if sec.type == SHT_NOBITS:
            return b""
        return self.data[sec.offset:sec.offset + sec.size]

    def _symbols(self):
        out = []
        for sec in self.sections:
            if sec.type != SHT_SYMTAB:
                continue
            strtab = self.sections[sec.link]
            ent = 16 if self.bits == 32 else 24
            for i in range(sec.size // ent):
                o = sec.offset + i * ent
                if self.bits == 32:
                    name, value, size, info, _, shndx = struct.unpack_from(self.endian + "IIIBBH", self.data, o)
                else:
                    name, info, _, shndx, value, size = struct.unpack_from(self.endian + "IBBHQQ", self.data, o)
                s = Symbol()
                s.name = self._str(strtab, name)
                s.value, s.size, s.type, s.bind, s.shndx = value, size, info & 15, info >> 4, shndx
                out.append(s)
        return out

    def relocations(self):
        """Yield Reloc for every SHT_REL/SHT_RELA section that targets an allocated section."""
        for sec in self.sections:
            if sec.type not in (SHT_REL, SHT_RELA) or sec.info >= len(self.sections):
                continue
            target = self.sections[sec.info]
            if not target.flags & SHF_ALLOC:
                continue
            rela = sec.type == SHT_RELA
            if self.bits == 32:
                fmt, ent = (self.endian + ("IIi" if rela else "II")), (12 if rela else 8)
            else:
                fmt, ent = (self.endian + ("QQq" if rela else "QQ")), (24 if rela else 16)
            for i in range(sec.size // ent):
                v = struct.unpack_from(fmt, self.data, sec.offset + i * ent)
                r = Reloc()
                r.offset = v[0]
                if self.bits == 32:
                    r.sym, r.type = v[1] >> 8, v[1] & 0xFF
                else:
                    r.sym, r.type = v[1] >> 32, v[1] & 0xFFFFFFFF
                r.addend = v[2] if rela else None
                r.section = target
                yield r

    def word(self, addr, size=None):
        """Read a pointer-sized word at a virtual address, or None if it is not file-backed."""
        size = size or self.bits // 8
        for s in self.sections:
            if s.flags & SHF_ALLOC and s.type != SHT_NOBITS and s.addr <= addr and addr + size <= s.addr + s.size:
                fmt = self.endian + ("I" if size == 4 else "Q")
                return struct.unpack_from(fmt, self.data, s.offset + addr - s.addr)[0]
        return None
