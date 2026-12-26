#ifndef SIANT_COMPUTE_H
#define SIANT_COMPUTE_H

#include "command.h"

/* This is a local driver contract, never a serialized hardware protocol.
 * probe must not change state. start leases a complete window and one AXI
 * region. finish owns visibility, cache maintenance and release/poisoning.
 * It must return only after DMA is quiescent, also when cancel is nonzero. */
struct fw_transfer {
    uint32_t epoch, seq, window, generation, bytes;
    uint8_t node, load;
};

struct fw_check {
    uint32_t code, detail;
};

struct fw_port {
    void *context;
    struct fw_check (*probe)(void *, const struct fw_transfer *);
    struct fw_check (*start)(void *, const struct fw_transfer *, uint8_t *data);
    struct fw_check (*finish)(void *, const struct fw_transfer *, int cancel);
};

enum { FW_EVENT_SLOTS = 8, FW_QUERY_SLOTS = 16 };

struct fw_query {
    uint32_t state, query, dimension, alpha;
};

struct fw_compute {
    struct fw_endpoint ep;
    struct fw_port port;
    struct fw_query queries[FW_QUERY_SLOTS];
};

void fw_compute_init(struct fw_compute *node, uint8_t node_id, struct fw_pool axi,
                     struct fw_pool dtcm, struct fw_port port);
size_t fw_compute_request(struct fw_compute *node, const uint8_t *data, size_t length,
                          uint8_t reply[FW_REPLY_BYTES]);

#endif
