/* Limited indirect SDR transport. The peer is a trusted, external ticket
 * authority, never a DDR pointer. All HAL work runs in a single foreground
 * context with both IRQ vectors disabled by the platform. */
#include "ospi.h"

_Static_assert(D1_AXISRAM_BASE == 0x24000000u, "unexpected H723 AXI mapping");
_Static_assert(MDMA_REQUEST_OCTOSPI1_FIFO_TH == 22u && MDMA_REQUEST_OCTOSPI2_FIFO_TH == 32u,
               "unexpected FIFO requests");
_Static_assert(IS_MDMA_TRANSFER_LENGTH(65536u), "unsupported MDMA block length");

static int width(uint32_t bits)
{
    return bits == 8 || bits == 16 || bits == 24 || bits == 32;
}

static unsigned lanes(uint8_t n)
{
    return n == 1 ? 1 : n == 2 ? 2 : n == 4 ? 3 : n == 8 ? 4 : 0;
}

static int command_ok(struct fw_ospi_command c)
{
    return width(c.instruction_bits) && width(c.address_bits) &&
           (uint64_t)c.instruction < (UINT64_C(1) << c.instruction_bits) &&
           lanes(c.instruction_lines) && lanes(c.address_lines) && lanes(c.data_lines) &&
           IS_OSPI_DUMMY_CYCLES(c.dummy_cycles);
}

static int aperture_ok(const struct fw_ospi_link *l, const struct fw_hal_config *config)
{
    if (!l->windows || l->windows > FW_OSPI_MAX_WINDOWS || l->windows != config->windows ||
        !l->window_bytes || l->window_bytes != config->window_bytes ||
        !l->segment_limit || l->segment_limit > 65536 || config->segment_bytes > l->segment_limit ||
        !command_ok(l->read) || !command_ok(l->write) || !IS_OSPI_FLASH_ID(l->flash_id) ||
        !IS_OSPI_DEVICE_SIZE(l->device->Init.DeviceSize))
        return 0;
    for (unsigned j = 0; j < l->windows; ++j) {
        uint64_t start = l->window_base[j], end = start + l->window_bytes;
        if (end > (UINT64_C(1) << l->read.address_bits) || end > (UINT64_C(1) << l->write.address_bits) ||
            end > (UINT64_C(1) << l->device->Init.DeviceSize))
            return 0;
        for (unsigned k = 0; k < j; ++k) {
            uint64_t other = l->window_base[k];
            if (other < end && start < other + l->window_bytes)
                return 0;
        }
    }
    return 1;
}

static int quiet(const OSPI_HandleTypeDef *o)
{
    const MDMA_Channel_TypeDef *m = o->hmdma->Instance;
    return !(o->Instance->CR & (OCTOSPI_CR_DMAEN | OCTOSPI_CR_ABORT)) &&
           !(o->Instance->SR & OCTOSPI_SR_BUSY) && !(m->CCR & MDMA_CCR_EN) &&
           !(m->CISR & MDMA_CISR_CRQA);
}

static int controller_ok(const OSPI_HandleTypeDef *o)
{
    if ((o->Instance != OCTOSPI1 && o->Instance != OCTOSPI2) ||
        NVIC_GetEnableIRQ(o->Instance == OCTOSPI1 ? OCTOSPI1_IRQn : OCTOSPI2_IRQn) ||
        o->State != HAL_OSPI_STATE_READY || o->ErrorCode ||
        !IS_OSPI_CLK_PRESCALER(o->Init.ClockPrescaler) || !IS_OSPI_DEVICE_SIZE(o->Init.DeviceSize) ||
        !IS_OSPI_CLOCK_MODE(o->Init.ClockMode) || !IS_OSPI_FREE_RUN_CLK(o->Init.FreeRunningClock) ||
        !IS_OSPI_SAMPLE_SHIFTING(o->Init.SampleShifting) || !IS_OSPI_DHQC(o->Init.DelayHoldQuarterCycle) ||
        !IS_OSPI_DLYBYP(o->Init.DelayBlockBypass) ||
        !IS_OSPI_MEMORY_TYPE(o->Init.MemoryType) || o->Init.MemoryType == HAL_OSPI_MEMTYPE_HYPERBUS ||
        o->Init.FifoThreshold != 1 || o->Init.DualQuad != HAL_OSPI_DUALQUAD_DISABLE ||
        o->Init.WrapSize != HAL_OSPI_WRAP_NOT_SUPPORTED || o->Init.ChipSelectBoundary ||
        o->Init.Refresh || o->Init.MaxTran || !IS_OSPI_CS_HIGH_TIME(o->Init.ChipSelectHighTime))
        return 0;
    const OCTOSPI_TypeDef *r = o->Instance;
    const uint32_t blocked = OCTOSPI_CR_ABORT | OCTOSPI_CR_DMAEN | OCTOSPI_CR_DQM |
        OCTOSPI_CR_FMODE_1 | OCTOSPI_CR_TCEN | OCTOSPI_CR_FTHRES | OCTOSPI_CR_TEIE | OCTOSPI_CR_TCIE | OCTOSPI_CR_FTIE |
        OCTOSPI_CR_SMIE | OCTOSPI_CR_TOIE;
    uint32_t timing = o->Init.ClockMode | o->Init.FreeRunningClock | o->Init.DelayBlockBypass |
                      ((o->Init.ChipSelectHighTime - 1u) << OCTOSPI_DCR1_CSHT_Pos);
    return (r->CR & (blocked | OCTOSPI_CR_EN)) == OCTOSPI_CR_EN &&
           !(r->SR & (OCTOSPI_SR_TEF | OCTOSPI_SR_BUSY | OCTOSPI_SR_FLEVEL)) &&
           ((r->DCR1 & OCTOSPI_DCR1_DEVSIZE) >> OCTOSPI_DCR1_DEVSIZE_Pos) + 1 == o->Init.DeviceSize &&
           (r->DCR1 & OCTOSPI_DCR1_MTYP) == o->Init.MemoryType &&
           (r->DCR1 & (OCTOSPI_DCR1_CKMODE | OCTOSPI_DCR1_FRCK | OCTOSPI_DCR1_DLYBYP |
                       OCTOSPI_DCR1_CSHT)) == timing &&
           (r->TCR & (OCTOSPI_TCR_DHQC | OCTOSPI_TCR_SSHIFT)) ==
               (o->Init.DelayHoldQuarterCycle | o->Init.SampleShifting) &&
           (r->DCR2 & (OCTOSPI_DCR2_PRESCALER | OCTOSPI_DCR2_WRAPSIZE)) + 1 == o->Init.ClockPrescaler &&
           !r->DCR3 && !r->DCR4;
}

static int channel_ok(const OSPI_HandleTypeDef *o)
{
    const MDMA_HandleTypeDef *m = o->hmdma;
    uint32_t request = o->Instance == OCTOSPI1 ? MDMA_REQUEST_OCTOSPI1_FIFO_TH : MDMA_REQUEST_OCTOSPI2_FIFO_TH;
    if (!m || !IS_MDMA_STREAM_ALL_INSTANCE(m->Instance) || m->Parent != o ||
        NVIC_GetEnableIRQ(MDMA_IRQn) || m->State != HAL_MDMA_STATE_READY || m->Lock ||
        m->ErrorCode || m->FirstLinkedListNodeAddress || m->LinkedListNodeCounter ||
        m->XferBlockCpltCallback || m->XferRepeatBlockCpltCallback || m->XferBufferCpltCallback ||
        m->Init.Request != request || m->Init.TransferTriggerMode != MDMA_BUFFER_TRANSFER ||
        m->Init.BufferTransferLength != 1 || m->Init.SourceBlockAddressOffset || m->Init.DestBlockAddressOffset ||
        m->Init.Endianness != MDMA_LITTLE_ENDIANNESS_PRESERVE || m->Init.SourceDataSize != MDMA_SRC_DATASIZE_BYTE ||
        m->Init.DestDataSize != MDMA_DEST_DATASIZE_BYTE || m->Init.SourceBurst != MDMA_SOURCE_BURST_SINGLE ||
        m->Init.DestBurst != MDMA_DEST_BURST_SINGLE || m->Init.DataAlignment != MDMA_DATAALIGN_RIGHT)
        return 0;
    const MDMA_Channel_TypeDef *r = m->Instance;
    return quiet(o) && !r->CLAR && !r->CBRUR && !r->CMAR && !r->CMDR &&
           !(r->CCR & ~MDMA_CCR_PL) && (r->CTBR & MDMA_CTBR_TSEL) == request &&
           !(r->CTCR & ~(MDMA_CTCR_SINC | MDMA_CTCR_DINC | MDMA_CTCR_SINCOS | MDMA_CTCR_DINCOS));
}

static uint32_t clock_ms(void *context)
{
    struct fw_ospi *p = context;
    return p->link.peer.clock_ms(p->link.peer.context);
}

static enum fw_io_status probe(void *context, const struct fw_transfer *t)
{
    struct fw_ospi *p = context;
    if (p->faults || p->active || p->lease)
        return FW_IO_BUSY;
    if (!t || !t->epoch || !t->seq || t->window >= p->link.windows || !t->generation ||
        !t->bytes || t->bytes > p->link.window_bytes || t->load > 1)
        return FW_IO_STALE;
    return p->link.peer.probe(p->link.peer.context, t);
}

static enum fw_io_status acquire(void *context, const struct fw_transfer *t)
{
    struct fw_ospi *p = context;
    enum fw_io_status status = probe(context, t);
    if (status)
        return status;
    if (!controller_ok(p->link.device) || !channel_ok(p->link.device))
        return FW_IO_BUSY;
    status = p->link.peer.acquire(p->link.peer.context, t);
    if (!status) {
        p->lease = t;
        p->offset = 0;
    }
    return status;
}

static _Noreturn void isolate(struct fw_ospi *p)
{
    ++p->isolations;
    p->link.peer.isolate(p->link.peer.context);
    for (;;) { __DSB(); }
}

/* Never return to the runtime while either device still owns the buffer.
 * A failed transaction also prevents reuse after a protocol-only RESET. */
static enum fw_io_status fail(struct fw_ospi *p, enum fw_io_status status)
{
    OSPI_HandleTypeDef *o = p->link.device;
    MDMA_HandleTypeDef *m = o->hmdma;
    ++p->faults;
    if (!quiet(o)) {
        (void)HAL_OSPI_Abort_IT(o);
        for (uint32_t k = 0; k < p->link.poll_limit && !quiet(o); ++k) {
            if (m->Instance->CISR & MDMA_FLAG_CTC)
                HAL_MDMA_IRQHandler(m);
            if ((o->Instance->SR & HAL_OSPI_FLAG_TC) && (o->Instance->CR & HAL_OSPI_IT_TC))
                HAL_OSPI_IRQHandler(o);
        }
        if (!quiet(o))
            isolate(p);
    }
    __DSB();
    p->active = 0;
    return status;
}

static enum fw_io_status submit(void *context, const struct fw_transfer *t, uint32_t offset,
                                uint8_t *data, uint32_t n)
{
    struct fw_ospi *p = context;
    OSPI_HandleTypeDef *o = p->link.device;
    if (!t || t != p->lease || p->active || p->faults || offset != p->offset ||
        !n || n > p->link.segment_limit || offset >= t->bytes || n > t->bytes - offset ||
        (uintptr_t)data < (uintptr_t)p->begin || (uintptr_t)data >= (uintptr_t)p->end ||
        n > (uintptr_t)p->end - (uintptr_t)data)
        return FW_IO_ADDRESS;
    if (!controller_ok(o) || !channel_ok(o))
        return fail(p, FW_IO_BUSY);
    const struct fw_ospi_command c = t->load ? p->link.read : p->link.write;
    OSPI_RegularCmdTypeDef command = {
        .OperationType = HAL_OSPI_OPTYPE_COMMON_CFG, .FlashId = p->link.flash_id,
        .Instruction = c.instruction,
        .InstructionMode = lanes(c.instruction_lines) << OCTOSPI_CCR_IMODE_Pos,
        .InstructionSize = ((uint32_t)c.instruction_bits / 8 - 1) << OCTOSPI_CCR_ISIZE_Pos,
        .Address = p->link.window_base[t->window] + offset,
        .AddressMode = lanes(c.address_lines) << OCTOSPI_CCR_ADMODE_Pos,
        .AddressSize = ((uint32_t)c.address_bits / 8 - 1) << OCTOSPI_CCR_ADSIZE_Pos,
        .DataMode = lanes(c.data_lines) << OCTOSPI_CCR_DMODE_Pos,
        .DummyCycles = c.dummy_cycles, .NbData = n,
        .DQSMode = HAL_OSPI_DQS_DISABLE, .SIOOMode = HAL_OSPI_SIOO_INST_EVERY_CMD
    };
    /* No blocking waits inside submit. Regular data-bearing commands only. */
    if (HAL_OSPI_Command(o, &command, 0) != HAL_OK)
        return fail(p, FW_IO_FAILED);
    HAL_StatusTypeDef status = t->load ? HAL_OSPI_Receive_DMA(o, data) : HAL_OSPI_Transmit_DMA(o, data);
    if (status != HAL_OK)
        return fail(p, FW_IO_FAILED);
    p->segment = n;
    p->active = 1;
    return FW_IO_OK;
}

static enum fw_io_status drain(void *context, uint32_t remaining_ms, int cancel, uint32_t *actual)
{
    struct fw_ospi *p = context;
    OSPI_HandleTypeDef *o = p->link.device;
    MDMA_HandleTypeDef *m = o->hmdma;
    if (!p->active || !p->lease || !actual)
        return fail(p, FW_IO_FAILED);
    *actual = 0;
    if (cancel || !remaining_ms)
        return fail(p, cancel ? FW_IO_CANCELLED : FW_IO_EXPIRED);
    uint32_t start = clock_ms(p);
    unsigned dma = 0, peripheral = 0;
    for (uint32_t k = 0; k < p->link.poll_limit; ++k) {
        if (clock_ms(p) - start >= remaining_ms)
            break;
        /* HAL prioritizes some complete paths over simultaneous errors.
         * Reject either device's error before crediting any completion. */
        if (o->ErrorCode || m->ErrorCode || (m->Instance->CISR & MDMA_FLAG_TE) ||
            (o->Instance->SR & (HAL_OSPI_FLAG_TE | HAL_OSPI_FLAG_TO)))
            return fail(p, FW_IO_FAILED);
        if (!dma && (m->Instance->CISR & MDMA_FLAG_CTC)) {
            HAL_MDMA_IRQHandler(m);
            if (m->ErrorCode || o->ErrorCode)
                return fail(p, FW_IO_FAILED);
            if (m->State == HAL_MDMA_STATE_READY && !o->XferCount) {
                if (m->Instance->CBNDTR & MDMA_CBNDTR_BNDT)
                    return fail(p, FW_IO_SHORT);
                ++p->mdma_done;
                dma = 1;
            }
        }
        if (dma && !peripheral && (o->Instance->SR & HAL_OSPI_FLAG_TC) &&
            (o->Instance->CR & HAL_OSPI_IT_TC)) {
            HAL_OSPI_IRQHandler(o);
            if (o->State != HAL_OSPI_STATE_READY || o->ErrorCode || m->ErrorCode)
                return fail(p, FW_IO_FAILED);
            ++p->port_done;
            peripheral = 1;
        }
        if (peripheral && quiet(o)) {
            if (o->ErrorCode || m->ErrorCode || (m->Instance->CISR & MDMA_FLAG_TE) ||
                (o->Instance->SR & (HAL_OSPI_FLAG_TE | HAL_OSPI_FLAG_TO | OCTOSPI_SR_FLEVEL)) ||
                o->XferSize != p->segment)
                return fail(p, FW_IO_FAILED);
            __DSB();
            *actual = p->segment;
            p->offset += p->segment;
            p->active = 0;
            return FW_IO_OK;
        }
    }
    return fail(p, FW_IO_EXPIRED);
}

static enum fw_io_status release(void *context, const struct fw_transfer *t, int commit)
{
    struct fw_ospi *p = context;
    if (p->active || !quiet(p->link.device))
        isolate(p);
    if (!t || t != p->lease)
        return FW_IO_FAILED;
    int publish = commit && !p->faults && p->offset == t->bytes;
    enum fw_io_status status = p->link.peer.release(p->link.peer.context, t, publish);
    p->lease = NULL;
    if (status)
        ++p->faults;
    return status ? status : commit && !publish ? FW_IO_SHORT : FW_IO_OK;
}

static void cache(void *context, enum fw_cache_op op, uint8_t *lines, uint32_t bytes)
{
    (void)context;
    switch (op) {
    case FW_CLEAN: SCB_CleanDCache_by_Addr((uint32_t *)lines, (int32_t)bytes); break;
    case FW_CLEAN_INVALIDATE: SCB_CleanInvalidateDCache_by_Addr((uint32_t *)lines, (int32_t)bytes); break;
    case FW_INVALIDATE: SCB_InvalidateDCache_by_Addr((uint32_t *)lines, (int32_t)bytes); break;
    case FW_BARRIER: __DSB(); break;
    }
}

static int isolated_storage(const struct fw_ospi *p, const struct fw_hal *runtime,
                            const struct fw_hal_config *cfg, const struct fw_ospi_link *l)
{
    uint32_t axi = l->axi_region_bytes;
    uintptr_t a = (uintptr_t)cfg->axi.data, d = (uintptr_t)cfg->dtcm.data;
    if (axi < 128 * 1024 || axi > 320 * 1024 || axi % 65536 ||
        a < D1_AXISRAM_BASE || a >= D1_AXISRAM_BASE + axi ||
        cfg->axi.bytes > D1_AXISRAM_BASE + axi - a ||
        d < 0x20000000u || d >= 0x20020000u || cfg->dtcm.bytes > 0x20020000u - d)
        return 0;
    struct region { uintptr_t start; size_t size; };
    const struct region storage[] = {
        {(uintptr_t)p, sizeof *p}, {(uintptr_t)runtime, sizeof *runtime},
        {(uintptr_t)cfg, sizeof *cfg}, {(uintptr_t)l, sizeof *l},
        {(uintptr_t)l->device, sizeof *l->device}, {(uintptr_t)l->device->hmdma, sizeof *l->device->hmdma},
        {a, cfg->axi.bytes}, {d, cfg->dtcm.bytes},
        {(uintptr_t)cfg->axi.valid, cfg->axi_map_bytes}, {(uintptr_t)cfg->dtcm.valid, cfg->dtcm_map_bytes}
    };
    for (unsigned i = 0; i < sizeof storage / sizeof storage[0]; ++i) {
        struct region x = storage[i];
        if (!x.start || !x.size || x.size > UINTPTR_MAX - x.start)
            return 0;
        for (unsigned j = 0; j < i; ++j) {
            struct region y = storage[j];
            if (x.start < y.start + y.size && y.start < x.start + x.size)
                return 0;
        }
    }
    return 1;
}

enum fw_ospi_status fw_ospi_bind(struct fw_ospi *p, struct fw_hal *runtime,
                                 const struct fw_hal_config *cfg, const struct fw_ospi_link *l)
{
    if (!p || !runtime || !cfg || !l || !l->device || !l->device->hmdma || !l->poll_limit ||
        !l->peer.clock_ms || !l->peer.probe || !l->peer.acquire || !l->peer.release || !l->peer.isolate)
        return FW_OSPI_ARGUMENT;
    if (!isolated_storage(p, runtime, cfg, l))
        return FW_OSPI_MEMORY;
    if (!aperture_ok(l, cfg))
        return FW_OSPI_APERTURE;
    uint32_t prescaler = l->device->Init.ClockPrescaler;
    if (!l->kernel_hz || !l->peer_max_hz || !IS_OSPI_CLK_PRESCALER(prescaler) ||
        l->kernel_hz > (uint64_t)l->peer_max_hz * prescaler)
        return FW_OSPI_TIMING;
    if (!controller_ok(l->device))
        return FW_OSPI_CONTROLLER;
    if (!channel_ok(l->device))
        return FW_OSPI_CHANNEL;
    struct fw_hal_config config = *cfg;
    config.ops = (struct fw_hal_ops){p, clock_ms, probe, acquire, submit, drain, release, cache};
    if (fw_hal_init(runtime, &config) != FW_HAL_BOUND)
        return FW_OSPI_RUNTIME;
    *p = (struct fw_ospi){.link = *l, .begin = cfg->axi.data, .end = cfg->axi.data + cfg->axi.bytes};
    return FW_OSPI_BOUND;
}
