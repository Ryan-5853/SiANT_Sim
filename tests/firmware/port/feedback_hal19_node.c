/* Test-only logical address input for four copies of the same HAL fixture.
 * The original initializer, board, leases and bind checks are unchanged. */
#ifndef SIANT_TEST_HAL19_CLUSTER
#error "HAL19 cluster fixture only"
#endif
#include "board.h"
#include "ospi.h"

volatile uint32_t requested_node = UINT32_MAX;
volatile uint32_t bound_node = UINT32_MAX;

enum fw_ospi_status __real_fw_ospi_bind(struct fw_ospi *, struct fw_hal *,
                                        const struct fw_hal_config *, const struct fw_ospi_link *);

enum fw_ospi_status __wrap_fw_ospi_bind(struct fw_ospi *port, struct fw_hal *runtime,
                                        const struct fw_hal_config *config, const struct fw_ospi_link *link)
{
    uint32_t id = requested_node;
    if (id >= 4 || bound_node != UINT32_MAX || !config || config->node_id != 0)
        return FW_OSPI_ARGUMENT;
    struct fw_hal_config local = *config;
    local.node_id = id;
    enum fw_ospi_status status = __real_fw_ospi_bind(port, runtime, &local, link);
    if (status == FW_OSPI_BOUND) {
        bound_node = runtime->node.ep.node_id;
        siant_diagnostic.node_id = bound_node;
    }
    return status;
}
