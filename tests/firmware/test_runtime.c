/* Memory/stream assertions intentionally stay enabled in Release. */
#include "stream.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "%s:%d %s\n", \
    __FILE__, __LINE__, #expr); exit(1); } } while (0)

static const uint8_t fill[52] = {
    0x53,0x41,0,1,1,0,1,0, 1,0,0,0,1,0,0,0, 0x13,0,0,0,0,0,0,1, 32,0,0,0,0xa5,0,0,0,
    0,0,0,0,0,0,0,0, 0,0,0,0,0,0,0,0, 0xc3,0xf1,0xe4,0x9f
};
static const uint8_t filled[52] = {
    0x53,0x41,0,1,0x81,0,1,0, 1,0,0,0,1,0,0,0, 0,0,0xff,0xff,1,0,0,0, 0,0,0,0,0,0,0,0,
    0,0,0,0,0,0,0,0, 0,0,0,0,0,0,0,0, 0x55,0x4b,0x9f,0x27
};

static struct fw_endpoint ep;
static uint8_t axi[256], dtcm[96], aximap[32], dtcmmap[12];
static uint8_t request[564], out[52];
static size_t length;

static void put(uint8_t *p, uint32_t n)
{
    for (int i = 0; i < 4; ++i)
        p[i] = (uint8_t)(n >> (i * 8));
}

static void frame(unsigned count, uint32_t epoch, uint32_t seq)
{
    length = 20 + 32 * count;
    memset(request, 0, length);
    memcpy(request, fill, 6);
    request[6] = (uint8_t)count;
    put(request + 8, epoch);
    put(request + 12, seq);
}

static void op(unsigned i, uint8_t code, uint32_t a0, uint32_t a1, uint32_t a2)
{
    uint8_t *p = request + 16 + i * 32;
    p[0] = code;
    put(p + 4, a0);
    put(p + 8, a1);
    put(p + 12, a2);
}

static void crc(void) { put(request + length - 4, fw_crc32(request, length - 4)); }

static void expect(unsigned status)
{
    crc();
    CHECK(fw_request(&ep, request, length, out) == 52);
    CHECK(out[16] == status);
    CHECK(out[4] == (status ? 0xff : 0x81));
}

static void reset(uint32_t epoch)
{
    frame(1, epoch, 0);
    op(0, 2, 0, 0, 0);
    expect(0);
    CHECK(ep.state == FW_READY && ep.next_seq == 1 && ep.executions == 0);
}

static void vectors(void)
{
    CHECK(fw_crc32((const uint8_t *)"123456789", 9) == 0xcbf43926);
    frame(1, 0, 0);
    op(0, 3, 0, 0, 0);
    expect(0);
    CHECK(out[28] == 0 && out[36] == 0 && out[41] == 1 && out[44] == 96);
    reset(1);
    memcpy(request, fill, 52);
    request[28] ^= 1;
    CHECK(!fw_request(&ep, request, 52, out) && ep.next_seq == 1 && !aximap[0]);
    CHECK(fw_request(&ep, fill, 52, out) == 52 && !memcmp(out, filled, 52));
    CHECK(ep.executions == 1);
    for (unsigned i = 0; i < 32; ++i)
        CHECK(axi[i] == 0xa5);
    frame(1, 0, 0);
    op(0, 3, 0, 0, 0);
    expect(0);
    CHECK(out[36] == 2);
    CHECK(fw_request(&ep, fill, 52, out) == 52 && !memcmp(out, filled, 52));
    CHECK(ep.executions == 1);
    memcpy(request, fill, 52);
    request[28] ^= 1;
    expect(3);
    CHECK(ep.next_seq == 2 && ep.executions == 1);
}

static void memory(void)
{
    const uint32_t a = 0x01000000, d = 0x02000000;
    frame(3, 1, 2);
    op(0, 0x13, a + 32, 1, 42);
    op(1, 0x12, d + 63, a, 33);
    op(2, 0x12, a + 223, d + 63, 33);
    expect(0);
    CHECK(!memcmp(axi + 223, axi, 33) && !memcmp(dtcm + 63, axi, 33));
    CHECK(axi[255] == 42 && ep.executions == 4);
    frame(2, 1, 3);
    op(0, 0x13, a, 8, 0);
    op(1, 0x12, d, a, 34);
    expect(10);
    CHECK(out[18] == 1 && out[20] == 0 && out[24] == 33);
    CHECK(axi[0] == 0xa5 && dtcmmap[0] == 0 && ep.executions == 4);
    expect(10);
    CHECK(ep.next_seq == 4);
    frame(1, 1, 4);
    op(0, 0x12, a + 8, a, 16);
    expect(10);
    CHECK(out[24] == 8);
    frame(1, 1, 5);
    op(0, 0x13, a, UINT32_MAX, 0);
    expect(8);
    frame(1, 1, 6);
    op(0, 0x13, a, 1, 256);
    expect(7);
    frame(1, 1, 7);
    op(0, 0x12, d, a + 255, 2);
    expect(8);
    frame(2, 1, 8);
    op(0, 0x13, a, 1, 255);
    request[16 + 32 + 5] = 1;
    expect(6);
    CHECK(out[24] == 4 && axi[0] == 0xa5);
    reset(2);
    frame(1, 2, 1);
    op(0, 0x12, d, a, 1);
    expect(10);
    CHECK(!aximap[0] && !dtcmmap[11] && ep.executions == 0);
}

static void control(void)
{
    frame(0, 2, 2);
    expect(2);
    frame(17, 2, 2);
    crc();
    CHECK(fw_request(&ep, request, length, out) == 0);
    frame(16, 2, 2);
    request[3] = 2;
    expect(1);
    request[3] = 1;
    request[5] = 1;
    expect(2);
    request[5] = 0;
    op(15, 1, 0, 0, 0);
    expect(0);
    CHECK(ep.executions == 16 && ep.state == FW_HALTED && out[20] == 16);
    frame(1, 2, 3);
    expect(4);
    frame(1, 2, 4);
    op(0, 3, 0, 0, 0);
    expect(0);
    CHECK(out[28] == FW_HALTED && out[36] == 5);
    frame(1, 3, 0);
    op(0, 2, 1, 0, 0);
    expect(6);
    CHECK(ep.epoch == 2);
    reset(3);
    frame(1, 3, 1);
    op(0, 0x10, 0, 0, 0);
    expect(5);
    frame(2, 3, 2);
    op(0, 1, 0, 0, 0);
    expect(4);
    CHECK(ep.state == FW_READY && ep.next_seq == 3);
    ep.next_seq = UINT32_MAX;
    frame(1, 3, UINT32_MAX);
    expect(3);
    reset(UINT32_MAX);
    frame(1, 1, 0);
    op(0, 2, 0, 0, 0);
    expect(3);
}

static void unsupported_operations(void)
{
    /* Command firmware must reject event, DMA, math and Fabric opcodes before
     * inspecting their operand formats. Only the failed sequence is consumed. */
    static const uint8_t unsupported[] = {
        0x04, 0x05, 0x10, 0x11, 0x14, 0x15,
        0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27,
        0x28, 0x29, 0x2a, 0x2b, 0x2c, 0x2d, 0x2e,
        0x80, 0x81, 0x82, 0x83, 0xff
    };
    fw_init(&ep, 0, (struct fw_pool){axi, aximap, sizeof axi},
            (struct fw_pool){dtcm, dtcmmap, sizeof dtcm});
    reset(9);
    frame(1, 9, 1);
    op(0, 0x13, 0x01000000, 32, 0xa5);
    expect(0);
    uint8_t a[sizeof axi], d[sizeof dtcm], am[sizeof aximap], dm[sizeof dtcmmap], saved[52];
    memcpy(a, axi, sizeof a);
    memcpy(d, dtcm, sizeof d);
    memcpy(am, aximap, sizeof am);
    memcpy(dm, dtcmmap, sizeof dm);
    for (unsigned i = 0; i < sizeof unsupported; ++i) {
        uint8_t code = unsupported[i];
        frame(3, 9, i + 2);
        op(0, 0x13, 0x02000000, 32, 0x77);
        op(1, code, 0, 0, 0);
        uint8_t *record = request + 48;
        if (code == 0x04 || code == 0x05)
            put(record + 4, 1); /* local event 1 */
        if (code == 0x10 || code == 0x11 || code == 0x14 || code == 0x15) {
            op(1, code, 0x01000000, 0, 1);
            put(record + 16, 32);
            if (code == 0x14 || code == 0x15)
                put(record + 20, 1);
        }
        if (code >= 0x20 && code <= 0x2e)
            record[1] = 1;
        if (code == 0x20 || code == 0x21) {
            op(1, code, 0x01000040, 0x01000000, 0x02000000);
            put(record + 16, code == 0x20 ? 3 : 2);
            if (code == 0x21) {
                record[1] = 2; /* GEMV.I8 2 x 3 with I32 destination */
                put(record + 20, 3);
            }
        }
        op(2, 1, 0, 0, 0);
        expect(5);
        CHECK(out[18] == 1 && out[19] == 0 && out[20] == 0 && out[24] == code);
        memcpy(saved, out, sizeof saved);
        expect(5);
        CHECK(!memcmp(saved, out, sizeof saved));
        CHECK(ep.state == FW_READY && ep.next_seq == i + 3 && ep.executions == 1);
        CHECK(!memcmp(a, axi, sizeof a) && !memcmp(d, dtcm, sizeof d));
        CHECK(!memcmp(am, aximap, sizeof am) && !memcmp(dm, dtcmmap, sizeof dm));
    }
    /* ISA 7.2 exact P2 MCU batch. A command profile does not enter DMA. */
    frame(4, 9, ep.next_seq);
    op(0, 0x14, 0x01000000, 0, 1);
    put(request + 16 + 16, 24);
    put(request + 16 + 20, 1);
    op(1, 0x10, 0x01020000, 1, 1);
    put(request + 48 + 16, 12);
    op(2, 0x04, 1, 0, 0);
    op(3, 0x21, 0x01028000, 0x01000000, 0x01020000);
    request[112 + 1] = 1;
    put(request + 112 + 16, 2);
    put(request + 112 + 20, 3);
    expect(5);
    CHECK(out[18] == 0 && out[20] == 0 && out[24] == 0x14);
    CHECK(!memcmp(a, axi, sizeof a) && !memcmp(d, dtcm, sizeof d));
    CHECK(!memcmp(am, aximap, sizeof am) && !memcmp(dm, dtcmmap, sizeof dm));
    CHECK(ep.executions == 1 && ep.state == FW_READY);
    frame(1, 9, ep.next_seq);
    op(0, 0x12, 0x02000000, 0x01000000, 32);
    expect(0);
    CHECK(!memcmp(axi, dtcm, 32) && ep.executions == 2);
}

static unsigned feed(struct fw_stream *s, const uint8_t *p, size_t size, uint32_t now)
{
    unsigned replies = 0;
    while (size--) {
        fw_stream_push(s, *p++, now);
        while (fw_stream_take(s, &ep, now, 20, out))
            ++replies;
    }
    return replies;
}

static void stream(void)
{
    struct fw_stream s = {0};
    frame(1, 0, 0);
    op(0, 3, 0, 0, 0);
    crc();
    const uint8_t noise[] = { 4, 0x53, 0x41, 0, 1, 1, 0, 17, 0, 0x53 };
    CHECK(!feed(&s, noise, sizeof noise, 0));
    CHECK(!feed(&s, request, 13, 1));
    CHECK(feed(&s, request + 13, 39, 2) == 1);
    uint8_t both[104];
    memcpy(both, request, 52);
    memcpy(both + 52, request, 52);
    CHECK(feed(&s, both, 104, 3) == 2);
    both[18] ^= 1;
    CHECK(feed(&s, both, 104, 4) == 1);
    CHECK(!feed(&s, request, 16, UINT32_MAX - 8));
    CHECK(!fw_stream_take(&s, &ep, 10, 20, out) && s.used == 16);
    CHECK(!fw_stream_take(&s, &ep, 11, 20, out) && !s.used);
    uint8_t prefix[] = {0x53, 0x41, 0, 1, 1, 0, 16, 0};
    CHECK(!feed(&s, prefix, sizeof prefix, 21));
    CHECK(!feed(&s, request, 52, 22));
    CHECK(fw_stream_take(&s, &ep, 42, 20, out) == 52 && !s.used);
    /* The second S owns a fresh timeout even when the old S just expired. */
    CHECK(!feed(&s, request, 1, 50));
    CHECK(feed(&s, request, 52, 70) == 1);
    CHECK(!feed(&s, request, 1, UINT32_MAX - 9));
    CHECK(feed(&s, request, 52, 10) == 1);
    /* A bad CRC covers 20 bytes of the next request. Preserve their real age. */
    CHECK(!feed(&s, request, 32, 100));
    CHECK(!feed(&s, request, 20, 119));
    CHECK(feed(&s, request + 20, 32, 120) == 1);
    CHECK(!feed(&s, request, 32, 200));
    CHECK(!feed(&s, request, 20, 219));
    CHECK(!feed(&s, request + 20, 32, 239));
    CHECK(feed(&s, request, 52, 240) == 1);
    /* Arbitrary late bytes cannot prolong an incomplete frame indefinitely. */
    CHECK(!feed(&s, request, 8, 300));
    for (uint32_t i = 1; i <= 20; ++i) {
        const uint8_t zero = 0;
        CHECK(!feed(&s, &zero, 1, 300 + i));
    }
    CHECK(!s.used);
    /* Last-byte deadline is exclusive, at every split point and across wrap. */
    for (unsigned split = 1; split < 52; ++split) {
        CHECK(!feed(&s, request, split, UINT32_MAX - 9));
        CHECK(feed(&s, request + split, 52 - split, 9) == 1);
        CHECK(!feed(&s, request, split, UINT32_MAX - 9));
        CHECK(!feed(&s, request + split, 52 - split, 10));
        CHECK(feed(&s, request, 52, 11) == 1);
    }
}

int main(void)
{
    fw_init(&ep, 0, (struct fw_pool){axi, aximap, sizeof axi},
            (struct fw_pool){dtcm, dtcmmap, sizeof dtcm});
    vectors();
    memory();
    control();
    unsupported_operations();
    stream();
    puts("CRC, fixed vectors, atomic preflight, memory, replay, control and stream OK");
    return 0;
}
