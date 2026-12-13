# whygrew

A pull request makes your firmware 15 KB bigger. A size diff gives you 123 lines of
`_dtoa_r`, `__aeabi_dsub`, `_printf_float`, `__sfvwrite_r` ... and you still have to work out
which line of *your* code dragged them in.

whygrew answers that question directly. It reads the two ELF files, rebuilds the reference
graph between every function and object in each image, and charges every new byte to the
existing symbol whose new reference is the only way to reach it:

```
$ whygrew diff v1.elf v2.elf --old-map v1.map --new-map v2.map
flash 600 -> 16,172 B (+15,572 B), ram 68 -> 860 B (+792 B)

Who pulled the new bytes in:
  +16,181 B  main  ->  __aeabi_ddiv, __floatsidf, snprintf  (122 symbols)
      Reset_Handler -> main

New symbols in groups (first new symbol on the way in):
  +15,421 B  snprintf  (117 symbols)
      pulled in by: Reset_Handler -> main -> snprintf
          3,004  _dtoa_r  [libg_nano.a(libc_a-dtoa.o)]
          1,108  _printf_float  [libg_nano.a(libc_a-nano-vfprintf_float.o)]
            634  __aeabi_dsub  [libgcc.a(_arm_addsubdf3.o)]
          ...
  +464 B  __aeabi_ddiv  (1 symbol)
      pulled in by: Reset_Handler -> main -> __aeabi_ddiv
      also via:     snprintf
```

The change in that example is one line in [`examples/fw/app.c`](examples/fw/app.c): a
hand-rolled integer formatter replaced by `snprintf(line, sizeof line, "T=%.2f C", t / 1000.0)`
on newlib-nano with `-u _printf_float`. One row instead of 123.

No build changes are needed. The graph comes from the machine code itself (ARM / Thumb-2
branch decoding and literal pools, guided by the `$t`/`$d` mapping symbols the toolchain already
writes). If you also link with `-Wl,--emit-relocs`, whygrew uses the relocations too, which
works for any architecture.

## Install

Python 3.11 or newer, standard library only.

```sh
pip install git+https://github.com/tahakocp/whygrew
# or, without installing
git clone https://github.com/tahakocp/whygrew && cd whygrew && python3 -m whygrew --help
```

## Commands

```sh
whygrew diff old.elf new.elf [--old-map old.map --new-map new.map] [--budget whygrew.toml] [--format text|md|json]
whygrew why  app.elf malloc _dtoa_r      # shortest reference chain from reset/vectors to a symbol
whygrew top  app.elf -n 20               # retained size: what would disappear together with a symbol
```

`why` is the one I use most:

```
$ whygrew why v2.elf malloc
malloc: Reset_Handler -> main -> snprintf -> _svfprintf_r -> _printf_float -> __cvt -> _dtoa_r -> malloc
```

The map file is optional. When given, whygrew also knows which object or archive member each
symbol came from, and ties together symbols that were linked only because they share an input
section with something that is referenced (libgcc's soft-float routines are one assembly file,
for example). Without it those show up as "no reference found".

## Budgets and CI

```toml
# whygrew.toml
[limits]
flash = "64K"
ram = "16K"
[growth]
total = "2K"      # what one pull request may add
cluster = "1K"    # one group of new symbols
[deny]
symbols = ["malloc", "_dtoa_r", "_printf_float"]
```

A failing rule exits with status 1 and says why, including the chain for denied symbols:

```
- deny: malloc is linked: Reset_Handler -> main -> snprintf -> _svfprintf_r -> _printf_float -> __cvt -> _dtoa_r -> malloc
```

As a GitHub Action (writes the Markdown report to the job summary; post it as a PR comment
with `gh pr comment --body-file whygrew.md` if you want):

```yaml
- uses: tahakocp/whygrew@v0.1.0
  with:
    old: base/build/app.elf
    new: build/app.elf
    new-map: build/app.map
    budget: whygrew.toml
```

## How it works

1. **Nodes**: every `FUNC`/`OBJECT` symbol with a size in an allocated section. Aliases at
   the same address are merged.
2. **Edges** from the code: Thumb `BL`, `BLX`, `B.W`, `B<cond>.W`, short branches that leave the
   function (tail calls), `LDR rX, [pc, #imm]` literals, and pointer-sized words in `$d` data
   (literal pools, vector tables, function-pointer tables, `const` structs pointing at other
   objects). Pointers into the middle of a data object count as a reference to that object.
   With `--emit-relocs`, relocation entries are added on top.
3. **Roots**: the reset vector and the ELF entry point, anything in `.isr_vector` /
   `.init_array` style sections, and any symbol nothing points at (reported as such).
4. **Dominators** (Cooper-Harvey-Kennedy). A new symbol belongs to the group of the first
   new symbol that dominates it. For the "who pulled it in" table, whygrew builds a second
   graph out of only the new symbols plus one entry node per existing symbol that references
   them; what an entry node dominates is there only because that existing symbol now points
   at it. Bytes reachable from several existing symbols are shown as shared, not guessed.

## Measured

All numbers are in [`docs/bench.json`](docs/bench.json) and the CI job `firmware` reproduces
them with Ubuntu's own `arm-none-eabi-gcc` on every push.

**Is the graph right?** Same image, linked once more with `--emit-relocs`, then the
code-derived graph compared with the relocation graph:

| image | symbols | edges from code | edges from relocations | missed | extra |
|---|---:|---:|---:|---:|---:|
| example v1 | 7 | 7 | 7 | 0 | 0 |
| example v2 (newlib-nano printf float) | 129 | 222 | 220 | 0 | 2 |
| MicroPython bare-arm | 784 | 2,316 | 2,316 | 0 | 0 |
| MicroPython bare-arm + `MICROPY_PY_STRUCT` | 806 | 2,386 | 2,386 | 0 | 0 |
| MicroPython bare-arm + sets | 847 | 2,499 | 2,499 | 0 | 0 |

(xPack `arm-none-eabi-gcc` 15.2.1.) The two extras: `__aeabi_cdrcmple` branching into `__cmpdf2` inside libgcc's assembly (a real
reference the assembler resolved, so there is no relocation for it), and one 8-byte constant in
`__mprec_tens` whose bit pattern happens to equal the address of `_impure_ptr` (a false edge).
CI rebuilds the example with Ubuntu's `arm-none-eabi-gcc` 14.2.1 and its newlib: 257 relocation
edges, 0 missed, 8 extra. Six of those eight are calls to `static` functions in the same input
section (`_dtoa_r` -> `quorem`, `_malloc_r` -> `sbrk_aligned`, ...), which the assembler resolves
without leaving a relocation, so they are real; the other two are the same as above.
MicroPython gives 2,316 / 2,386 / 2,499 shared edges and nothing missed or extra with both
toolchains. Building the graph for MicroPython takes about 37 ms.

**Is the output shorter?** Rows a symbol-by-symbol diff has to show (new + grown + shrunk +
removed symbols) vs rows in whygrew's "who pulled it in" table, MicroPython at
[52a96d35](https://github.com/micropython/micropython/tree/52a96d352d6e8ff8a50bca72203e54b404bf6bbe/ports/bare-arm):

| change | flash | symbol diff rows | whygrew rows | first row |
|---|---:|---:|---:|---|
| example: `snprintf("%.2f")` | +15,572 B | 123 | 1 | `main` -> `snprintf`, `__aeabi_ddiv`, `__floatsidf`: 100% |
| MicroPython: `MICROPY_PY_STRUCT 1` | +1,632 B | 26 | 1 | `mp_module_get_builtin` -> `mp_builtin_extensible_module_map`: 100% |
| MicroPython: builtin `set`/`frozenset` | +2,972 B | 72 | 2 | `mp_execute_bytecode` + builtins table -> `mp_type_set` ...: 98.6% |

A full diff of two MicroPython images takes about 0.1 s.

Run it yourself: `./scripts/bench_micropython.sh` (needs `arm-none-eabi-gcc` and git, about
15 s on 8 cores).

## How this differs from what exists

| project | what it does | what whygrew adds |
|---|---|---|
| [google/bloaty](https://github.com/google/bloaty) | size profiler, symbol/section/compile-unit diffs for any binary | the reason a symbol is there; bloaty lists the 123 rows |
| [membrowse/membrowse-action](https://github.com/membrowse/membrowse-action) | flash/RAM per region and symbols that grew, on every PR, with history | grouping by the reference that caused the growth, `why` chains, deny rules with the chain |
| [AlexEne/twiggy](https://github.com/AlexEne/twiggy) | dominators, retained size and paths, for WebAssembly | the same idea for firmware ELF, plus a diff that charges growth to a culprit |
| [HBehrens/puncover](https://github.com/HBehrens/puncover) | per-function size and stack, call graph browser, from objdump | no objdump, no web server; compares two builds |
| [jedrzejboczar/elf-size-analyze](https://github.com/jedrzejboczar/elf-size-analyze), [mysteryljn/firmware-size-watch](https://github.com/mysteryljn/firmware-size-watch), [opencircuitlabs/firmware-size-analyzer](https://github.com/opencircuitlabs/firmware-size-analyzer) | size trees, region budgets and growth limits from ELF / map / `nm` | budgets on what got *linked* (deny lists), with the chain that linked it |

I could not find a tool that explains firmware growth by reference chains; if you know one,
please open an issue and I will link it here.

## Limits

- Code scanning understands ARM and Thumb-2 only (Cortex-M, Cortex-R/A in Thumb or ARM state).
  For RISC-V, Xtensa or anything else link with `-Wl,--emit-relocs`; I checked this on one
  rv32imac newlib example (`why _dtoa_r` gives the right chain), not in CI yet.
- `MOVW`/`MOVT` address pairs are not decoded. GCC uses literal pools on Cortex-M unless you
  pass `-mslow-flash-data` / `-mpure-code`; with those, use `--emit-relocs`.
- References built at run time (a pointer computed from an integer, a table filled in RAM)
  are invisible, like they are to the linker.
- Inlined code is charged to the function it was inlined into. In the example `report()` was
  inlined into `main`, so `main` is the culprit. There is no source-line attribution yet.
- Symbols without a size (hand-written assembly with no `.size`) are not nodes. Section totals
  still come from the section headers, so the headline numbers are complete, but group sizes
  only count sized symbols.
- Local statics with the same name in different files are told apart only by order (`foo#2`).

## License

MIT
