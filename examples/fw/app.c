#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define UART_DR (*(volatile uint32_t *)0x4000C000u)
static volatile uint32_t ticks;
void SysTick_Handler(void) { ticks++; }
static void uart_puts(const char *s) { while (*s) UART_DR = (uint32_t)*s++; }
static int32_t read_temp_milli(void) { return 21500 + (int32_t)(ticks & 255u); }
static uint8_t crc8(const uint8_t *p, size_t n) {
  uint8_t c = 0; while (n--) { c ^= *p++; for (int i = 0; i < 8; i++) c = (c & 0x80) ? (uint8_t)((c << 1) ^ 7) : (uint8_t)(c << 1); }
  return c;
}
static void report(void) {
  char line[48];
  int32_t t = read_temp_milli();
#if defined(V2)
  /* v2: someone switched to floating point formatting */
  snprintf(line, sizeof line, "T=%.2f C", (double)t / 1000.0);
#else
  int32_t w = t / 1000, f = (t % 1000) / 10;
  char *p = line; const char *pre = "T="; while (*pre) *p++ = *pre++;
  char tmp[12]; int k = 0; do { tmp[k++] = (char)('0' + w % 10); w /= 10; } while (w);
  while (k) *p++ = tmp[--k];
  *p++ = '.'; *p++ = (char)('0' + f / 10); *p++ = (char)('0' + f % 10);
  memcpy(p, " C", 3);
#endif
  uint8_t c = crc8((const uint8_t *)line, strlen(line));
  uart_puts(line);
  UART_DR = c;
}
int main(void) {
  for (;;) { if ((ticks & 1023u) == 0) report(); }
}
