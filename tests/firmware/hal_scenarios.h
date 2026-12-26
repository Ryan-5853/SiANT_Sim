#ifndef SIANT_TEST_HAL_SCENARIOS_H
#define SIANT_TEST_HAL_SCENARIOS_H
/* Exact same negative-path checks on host and Cortex-M7. Return the source
 * line on failure, including when NDEBUG is set. No access to physical IO. */
#define SIANT_LAB_STREAM 1
#include "mock_fabric.h"

#define REQUIRE(expr) do { if (!(expr)) return __LINE__; } while (0)

static int binding(void)
{
    REQUIRE(lab_init());
    struct fw_hal_config c = board.config;
    REQUIRE(fw_hal_init(NULL, &c) == FW_HAL_ARGUMENT);
    REQUIRE(fw_hal_init(&board, NULL) == FW_HAL_ARGUMENT);
    aximap[0] = 0x55;
    dtcmmap[0] = 0xaa;
#define REJECT(field, value, code) do { \
        c = board.config; c.field = value; \
        REQUIRE(fw_hal_init(&board, &c) == code); \
        REQUIRE(aximap[0] == 0x55 && dtcmmap[0] == 0xaa); \
    } while (0)
    REJECT(node_id, 32, FW_HAL_NODE);
    REJECT(axi.data, axi + 1, FW_HAL_POOL);
    REJECT(dtcm.bytes, sizeof dtcm - 1, FW_HAL_POOL);
    REJECT(axi.bytes, 0, FW_HAL_POOL);
    REJECT(axi.valid, NULL, FW_HAL_POOL);
    REJECT(dtcm_map_bytes, sizeof dtcmmap - 1, FW_HAL_POOL);
    REJECT(dtcm.data, axi + 32, FW_HAL_ALIAS);
    REJECT(axi.valid, dtcm, FW_HAL_ALIAS);
    REJECT(dtcm.valid, aximap + 1, FW_HAL_ALIAS);
    REJECT(dtcm.valid, (uint8_t *)&board, FW_HAL_ALIAS);
    REJECT(windows, 0, FW_HAL_WINDOW);
    REJECT(window_bytes, sizeof axi + 1, FW_HAL_WINDOW);
    REJECT(segment_bytes, 0, FW_HAL_WINDOW);
    REJECT(segment_bytes, WINDOW_BYTES + 1, FW_HAL_WINDOW);
    REJECT(dma_timeout_ms, 0, FW_HAL_TIMEOUT);
    REJECT(frame_timeout_ms, UINT32_MAX, FW_HAL_TIMEOUT);
    REJECT(cache_mode, 0, FW_HAL_CACHE);
    REJECT(ops.cache, NULL, FW_HAL_CACHE);
    REJECT(ops.clock_ms, NULL, FW_HAL_DRIVER);
    REJECT(ops.probe, NULL, FW_HAL_DRIVER);
    REJECT(ops.acquire, NULL, FW_HAL_DRIVER);
    REJECT(ops.submit, NULL, FW_HAL_DRIVER);
    REJECT(ops.drain, NULL, FW_HAL_DRIVER);
    REJECT(ops.release, NULL, FW_HAL_DRIVER);
#undef REJECT
    c = board.config;
    c.node_id = 31;
    REQUIRE(fw_hal_init(&board, &c) == FW_HAL_BOUND && board.node.ep.node_id == 31);
    REQUIRE(!aximap[0] && !dtcmmap[0] && !bus.maintenance);
    return 0;
}

enum { X = 0x01000000, S = 0x02000000 };
static uint8_t request[20 + 32 * 3], reply[FW_REPLY_BYTES];

static void put32(uint8_t *p, uint32_t value)
{
    for (unsigned i = 0; i < 4; ++i)
        p[i] = (uint8_t)(value >> (8 * i));
}

static void prepare(uint8_t count, uint32_t seq)
{
    memset(request, 0, sizeof request);
    request[0] = 'S';
    request[1] = 'A';
    request[3] = request[4] = 1;
    request[6] = count;
    put32(request + 8, 1);
    put32(request + 12, seq);
}

static void record(unsigned index, uint8_t op, uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e)
{
    uint8_t *p = request + 16 + 32 * index;
    p[0] = op;
    put32(p + 4, a); put32(p + 8, b); put32(p + 12, c); put32(p + 16, d); put32(p + 20, e);
}

static int send_frame(uint16_t code, uint16_t index, uint32_t detail, uint32_t completed)
{
    unsigned n = 20 + 32 * request[6];
    put32(request + n - 4, fw_crc32(request, n - 4));
    return lab_frame(request, n, reply) == sizeof reply && word(reply + 16) == (code | (uint32_t)index << 16)
        && word(reply + 20) == completed && word(reply + 24) == detail && word(reply + 48) == fw_crc32(reply, 48);
}

static int ready(uint32_t n, int cached)
{
    if (!lab_init())
        return 0;
    if (!cached) {
        struct fw_hal_config c = board.config;
        c.cache_mode = FW_MEMORY_UNCACHED;
        if (fw_hal_init(&board, &c) != FW_HAL_BOUND)
            return 0;
    }
    prepare(1, 0);
    record(0, RESET, 0, 0, 0, 0, 0);
    if (!send_frame(OK, UINT16_MAX, 0, 1))
        return 0;
    /* Only the synthetic controller assigns tickets, in a private fixture. */
    bus.control.epoch = 1;
    bus.w[0].state = INPUT;
    bus.w[0].generation = 1;
    bus.w[0].bytes = n;
    for (uint32_t i = 0; i < n; ++i)
        bus.w[0].data[i] = (uint8_t)(i + 3);
    prepare(1, 1);
    record(0, LOAD, X, 0, 1, n, 0);
    return 1;
}

static int exchange(void)
{
    REQUIRE(ready(4097, 1));
    bus.now = UINT32_MAX - 2;
    bus.delay_ms = 3;
    axi[4097] = 0xcc;
    REQUIRE(send_frame(OK, UINT16_MAX, 0, 1));
    REQUIRE(bus.now == 3 && bus.sent == 2 && bus.drains == 2 && bus.commits == 1);
    REQUIRE(bus.w[0].state == FREE && bus.loads == 4097 && axi[4097] == 0xcc);
    REQUIRE(observe('L', X, 4097) == axi && !observe('L', X + 4097, 1));
    REQUIRE(!memcmp(axi, bus.w[0].data, 4097));
    REQUIRE(bus.maintenance == 4 && bus.cache_bytes == 4128 && bus.cache_address == axi);
    REQUIRE(bus.ops[0] == FW_CLEAN_INVALIDATE && bus.ops[1] == FW_BARRIER &&
            bus.ops[2] == FW_INVALIDATE && bus.ops[3] == FW_BARRIER);
    REQUIRE(send_frame(OK, UINT16_MAX, 0, 1) && bus.sent == 2 && bus.maintenance == 4);
    bus.w[0].state = RESERVED;
    bus.w[0].generation = 2;
    memset(bus.w[0].data, 0xdd, 4098);
    prepare(1, 2);
    record(0, STORE, X, 0, 2, 4097, 0);
    REQUIRE(send_frame(OK, UINT16_MAX, 0, 1));
    REQUIRE(!memcmp(axi, bus.w[0].data, 4097) && bus.w[0].data[4097] == 0xdd);
    REQUIRE(bus.w[0].state == OUTPUT && bus.stores == 4097 && bus.commits == 2 && bus.drains == 4);
    REQUIRE(bus.maintenance == 7 && bus.ops[0] == FW_CLEAN && bus.ops[1] == FW_BARRIER &&
            bus.ops[2] == FW_BARRIER && bus.cache_bytes == 4128);
    REQUIRE(ready(WINDOW_BYTES, 0));
    REQUIRE(send_frame(OK, UINT16_MAX, 0, 1));
    REQUIRE(bus.sent == 16 && bus.drains == 16 && bus.commits == 1 && bus.maintenance == 2);
    REQUIRE(bus.ops[0] == FW_BARRIER && bus.ops[1] == FW_BARRIER);
    return 0;
}

static int errors(void)
{
    /* Every exit must drain an accepted segment before handing back memory. */
    for (unsigned fault = 0; fault < 6; ++fault) {
        REQUIRE(ready(4097, 1));
        memset(aximap, 0xff, sizeof aximap);
        uint16_t code = IO;
        uint32_t reason = FW_IO_FAILED;
        switch (fault) {
        case 0: bus.fail_submit = 1; break;
        case 1: bus.fail_submit = 2; break;
        case 2: bus.short_segment = 2; reason = FW_IO_SHORT; break;
        case 3: bus.fail_commit = 1; break;
        case 4: bus.delay_ms = 10; code = TIMEOUT; reason = 1; break;
        default: bus.submit_delay_ms = 20; code = TIMEOUT; reason = 1; break;
        }
        REQUIRE(send_frame(code, 0, reason, 0));
        REQUIRE(board.node.ep.state == FW_FAULT && !board.lease && !bus.active && !bus.lease);
        REQUIRE(bus.drains == bus.sent - (fault < 2) && bus.cancels == (fault == 5));
        REQUIRE(!bus.commits && bus.quarantines == 1 && bus.w[0].state == POISONED);
        REQUIRE(!observe('L', X, 1) && !observe('L', X + 4096, 1) && observe('L', X + 4097, 1));
        REQUIRE(send_frame(code, 0, reason, 0) && bus.quarantines == 1);
        REQUIRE(bus.maintenance == 4 && bus.ops[2] == FW_INVALIDATE && bus.ops[3] == FW_BARRIER);
    }
    REQUIRE(ready(33, 1));
    bus.control.epoch = 2;
    REQUIRE(send_frame(WINDOW, 0, 0, 0));
    REQUIRE(!bus.sent && !bus.maintenance && board.node.ep.state == FW_READY);
    REQUIRE(ready(33, 1));
    /* Independent CPU arithmetic fails while LOAD_ASYNC is outstanding. */
    memset(dtcm, 0xff, 4);
    dtcmmap[0] = 0x0f;
    prepare(3, 1);
    record(0, LOAD_ASYNC, X, 0, 1, 33, 1);
    record(1, SCALE, S + 4, S, 1, 0x3f800000, 0);
    request[16 + 32 + 1] = F32;
    record(2, WAIT, 1, 0, 0, 0, 0);
    REQUIRE(send_frame(NUMERIC, 1, 0, 0));
    REQUIRE(bus.drains == 1 && bus.cancels == 1 && bus.quarantines == 1 && !bus.commits);
    REQUIRE(!observe('L', X, 1) && !observe('L', S + 4, 1));
    REQUIRE(ready(4097, 1));
    bus.w[0].state = RESERVED;
    memset(aximap, 0xff, sizeof aximap);
    bus.short_segment = 2;
    record(0, STORE, X, 0, 1, 4097, 0);
    REQUIRE(send_frame(IO, 0, FW_IO_SHORT, 0));
    REQUIRE(bus.w[0].state == POISONED && bus.stores == 4096 && !bus.commits);
    REQUIRE(!observe('R', 0, 1) && observe('L', X, 4097) == axi);
    return 0;
}

static int resync(void)
{
    REQUIRE(ready(1, 1));
    bus.now = UINT32_MAX - 1;
    fw_stream_push(&board.rx, 'S', bus.now);
    REQUIRE(!fw_hal_take(&board, reply));
    bus.now += board.config.frame_timeout_ms;
    REQUIRE(send_frame(OK, UINT16_MAX, 0, 1));
    REQUIRE(board.node.ep.state == FW_READY && bus.sent == 1 && !board.rx.used);
    request[48] ^= 1;
    REQUIRE(!lab_frame(request, 52, reply));
    REQUIRE(send_frame(OK, UINT16_MAX, 0, 1) && bus.sent == 1 && board.node.ep.link_errors > 0);
    return 0;
}

static int hal_scenarios(void)
{
    int failure = binding();
    if (!failure)
        failure = exchange();
    if (!failure)
        failure = errors();
    if (!failure)
        failure = resync();
    return failure;
}

#undef REQUIRE
#endif
