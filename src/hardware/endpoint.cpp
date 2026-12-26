#include "siant/endpoint.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
namespace {
Check fields(const Instruction& inst) {
    std::size_t used = 0;
    switch (inst.op) {
    case Op::nop: case Op::halt: case Op::reset: case Op::report:
        break;
    case Op::copy: case Op::fill:
        used = 3;
        break;
    default:
        return {Status::opcode, static_cast<std::uint8_t>(inst.op)};
    }
    if (inst.fmt) return {Status::format, 1};
    if (inst.flags) return {Status::format, 2};
    if (inst.reserved) return {Status::format, 3};
    for (std::size_t i = used; i < inst.a.size(); ++i)
        if (inst.a[i]) return {Status::format, static_cast<std::uint32_t>(4 + 4 * i)};
    if (inst.op == Op::fill) {
        if (!inst.a[1]) return {Status::shape, 1};
        if (inst.a[2] > 255) return {Status::shape, 2};
    }
    if (inst.op == Op::copy && !inst.a[2]) return {Status::shape, 2};
    return {};
}

Region destination(const Instruction& inst) {
    return {inst.a[0], inst.op == Op::fill ? inst.a[1] : inst.a[2]};
}
} // namespace

Endpoint::Endpoint(std::uint8_t id, Pools pools, bool numeric, std::uint16_t limit)
    : id_(id), limit_(limit), memory_(pools, numeric) {
    if (id > 31 || !limit || limit > max_records)
        throw std::invalid_argument("invalid MCU id or batch limit");
}

Result Endpoint::report() const {
    const auto pools = memory_.pools();
    return {Status::ok, no_index, 1, 0, {static_cast<std::uint32_t>(state_), epoch_,
            next_seq_, pools.axi_bytes, pools.dtcm_bytes}};
}

Result Endpoint::preflight(const FrameView& frame) const {
    // Shadow only the write sets. Pending bytes can feed later instructions,
    // without copying an MCU's tensors or exposing uncommitted data.
    std::vector<Region> writes;
    for (std::uint16_t i = 0; i < frame.count; ++i) {
        const auto inst = frame.instruction(i);
        auto check = fields(inst);
        if (!check) return {check.status, i, 0, check.detail};
        if (((inst.op == Op::report || inst.op == Op::reset) && frame.count != 1) ||
            (inst.op == Op::halt && i + 1 != frame.count))
            return {Status::state, i, 0, static_cast<std::uint32_t>(state_)};
        if (inst.op == Op::fill)
            check = memory_.writable(destination(inst));
        if (inst.op == Op::copy)
            check = memory_.can_copy(inst.a[0], {inst.a[1], inst.a[2]}, writes);
        if (!check) return {check.status, i, 0, check.detail};
        if (inst.op == Op::fill || inst.op == Op::copy)
            writes.push_back(destination(inst));
    }
    return {};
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

Bytes Endpoint::complete(Check execution) {
    if (!busy()) throw std::logic_error("completed an idle endpoint");
    const auto& inst = current();
    if (execution) {
        switch (inst.op) {
        case Op::fill:
            execution = memory_.fill(destination(inst), static_cast<std::uint8_t>(inst.a[2]));
            break;
        case Op::copy:
            execution = memory_.copy(inst.a[0], {inst.a[1], inst.a[2]});
            break;
        case Op::halt:
            state_ = State::halted;
            break;
        case Op::reset:
            epoch_ = route_.epoch;
            next_seq_ = 1;
            memory_.reset();
            slots_.fill(false);
            completed_ = link_errors_ = 0;
            state_ = State::ready;
            return finish({Status::ok, no_index, 1});
        case Op::report:
            return finish(report());
        case Op::nop:
            break;
        default:
            throw std::logic_error("instruction escaped preflight");
        }
    }
    if (!execution) {
        if (inst.op == Op::fill || inst.op == Op::copy) memory_.invalidate(destination(inst));
        state_ = State::fault;
        return finish({execution.status, index_, index_, execution.detail});
    }
    ++completed_;
    if (++index_ < batch_.size()) return {};
    if (state_ == State::running) state_ = State::ready;
    return finish({Status::ok, no_index, index_});
}
} // namespace siant
