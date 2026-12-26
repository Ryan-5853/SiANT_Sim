/* Offline integration adapter. One hex datagram per line, "-" for a drop. */
#include "command.h"
#include <stdio.h>
#include <string.h>

static uint8_t axi[262144], dtcm[98304];
static uint8_t aximap[sizeof axi / 8], dtcmmap[sizeof dtcm / 8];

static int digit(char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return 10 + c - 'a';
    if (c >= 'A' && c <= 'F')
        return 10 + c - 'A';
    return -1;
}

int main(void)
{
    struct fw_endpoint ep;
    fw_init(&ep, 0, (struct fw_pool){axi, aximap, sizeof axi},
            (struct fw_pool){dtcm, dtcmmap, sizeof dtcm});
    char line[FW_REQUEST_BYTES * 2 + 3];
    uint8_t request[FW_REQUEST_BYTES], response[FW_REPLY_BYTES];
    while (fgets(line, sizeof line, stdin)) {
        size_t len = strcspn(line, "\r\n");
        int valid = len <= 2 * FW_REQUEST_BYTES && !(len % 2);
        if (!strchr(line, '\n') && !feof(stdin)) {
            int c;
            while ((c = getchar()) != '\n' && c != EOF) {}
            valid = 0;
        }
        for (size_t i = 0; valid && i < len; i += 2) {
            int high = digit(line[i]), low = digit(line[i + 1]);
            if (high < 0 || low < 0)
                valid = 0;
            else
                request[i / 2] = (uint8_t)(high * 16 + low);
        }
        size_t n = valid ? fw_request(&ep, request, len / 2, response) : 0;
        if (!n)
            putchar('-');
        for (size_t i = 0; i < n; ++i)
            printf("%02x", response[i]);
        putchar('\n');
        fflush(stdout);
    }
    return ferror(stdin) ? 1 : 0;
}
