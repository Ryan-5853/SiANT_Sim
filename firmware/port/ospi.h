#ifndef SIANT_OSPI_PORT_H
#define SIANT_OSPI_PORT_H
#include "port_hal.h"
#include "stm32h7xx_hal.h"

/* Experimental H723 polling port, for a controller/channel already initialized
 * and exclusively owned by the caller. It never supplies board wiring, timing,
 * peer opcodes, addresses or a ticket authority. */
#define FW_OSPI_MAX_WINDOWS 64u
enum fw_ospi_status {
    FW_OSPI_BOUND, FW_OSPI_ARGUMENT, FW_OSPI_APERTURE, FW_OSPI_TIMING, FW_OSPI_CONTROLLER,
    FW_OSPI_CHANNEL, FW_OSPI_MEMORY, FW_OSPI_RUNTIME
};

struct fw_ospi_command {
    uint32_t instruction;
    uint8_t instruction_bits, address_bits;
    uint8_t instruction_lines, address_lines, data_lines, dummy_cycles;
};

struct fw_ospi_peer {
    void *context;
    /* Only a peer can validate ticket ownership/epoch and readiness. All
     * methods are local and nonblocking. A failed commit quarantines the
     * ticket and cannot make a partial device write visible. */
    enum fw_io_status (*probe)(void *, const struct fw_transfer *);
    enum fw_io_status (*acquire)(void *, const struct fw_transfer *);
    enum fw_io_status (*release)(void *, const struct fw_transfer *, int commit);
    uint32_t (*clock_ms)(void *);
    /* Platform fail-stop. Must not return or hand back buffers. */
    void (*isolate)(void *);
};

struct fw_ospi_link {
    OSPI_HandleTypeDef *device;
    struct fw_ospi_peer peer;
    struct fw_ospi_command read, write;
    uint32_t flash_id;                /* board chip-select, HAL_OSPI_FLASH_ID_1/2 */
    uint32_t kernel_hz, peer_max_hz;  /* supplied clocks, checked against prescaler */
    uint32_t windows, window_bytes, segment_limit;
    uint32_t window_base[FW_OSPI_MAX_WINDOWS];
    uint32_t axi_region_bytes;        /* verified AXI allocation after ITCM split */
    uint32_t poll_limit;              /* independent hard iteration limit */
};

struct fw_ospi {
    struct fw_ospi_link link;
    const struct fw_transfer *lease;
    uint32_t offset, segment, active;
    uint32_t mdma_done, port_done, faults, isolations;
    uint8_t *begin, *end;
};

/* On success the port and runtime must remain in place. No concurrent IRQ,
 * HAL API, controller, MDMA channel or peer access is allowed. The caller
 * installs no-op completion handlers. The polling loop services HAL IRQs.
 * The input config's ops are replaced. This function initiates no transfer. */
enum fw_ospi_status fw_ospi_bind(struct fw_ospi *port, struct fw_hal *runtime,
                                 const struct fw_hal_config *config, const struct fw_ospi_link *link);
#endif
