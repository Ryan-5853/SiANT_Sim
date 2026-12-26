#ifndef SIANT_STREAM_H
#define SIANT_STREAM_H

#include "command.h"

struct fw_stream {
    uint8_t bytes[FW_REQUEST_BYTES];
    unsigned used;
    /* A resync candidate may start inside the previously buffered frame. */
    uint32_t received_ms[FW_REQUEST_BYTES];
};

/* Initialize used to zero. Append each received byte then call take until it
 * returns zero. Also call take during silence to expire incomplete requests. */
void fw_stream_push(struct fw_stream *stream, uint8_t byte, uint32_t now_ms);
size_t fw_stream_take(struct fw_stream *stream, struct fw_endpoint *ep, uint32_t now_ms,
                      uint32_t timeout_ms, uint8_t out[FW_REPLY_BYTES]);

/* Use the same framing rules with a caller-provided application profile. */
size_t fw_stream_dispatch(struct fw_stream *stream, struct fw_endpoint *ep, uint32_t now_ms,
                          uint32_t timeout_ms, uint8_t out[FW_REPLY_BYTES],
                          const struct fw_backend *backend);

#endif
