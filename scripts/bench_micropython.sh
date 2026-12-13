#!/bin/sh
# Real-firmware check: MicroPython's bare-arm port (STM32F405, Cortex-M4) at a pinned commit,
# baseline plus two one-line config changes. Needs arm-none-eabi-gcc and git.
set -e
HERE=$(cd "$(dirname "$0")/.." && pwd)
WORK=${WORK:-$HERE/.bench}
REV=${MPY_REV:-52a96d352d6e8ff8a50bca72203e54b404bf6bbe}
mkdir -p "$WORK/out"
if [ ! -d "$WORK/micropython" ]; then
  git init -q "$WORK/micropython"
  git -C "$WORK/micropython" fetch -q --depth 1 https://github.com/micropython/micropython.git "$REV"
  git -C "$WORK/micropython" checkout -q FETCH_HEAD
fi
cd "$WORK/micropython/ports/bare-arm"
git checkout -q mpconfigport.h
OUT="$WORK/out"
build() {
  name=$1; shift
  make -s BUILD="build-$name" MICROPY_USE_COMPILER_PLUGIN=none -j"$(nproc)" "$@" > /dev/null
  cp "build-$name/firmware.elf" "$OUT/$name.elf"
}
variant() {
  name=$1; extra=$2
  git checkout -q mpconfigport.h
  [ -n "$extra" ] && printf '%b\n' "$extra" >> mpconfigport.h
  build "$name" LDFLAGS="-nostdlib -T stm32f405.ld --gc-sections -Map=$OUT/$name.map"
  build "$name-relocs" LDFLAGS="-nostdlib -T stm32f405.ld --gc-sections --emit-relocs"
}
variant base ""
variant struct "#define MICROPY_PY_STRUCT (1)"
variant set "#define MICROPY_PY_BUILTINS_SET (1)\n#define MICROPY_PY_BUILTINS_FROZENSET (1)"
git checkout -q mpconfigport.h
cd "$HERE"
python3 scripts/graph_check.py "$OUT/base-relocs.elf" "$OUT/struct-relocs.elf" "$OUT/set-relocs.elf"
for v in struct set; do
  echo "== base -> $v"
  python3 -m whygrew diff "$OUT/base.elf" "$OUT/$v.elf" --old-map "$OUT/base.map" --new-map "$OUT/$v.map" --top 5
done
