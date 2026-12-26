#include "mock_fabric.h"
#include <stdio.h>
#include <inttypes.h>

static int nibble(char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    return -1;
}

static size_t parse(const char *s, uint8_t *out, size_t limit)
{
    size_t len = strlen(s);
    if (len % 2 || len / 2 > limit)
        return 0;
    for (size_t j = 0; j < len; j += 2) {
        int hi = nibble(s[j]), lo = nibble(s[j + 1]);
        if (hi < 0 || lo < 0)
            return 0;
        out[j / 2] = (uint8_t)(hi * 16 + lo);
    }
    return len / 2;
}

static int decimal(const char *s, uint32_t *value)
{
    uint64_t v = 0;
    if (!s || !*s)
        return 0;
    for (; *s; ++s) {
        if (*s < '0' || *s > '9')
            return 0;
        v = 10 * v + (unsigned)(*s - '0');
        if (v > UINT32_MAX)
            return 0;
    }
    *value = (uint32_t)v;
    return 1;
}

static void hex(const uint8_t *data, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        printf("%02x", data[i]);
    putchar('\n');
}

static int auxiliary(char *line)
{
    static uint8_t scratch[DDR_BYTES];
    char *kind = strtok(line, " \t"), *p = strtok(NULL, " \t"), *q = strtok(NULL, " \t");
    uint32_t addr, n;
    if (!kind || kind[1] || !decimal(p, &addr) || !q || strtok(NULL, " \t"))
        return 0;
    if (*kind == 'W') {
        size_t len = parse(q, scratch, sizeof scratch);
        if (!len || addr >= DDR_BYTES || len > DDR_BYTES - addr)
            return 0;
        memcpy(lab_ddr + addr, scratch, len);
        memset(lab_valid + addr, 1, len);
        puts("ok");
        return 1;
    }
    if (!decimal(q, &n) || !n)
        return 0;
    const uint8_t *view = observe(*kind, addr, n);
    if (!view)
        return 0;
    hex(view, n);
    return 1;
}

int main(void)
{
    static char line[2 * DDR_BYTES + 64];
    uint8_t request[FW_REQUEST_BYTES], reply[FW_REPLY_BYTES];
    if (!lab_init())
        return 2;
    while (fgets(line, sizeof line, stdin)) {
        if (!strchr(line, '\n') && !feof(stdin)) {
            int c;
            while ((c = getchar()) != '\n' && c != EOF) {}
            puts("!");
        } else {
            line[strcspn(line, "\r\n")] = 0;
            if (line[0] == 'W' || line[0] == 'R' || line[0] == 'L') {
                if (!auxiliary(line))
                    puts("!");
            } else if (!strcmp(line, "FAULT")) {
                bus.fail_next = 1;
                puts("ok");
            } else if (!strcmp(line, "STATS")) {
                printf("%" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
                       bus.read_bytes, bus.write_bytes, bus.loads, bus.stores);
            } else {
                size_t n = parse(line, request, sizeof request);
                n = lab_frame(request, n, reply);
                if (n)
                    hex(reply, n);
                else
                    puts("-");
            }
        }
        fflush(stdout);
    }
    return ferror(stdin) ? 1 : 0;
}
