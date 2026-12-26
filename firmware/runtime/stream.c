#include "stream.h"

void fw_stream_push(struct fw_stream *s, uint8_t byte, uint32_t now)
{
    if (s->used < FW_REQUEST_BYTES) {
        s->received_ms[s->used] = now;
        s->bytes[s->used++] = byte;
    }
}

static void consume(struct fw_stream *s, unsigned n)
{
    s->used -= n;
    for (unsigned i = 0; i < s->used; ++i) {
        s->bytes[i] = s->bytes[n + i];
        s->received_ms[i] = s->received_ms[n + i];
    }
}

size_t fw_stream_dispatch(struct fw_stream *s, struct fw_endpoint *ep, uint32_t now,
                          uint32_t timeout, uint8_t out[FW_REPLY_BYTES],
                          const struct fw_backend *backend)
{
    while (s->used) {
        if (s->bytes[0] != 0x53 || (s->used >= 2 && s->bytes[1] != 0x41)) {
            consume(s, 1);
            continue;
        }
        unsigned expected = 8;
        if (s->used >= 8) {
            unsigned count = s->bytes[6] | (unsigned)s->bytes[7] << 8;
            if (count > FW_MAX_RECORDS) {
                ++ep->link_errors;
                consume(s, 1);
                continue;
            }
            expected = 20 + 32 * count;
        }
        uint32_t last = s->used < expected ? now : s->received_ms[expected - 1];
        if ((uint32_t)(last - s->received_ms[0]) >= timeout) {
            ++ep->link_errors;
            consume(s, 1);
            continue;
        }
        if (s->used < expected)
            break;
        size_t n = backend ? fw_dispatch(ep, s->bytes, expected, out, backend)
                           : fw_request(ep, s->bytes, expected, out);
        if (n) {
            consume(s, expected);
            return n;
        }
        /* Bad CRC may cover the beginning of a following good frame. */
        consume(s, 1);
    }
    return 0;
}

size_t fw_stream_take(struct fw_stream *s, struct fw_endpoint *ep, uint32_t now,
                      uint32_t timeout, uint8_t out[FW_REPLY_BYTES])
{
    return fw_stream_dispatch(s, ep, now, timeout, out, NULL);
}
