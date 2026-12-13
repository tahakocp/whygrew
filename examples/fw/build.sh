#!/bin/sh
# Builds v1 (integer formatting) and v2 (snprintf "%.2f") of the example firmware,
# each with a GNU ld map and once more with --emit-relocs (used to check the graph).
set -e
cd "$(dirname "$0")"
CC=${CC:-arm-none-eabi-gcc}
F="-mcpu=cortex-m4 -mthumb -Os -ffunction-sections -fdata-sections -g0"
L="-T link.ld -nostartfiles --specs=nano.specs --specs=nosys.specs -Wl,--gc-sections -Wl,--no-warn-rwx-segments"
ROOT=$(cd "$(dirname "$(command -v "$CC")")/.." && pwd)
for v in 1 2; do
  D=""; [ $v = 2 ] && D="-DV2 -u _printf_float"
  $CC $F $D -c startup.c -o startup.o
  $CC $F $D -c app.c -o app.o
  $CC $F startup.o app.o $L -Wl,-Map=v$v.map -o v$v.elf $D 2>/dev/null
  $CC $F startup.o app.o $L -Wl,--emit-relocs -o v$v.relocs.elf $D 2>/dev/null
  # keep the map free of local install paths
  sed -i "s#$ROOT#<toolchain>#g; s#$(pwd)/##g" v$v.map
done
rm -f startup.o app.o
