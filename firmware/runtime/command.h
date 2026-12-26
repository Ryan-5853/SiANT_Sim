#ifndef SIANT_COMMAND_H
#define SIANT_COMMAND_H

#include <stddef.h>
#include <stdint.h>

enum { FW_MAX_RECORDS = 16, FW_REQUEST_BYTES = 532, FW_REPLY_BYTES = 52 };
enum fw_state { FW_IDLE, FW_READY, FW_RUNNING, FW_HALTED, FW_FAULT };

struct fw_pool {
    uint8_t *data;
    uint8_t *valid; /* one bit per byte, not inside the tensor pool */
    uint32_t bytes;
};

struct fw_endpoint {
    struct fw_pool pools[2];
    uint32_t epoch, next_seq, executions, link_errors;
    uint8_t node_id, state;
    uint8_t previous[FW_REQUEST_BYTES], reply[FW_REPLY_BYTES];
    size_t previous_size;
};

/* pools are distinct, each 32 B aligned and sized in multiples of 32. */
void fw_init(struct fw_endpoint *ep, uint8_t node_id, struct fw_pool axi, struct fw_pool dtcm);
uint32_t fw_crc32(const uint8_t *data, size_t length);

/* A complete datagram in, one 52-byte response or zero (drop) out.
 * Buffers must be disjoint. The caller owns the single outstanding transaction. */
size_t fw_request(struct fw_endpoint *ep, const uint8_t *data, size_t length,
                  uint8_t out[FW_REPLY_BYTES]);

/* Optional offline profiles share framing, epochs, probes and replay. The cold-reset
 * command firmware always uses fw_request, which has no application callbacks. */
struct fw_result {
    uint16_t code, index;
    uint32_t detail, completed;
};

struct fw_backend {
    void *context;
    unsigned max_records;
    uint32_t resource_a, resource_b;
    void (*reset)(void *context, uint32_t epoch);
    struct fw_result (*batch)(void *context, struct fw_endpoint *ep,
                              const uint8_t *records, unsigned count);
};

size_t fw_dispatch(struct fw_endpoint *ep, const uint8_t *data, size_t length,
                   uint8_t out[FW_REPLY_BYTES], const struct fw_backend *backend);

#endif
