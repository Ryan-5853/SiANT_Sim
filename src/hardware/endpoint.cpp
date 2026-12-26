#include "siant/endpoint.hpp"
#include "siant/dot.hpp"
#include "siant/kernel.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
namespace {
Region destination(const Instruction& inst) {
    return {inst.a[0], inst.op == Op::fill ? inst.a[1] : inst.a[2]};
}
} // namespace

Endpoint::Endpoint(std::uint8_t id, Pools pools, bool numeric, std::uint16_t limit)
    : id_(id), limit_(limit), memory_(pools, numeric) {
    if (id > 31 || !limit || limit > max_records)
        throw std::invalid_argument("invalid MCU id or batch limit");
}

Endpoint::Endpoint(Windows& windows, std::uint8_t id, Pools pools, bool numeric, std::uint16_t limit)
    : Endpoint(id, pools, numeric, limit) {
    windows_ = &windows;
}

Endpoint::Endpoint(Fabric& fabric, std::uint8_t owner) : Endpoint(owner, {}, false, 1) {
    id_ = static_cast<std::uint8_t>(0x80 + owner);
    fabric_ = &fabric;
}

std::vector<std::pair<std::uint32_t, Route>> Endpoint::held_queries() const {
    std::vector<std::pair<std::uint32_t, Route>> holders;
    for (const auto& [address, query] : queries_) holders.emplace_back(address, query.holder);
    return holders;
}

Result Endpoint::report() const {
    const auto a = is_fabric() ? fabric_->spec().windows : memory_.pools().axi_bytes;
    const auto b = is_fabric() ? fabric_->spec().window_bytes : memory_.pools().dtcm_bytes;
    return {Status::ok, no_index, 1, 0, {static_cast<std::uint32_t>(state_), epoch_, next_seq_, a, b}};
}

Reception Endpoint::receive(View raw) {
    auto frame = inspect_frame(raw);
    if (!frame) {
        ++link_errors_;
        return {Action::drop};
    }
    const auto route = frame->route;
    const auto reject = [&](Status code, std::uint32_t detail, std::uint16_t index = no_index) {
        return Reception{Action::reply, encode_response(route, {code, index, 0, detail})};
    };
    if (frame->major || frame->minor != 1) return reject(Status::version, 1);
    if (route.endpoint != id_ || frame->kind != Kind::request ||
        frame->count == 0 || frame->count > limit_)
        return reject(Status::frame, frame->count);

    const auto first = frame->instruction(0);
    const bool query = frame->count == 1 && first.op == Op::report;
    const bool reset = frame->count == 1 && first.op == Op::reset;
    if (query && !route.epoch && !route.seq) {
        if (auto c = fields(first); !c) return reject(c.status, c.detail, 0);
        return {Action::reply, encode_response(route, report())};
    }
    if (!accepted_.empty() && route == route_) {
        if (!std::equal(raw.begin(), raw.end(), accepted_.begin(), accepted_.end()))
            return reject(Status::sequence, next_seq_);
        return busy() ? Reception{Action::merged} : Reception{Action::reply, cached_};
    }
    if (reset) {
        if (route.seq || route.epoch <= epoch_) return reject(Status::sequence, next_seq_);
    } else if (!epoch_ || route.epoch != epoch_ || !route.seq ||
               route.seq != next_seq_ || next_seq_ == UINT32_MAX) {
        return reject(Status::sequence, next_seq_);
    }
    if (busy()) return reject(Status::state, static_cast<std::uint32_t>(state_));
    if (reset) {
        // A malformed RESET cannot supersede a live epoch or its replay cache.
        if (auto c = fields(first); !c) return reject(c.status, c.detail, 0);
        if (is_fabric()) {
            if (route.epoch < fabric_->epoch()) return reject(Status::sequence, next_seq_);
            if (fabric_->windows().busy())
                return reject(Status::state, static_cast<std::uint32_t>(State::running));
        }
    } else {
        ++next_seq_; // Accepted normal requests consume a sequence even on preflight errors.
    }
    route_ = route;
    accepted_.assign(raw.begin(), raw.end());
    cached_.clear();
    index_ = 0;
    if (!reset && !query && state_ != State::ready)
        return {Action::reply, finish({Status::state, no_index, 0, static_cast<std::uint32_t>(state_)})};
    if (auto error = preflight(*frame); error.status != Status::ok)
        return {Action::reply, finish(error)};

    for (std::size_t i = 0; i < frame->count; ++i) batch_.push_back(frame->instruction(i));
    if (!reset && !query) state_ = State::running;
    return {Action::dispatch};
}

Bytes Endpoint::finish(Result result) {
    batch_.clear();
    index_ = 0;
    cached_ = encode_response(route_, result);
    return cached_;
}

bool Endpoint::events_empty() const {
    return std::none_of(slots_.begin(), slots_.end(), [](const auto& s) { return s.occupied; });
}

bool Endpoint::waiting() const {
    return busy() && current().op == Op::wait && !slots_.at(current().a[0] - 1).ready;
}

Check Endpoint::begin_transfer() {
    if (inflight_) throw std::logic_error("channel already occupied");
    const auto inst = current();
    if (is_fabric() ? inst.op != Op::prefetch && inst.op != Op::flush
                    : !windows_ || !is_dma(inst.op))
        throw std::logic_error("current instruction is not a transfer");
    const auto result = is_fabric() ? fabric_->begin(route_, inst)
                                     : windows_->start_dma(route_, inst, memory_);
    if (!result) return result;
    inflight_ = Transfer{inst, index_};
    if (is_async(inst.op)) {
        slots_.at(inst.a[4] - 1) = {true, false, {inst.a[0], inst.a[3]}, index_};
        ++index_; // Release issue position, but do not count completion yet.
    }
    return {};
}

Bytes Endpoint::end_transfer(Check execution) {
    if (!inflight_) throw std::logic_error("no active transfer");
    const auto [inst, origin] = *inflight_;
    inflight_.reset();
    const auto result = is_fabric() ? fabric_->finish(route_, inst, execution)
                                     : windows_->finish_dma(route_, inst, memory_, execution);
    if (!is_async(inst.op)) return result ? retire() : complete(result);
    if (!result) {
        state_ = State::fault;
        return finish({result.status, origin, origin, result.detail});
    }
    ++completed_;
    slots_.at(inst.a[4] - 1).ready = true;
    return {};
}

Bytes Endpoint::complete(Check execution) {
    if (!busy()) throw std::logic_error("completed an idle endpoint");
    if (inflight_ && !is_async(inflight_->instruction.op))
        throw std::logic_error("synchronous channel still active");
    const auto& inst = current();
    if (execution) {
        switch (inst.op) {
        case Op::fill:
            execution = memory_.fill(destination(inst), static_cast<std::uint8_t>(inst.a[2]));
            break;
        case Op::copy:
            execution = memory_.copy(inst.a[0], {inst.a[1], inst.a[2]});
            break;
        case Op::wait: {
            auto& event = slots_.at(inst.a[0] - 1);
            if (!event.ready) throw std::logic_error("WAIT completed before DMA");
            if (event.line.size) memory_.unlock(event.line);
            event = {};
            break;
        }
        case Op::signal:
            slots_.at(inst.a[0] - 1) = {true, true, {}, index_};
            break;
        case Op::dot: case Op::gemv: case Op::gemm: {
            DotLayout layout;
            execution = dot_layout(inst, layout);
            if (execution) execution = execute_dot(layout, memory_);
            break;
        }
        case Op::dequantize: {
            DequantLayout layout;
            execution = dequant_layout(inst, layout);
            if (execution) execution = execute_dequant(layout, memory_);
            break;
        }
        case Op::reserve: case Op::drop:
            execution = fabric_->begin(route_, inst);
            break;
        case Op::prefetch: case Op::flush: case Op::load: case Op::store:
            throw std::logic_error("transfer needs the matching channel completion");
        case Op::halt:
            state_ = State::halted;
            break;
        case Op::reset:
            if (is_fabric()) {
                execution = fabric_->reset(route_.epoch);
                if (!execution) break;
            }
            epoch_ = route_.epoch;
            next_seq_ = 1;
            memory_.reset();
            queries_.clear();
            slots_.fill({});
            completed_ = link_errors_ = 0;
            state_ = State::ready;
            return finish({Status::ok, no_index, 1});
        case Op::report:
            return finish(report());
        case Op::nop:
            break;
        default:
            if (!is_kernel(inst.op)) throw std::logic_error("instruction escaped preflight");
            Kernel kernel;
            execution = kernel_layout(inst, kernel);
            if (execution) execution = execute_kernel(kernel, memory_);
            if (execution && inst.op == Op::att_step) {
                if (inst.flags)
                    queries_.emplace(inst.a[0], Query{kernel.operands[0], kernel.operands[1], inst.a[6]});
                queries_.at(inst.a[0]).holder = route_;
            }
            if (execution && inst.op == Op::att_end) queries_.erase(inst.a[1]);
            break;
        }
    }
    if (!execution) {
        if (inst.op == Op::fill || inst.op == Op::copy) memory_.invalidate(destination(inst));
        if (is_kernel(inst.op)) {
            Kernel kernel;
            if (kernel_layout(inst, kernel)) invalidate_outputs(kernel, memory_);
        }
        if (is_dot(inst.op)) {
            DotLayout layout;
            if (dot_layout(inst, layout)) memory_.invalidate(layout.dest);
        }
        if (inst.op == Op::dequantize) {
            DequantLayout layout;
            if (dequant_layout(inst, layout)) memory_.invalidate(layout.dest);
        }
        auto completed = index_;
        if (inflight_) {
            const auto& [dma, origin] = *inflight_;
            completed = origin;
            windows_->finish_dma(route_, dma, memory_, {Status::io, 0});
            inflight_.reset();
        }
        state_ = State::fault;
        return finish({execution.status, index_, completed, execution.detail});
    }
    return retire();
}

Bytes Endpoint::retire() {
    ++completed_;
    if (++index_ < batch_.size()) return {};
    if (inflight_ || !events_empty()) throw std::logic_error("batch ended before WAIT");
    if (state_ == State::running) state_ = State::ready;
    return finish({Status::ok, no_index, index_});
}
} // namespace siant
