#include "siant/runtime.hpp"
#include "exchange.hpp"
#include "siant/dot.hpp"
#include "siant/kernel.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
std::uint64_t cycles(const Instruction& inst, const Hardware& hw) {
    std::uint64_t axi_bytes = 0, dtcm_bytes = 0;
    auto charge = [&](std::uint32_t address, std::uint64_t n) {
        if ((address >> 24) == 1) axi_bytes += n;
        else if ((address >> 24) == 2) dtcm_bytes += n;
        else throw std::invalid_argument("unrecognized memory region");
    };
    std::uint64_t n = 0;
    switch (inst.op) {
    case Op::fill:
        n = inst.a[1];
        charge(inst.a[0], inst.a[1]);
        break;
    case Op::copy:
        n = inst.a[2];
        charge(inst.a[0], inst.a[2]);
        charge(inst.a[1], inst.a[2]);
        break;
    case Op::dot: case Op::gemv: case Op::gemm: {
        DotLayout d;
        if (!dot_layout(inst, d)) throw std::invalid_argument("invalid dot-product layout");
        for (auto r : {d.dest, d.matrix, d.vector}) charge(r.address, r.size);
        if (d.accumulate) charge(d.dest.address, d.dest.size);
        n = (d.quantized ? 2u : 3u) * d.macs();
        break;
    }
    case Op::dequantize: {
        DequantLayout d;
        if (!dequant_layout(inst, d)) throw std::invalid_argument("invalid dequantization layout");
        for (auto r : {d.dest, d.input, d.scale, d.activation}) if (r.size) charge(r.address, r.size);
        n = std::uint64_t{4} * d.rows * d.columns;
        break;
    }
    case Op::signal: case Op::wait:
    case Op::load: case Op::load_async: case Op::store: case Op::store_async:
    case Op::nop: case Op::halt: case Op::reset: case Op::report:
        break;
    default: {
        Kernel kernel;
        if (!kernel_layout(inst, kernel)) throw std::invalid_argument("no cost model for instruction");
        for (unsigned i = 0; i < kernel.operands.size(); ++i)
            if (kernel.bytes[i]) charge(kernel.operands[i].address, kernel.bytes[i]);
        n = kernel.arithmetic;
        break;
    }
    }
    return hw.dispatch_cycles + std::max(n, axi_bytes + (dtcm_bytes + 3) / 4);
}

std::optional<Result> verify_reply(View raw, Route route, std::span<const Instruction> batch,
                                   Pools expected, Storage storage) {
    auto reply = decode_response(raw, route);
    if (!reply || batch.empty() || batch.size() > max_records) return std::nullopt;
    const bool ok = reply->status == Status::ok;
    if (ok && reply->completed != batch.size()) return std::nullopt;
    if (reply->failed != no_index) {
        if (reply->failed >= batch.size() || reply->completed > reply->failed)
            return std::nullopt;
    } else if (!ok && reply->completed) return std::nullopt;

    auto [state, epoch, next, resource_a, resource_b] = reply->report;
    const bool fabric = route.endpoint >= 0x80;
    if (ok && batch.size() == 1 && batch[0].op == Op::report) {
        if (resource_a != (fabric ? storage.windows : expected.axi_bytes) ||
            resource_b != (fabric ? storage.window_bytes : expected.dtcm_bytes) ||
            state > static_cast<std::uint32_t>(State::fault)) return std::nullopt;
        if (state == 0 ? (epoch || next) : (!epoch || !next)) return std::nullopt;
        if (route.epoch && (epoch != route.epoch || next != route.seq + 1 ||
                            state == static_cast<std::uint32_t>(State::running)))
            return std::nullopt;
    } else if (reply->report != std::array<std::uint32_t, 5>{}) {
        return std::nullopt;
    }
    return reply;
}

Runtime::Runtime(Endpoint& endpoint, Hardware hardware, Policy policy)
    : endpoint_(endpoint), hardware_(hardware), policy_(policy) {
    if (!hardware.baud || !hardware.clock_hz || !hardware.bits_per_byte ||
        !hardware.dispatch_cycles || !hardware.records || hardware.records > max_records ||
        !policy.timeout_ns || !hardware.control.bytes_per_second ||
        !hardware.ddr.bytes_per_second || !hardware.data.bytes_per_second)
        throw std::invalid_argument("invalid transport, timing or batch configuration");
}

Transaction Runtime::transfer(Route route, std::span<const Instruction> batch, ReplyFilter filter) {
    if (disconnected_) throw std::logic_error("link not quiescent after transport failure");
    if (batch.empty() || batch.size() > hardware_.records ||
        (endpoint_.is_fabric() && batch.size() != 1))
        throw std::invalid_argument("batch outside configured limit");
    Clock clock;
    Resource command, data;
    auto tx = detail::Exchange(endpoint_, hardware_, policy_, route, batch, std::move(filter),
                               directions_, clock, command, data).run();
    if (!tx.reply) disconnected_ = true;
    return tx;
}

Transaction Runtime::probe() {
    return transfer({endpoint_.id(), 0, 0}, std::array{Instruction{Op::report}}, {});
}

Transaction Runtime::reset(std::uint32_t epoch) {
    if (!epoch || epoch <= epoch_) throw std::invalid_argument("RESET needs a fresh epoch");
    auto tx = transfer({endpoint_.id(), epoch, 0}, std::array{Instruction{Op::reset}}, {});
    if (tx.status == Status::ok) {
        directions_ = {};
        epoch_ = epoch;
        seq_ = 1;
    }
    return tx;
}

Transaction Runtime::submit(std::span<const Instruction> batch, ReplyFilter filter) {
    if (!epoch_ || seq_ == UINT32_MAX) throw std::logic_error("new epoch required");
    auto tx = transfer({endpoint_.id(), epoch_, seq_}, batch, std::move(filter));
    if (tx.reply && tx.status != Status::version && tx.status != Status::frame &&
        tx.status != Status::sequence) ++seq_;
    return tx;
}
} // namespace siant
