/* Thermal controller for the LM3S6965 (Cortex-M3): reads a TMP105 over I2C every 50 ms, switches the
 * heater off above 60 degrees, and reports on UART0. Small on purpose; it is the system under test. */
#include <stdint.h>

#define REG(address) (*(volatile uint32_t *)(address))
#define UART_DR REG(0x4000C000)
#define UART_FR REG(0x4000C018)
#define I2C_SA REG(0x40021000)
#define I2C_CS REG(0x40021004)
#define I2C_DR REG(0x40021008)
#define I2C_CR REG(0x40021020)
#define SYSTICK_CSR REG(0xE000E010)
#define SYSTICK_RVR REG(0xE000E014)
#define RCGC1 REG(0x400FE104)

#define SENSOR 0x48
#define LIMIT 600 /* tenths of a degree */
#define SAMPLE_MS 50
#define BOOTED 0xB007B007u
#ifndef TRIP_SAMPLES
#define TRIP_SAMPLES 2 /* a single wrong reading must not stop the heater */
#endif

static volatile uint32_t now_ms;
/* Not cleared at start-up, so it survives a reset but not a loss of power. */
__attribute__((section(".noinit"))) static uint32_t magic, boots;

static void put(char c)
{
    while (UART_FR & (1u << 5)) { }
    UART_DR = (uint32_t)c;
}

static void text(const char *s)
{
    while (*s) put(*s++);
}

static void number(uint32_t n)
{
    if (n >= 10) number(n / 10);
    put((char)('0' + n % 10));
}

static void tenths(int32_t t)
{
    if (t < 0) { put('-'); t = -t; }
    number((uint32_t)t / 10);
    put('.');
    number((uint32_t)t % 10);
}

static void stamp(const char *what)
{
    put('['); number(now_ms); text("] "); text(what);
}

static int i2c(uint32_t command)
{
    I2C_CS = command;
    while (I2C_CS & 1u) { }
    return (I2C_CS & 2u) ? -1 : 0;
}

/* Tenths of a degree, or -1 for a bus error. The reading is never negative here. */
static int32_t temperature(void)
{
    uint32_t high, low;
    I2C_SA = SENSOR << 1;
    I2C_DR = 0;
    if (i2c(7)) return -1;             /* START, write the register number, STOP */
    I2C_SA = (SENSOR << 1) | 1u;
    if (i2c(0xB)) return -1;           /* START, read, ACK */
    high = I2C_DR;
    if (i2c(5)) return -1;             /* read, STOP */
    low = I2C_DR;
    return (int32_t)((((high << 8 | low) >> 4) * 10) >> 4);
}

void systick(void) { now_ms++; }

int main(void)
{
    uint32_t next = 0, hot = 0, n = 0;
    int heater = 1;

    RCGC1 |= (1u << 14) | 1u; /* clocks for I2C1 and UART0 */
    I2C_CR = 0x10;
    SYSTICK_RVR = 12500 - 1; /* 12.5 MHz */
    SYSTICK_CSR = 7;
    if (magic != BOOTED) { magic = BOOTED; boots = 0; }
    boots++;
    stamp("boot count="); number(boots); text(" firmware=thermal-1.0\n");

    for (;;) {
        int32_t t;
        while ((int32_t)(now_ms - next) < 0) __asm volatile("wfi");
        next += SAMPLE_MS;
        t = temperature();
        if (t < 0) { stamp("sensor error\n"); continue; }
        hot = t > LIMIT ? hot + 1 : 0;
        if (n++ % 2 == 0 || hot) { stamp("temp c="); tenths(t); text(heater ? " heater=on\n" : " heater=off\n"); }
        if (heater && hot >= TRIP_SAMPLES) { heater = 0; stamp("heater off\n"); }
        if (!heater && t < LIMIT - 50) { heater = 1; stamp("heater on\n"); }
    }
}

extern uint32_t _stack, _data_load, _data, _data_end, _bss, _bss_end;

void start(void)
{
    uint32_t *from = &_data_load, *to = &_data;
    while (to < &_data_end) *to++ = *from++;
    for (to = &_bss; to < &_bss_end; ) *to++ = 0;
    main();
}

static void fault(void)
{
    text("cpu fault\n");
    for (;;) { }
}

__attribute__((section(".vectors"), used)) static void (*const vectors[16])(void) = {
    (void (*)(void))&_stack, start, fault, fault, fault, fault, fault, 0, 0, 0, 0, fault, fault, 0, fault, systick,
};
