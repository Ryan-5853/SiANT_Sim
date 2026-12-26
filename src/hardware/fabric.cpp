#include "siant/fabric.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
namespace {
std::uint32_t low(std::uint64_t address) { return static_cast<std::uint32_t>(address); }
SharedRegion shared(const Instruction& inst) {
    return {inst.a[2] | (std::uint64_t{inst.a[3]} << 32), inst.a[4]};
}
void release(Window& window) {
    window.state = WindowState::free;
    window.length = 0;
    window.data.clear();
}
} // namespace

Check Ddr::allocate(SharedRegion r, bool writable, View initial) {
    if (!r.size || r.size > capacity_ || r.address > capacity_ - r.size ||
        (!initial.empty() && initial.size() != r.size) ||
        (!writable && numeric_ && initial.empty()))
        return {Status::range, low(r.address)};
    auto next = objects_.lower_bound(r.address);
    if (next != objects_.end() && next->first - r.address < r.size)
        return {Status::hazard, low(next->first)};
    if (next != objects_.begin()) {
        const auto prev = std::prev(next);
        if (r.address - prev->first < prev->second.valid.size())
            return {Status::hazard, low(r.address)};
    }
    Object obj{writable, Bytes(numeric_ ? r.size : 0),
               std::vector<bool>(r.size, !writable || !initial.empty())};
    if (numeric_ && !initial.empty()) std::copy(initial.begin(), initial.end(), obj.bytes.begin());
    objects_.emplace(r.address, std::move(obj));
    return {};
}

Check Ddr::check(SharedRegion r, bool write) const {
    auto it = objects_.upper_bound(r.address);
    if (!r.size || it == objects_.begin()) return {Status::range, low(r.address)};
    --it;
    const auto& object = it->second;
    const auto offset = r.address - it->first;
    if (r.size > object.valid.size() || offset > object.valid.size() - r.size ||
        (write && !object.writable))
        return {Status::range, low(r.address)};
    if (!write && object.writable)
        for (std::uint32_t i = 0; i < r.size; ++i)
            if (!object.valid[offset + i]) return {Status::hazard, low(r.address + i)};
    return {};
}

View Ddr::observe(SharedRegion r) const {
    if (!numeric_ || !check(r, false)) return {};
    auto it = std::prev(objects_.upper_bound(r.address));
    return View(it->second.bytes).subspan(r.address - it->first, r.size);
}

void Ddr::commit(SharedRegion r, View data) {
    auto it = std::prev(objects_.upper_bound(r.address));
    auto offset = r.address - it->first;
    if (numeric_) {
        if (data.size() != r.size) throw std::logic_error("DDR payload size mismatch");
        std::copy(data.begin(), data.end(), it->second.bytes.begin() + offset);
    }
    std::fill_n(it->second.valid.begin() + offset, r.size, true);
}

void Ddr::invalidate(SharedRegion r) {
    auto it = std::prev(objects_.upper_bound(r.address));
    std::fill_n(it->second.valid.begin() + (r.address - it->first), r.size, false);
}

Check Ddr::load_input(SharedRegion r, View bytes) {
    if (auto c = check(r, true); !c) return c;
    if (bytes.size() != r.size) return {Status::range, r.size};
    commit(r, bytes);
    return {};
}

Check Ddr::discard(SharedRegion r) {
    if (auto c = check(r, true); !c) return c;
    invalidate(r);
    return {};
}

void Ddr::reset() {
    for (auto& [_, obj] : objects_)
        if (obj.writable) std::fill(obj.valid.begin(), obj.valid.end(), false);
}

const Window& Windows::lookup(std::uint32_t index) const {
    static const Window empty;
    auto it = table_.find(index);
    return it == table_.end() ? empty : it->second;
}

WindowState Windows::state(std::uint32_t index) const { return lookup(index).state; }

std::vector<HeldWindow> Windows::held() const {
    std::vector<HeldWindow> result;
    for (const auto& [index, w] : table_)
        if (w.state != WindowState::free)
            result.push_back({index, w.generation, w.active_route});
    return result;
}

bool Windows::idle() const {
    return std::all_of(table_.begin(), table_.end(), [](const auto& entry) {
        return entry.second.state == WindowState::free;
    });
}

bool Windows::busy() const {
    for (const auto& [_, window] : table_) {
        switch (window.state) {
        case WindowState::reading: case WindowState::writing:
        case WindowState::filling: case WindowState::draining:
            return true;
        default: break;
        }
    }
    return false;
}

Check Windows::check_dma(Route route, const Instruction& inst) const {
    const auto id = inst.a[1];
    const auto& w = lookup(id);
    const auto expected = is_load(inst.op) ? WindowState::input_ready : WindowState::output_reserved;
    if (!is_dma(inst.op) || id >= spec_.windows || !epoch_ || route.epoch != epoch_ ||
        route.endpoint != w.owner || w.generation != inst.a[2] ||
        w.length != inst.a[3] || w.state != expected)
        return {Status::window, id};
    return {};
}

Check Windows::start_dma(Route route, const Instruction& inst, Memory& memory) {
    if (auto check = check_dma(route, inst); !check) return check;
    const Region region{inst.a[0], inst.a[3]};
    if (memory.numeric() != numeric_) return {Status::plan, route.seq};
    if (!is_load(inst.op))
        if (auto c = memory.readable(region); !c) return c;
    if (auto c = memory.lock(region); !c) return c;
    auto& w = table_.at(inst.a[1]);
    w.active_route = route;
    w.active_command = inst;
    w.active_memory = &memory;
    w.state = is_load(inst.op) ? WindowState::reading : WindowState::writing;
    return {};
}

Check Windows::finish_dma(Route route, const Instruction& inst, Memory& memory, Check outcome) {
    auto it = table_.find(inst.a[1]);
    if (it == table_.end()) return {Status::window, inst.a[1]};
    auto& w = it->second;
    const bool load = is_load(inst.op);
    const Region r{inst.a[0], inst.a[3]};
    if (w.state != (load ? WindowState::reading : WindowState::writing) ||
        w.active_route != route || w.active_command != inst || w.active_memory != &memory)
        return {Status::window, inst.a[1]};
    w.active_memory = nullptr;
    // Completion is atomic in the event loop. An async transfer returns the
    // line to the event slot, so CPU access stays forbidden through WAIT.
    memory.unlock(r);
    if (outcome && load) outcome = memory.write(r, w.data);
    if (outcome && !load) {
        if (numeric_) {
            const View payload = memory.observe(r);
            if (payload.size() != r.size) outcome = {Status::hazard, r.address};
            else w.data.assign(payload.begin(), payload.end());
        }
    }
    if (!outcome) {
        w.state = WindowState::poisoned;
        if (load) memory.invalidate(r);
        if (!memory.lock(r)) throw std::logic_error("lost failed DMA cache line");
        return outcome;
    }
    if (load) release(w);
    else w.state = WindowState::output_ready;
    if (is_async(inst.op) && !memory.lock(r)) throw std::logic_error("lost event cache line");
    return {};
}

Fabric::Fabric(Storage spec, bool numeric)
    : ddr_(spec.ddr_bytes, numeric), windows_(spec, numeric) {
    if (!spec.ddr_bytes || !spec.window_bytes || !spec.windows)
        throw std::invalid_argument("invalid shared storage configuration");
}

Check Fabric::reset(std::uint32_t epoch) {
    if (!epoch || epoch < windows_.epoch_) return {Status::sequence, 0};
    if (epoch == windows_.epoch_) return {}; // second queue joining the same run
    if (windows_.busy()) return {Status::state, static_cast<std::uint32_t>(State::running)};
    windows_.epoch_ = epoch;
    windows_.table_.clear();
    ddr_.reset();
    return {};
}

Check Fabric::validate(Route route, const Instruction& inst) const {
    const auto id = inst.a[0], g = inst.a[1];
    const auto& w = windows_.lookup(id);
    const auto n = inst.op == Op::reserve ? inst.a[2] : inst.a[4];
    const bool acquiring = inst.op == Op::prefetch || inst.op == Op::reserve;
    if (!acquiring && inst.op != Op::flush && inst.op != Op::drop)
        return {Status::opcode, static_cast<std::uint8_t>(inst.op)};
    if (inst.op != Op::drop && !n)
        return {Status::shape, inst.op == Op::reserve ? 2u : 4u};
    if (!epoch() || route.epoch != epoch() || route.endpoint < 0x80 || route.endpoint > 0x9f ||
        id >= spec().windows || !g) return {Status::window, id};
    if (acquiring) {
        if (w.state != WindowState::free || w.generation == UINT32_MAX ||
            g != w.generation + 1 || n > spec().window_bytes)
            return {Status::window, id};
    } else {
        if (route.endpoint - 0x80 != w.owner || w.generation != g) return {Status::window, id};
        if (inst.op == Op::flush && (w.state != WindowState::output_ready || w.length != n))
            return {Status::window, id};
        if (inst.op == Op::drop && w.state != WindowState::input_ready &&
            w.state != WindowState::output_ready && w.state != WindowState::output_reserved)
            return {Status::window, id};
    }
    if (inst.op == Op::prefetch || inst.op == Op::flush) {
        const auto r = shared(inst);
        if (auto c = ddr_.check(r, inst.op == Op::flush); !c) return c;
        for (const auto& [_, active] : windows_.table_) {
            if (active.state != WindowState::draining &&
                !(inst.op == Op::flush && active.state == WindowState::filling)) continue;
            const auto a = active.ddr;
            if (a.address < r.address + r.size && r.address < a.address + a.size)
                return {Status::hazard, low(std::max(a.address, r.address))};
        }
    }
    return {};
}

Check Fabric::begin(Route route, const Instruction& inst) {
    if (auto c = validate(route, inst); !c) return c;
    auto& w = windows_.table_[inst.a[0]];
    if (inst.op == Op::drop) {
        release(w);
        return {};
    }
    w.generation = inst.a[1];
    w.owner = static_cast<std::uint8_t>(route.endpoint - 0x80);
    w.active_route = route;
    w.active_command = inst;
    if (inst.op == Op::reserve) {
        w.length = inst.a[2];
        w.state = WindowState::output_reserved;
    } else {
        w.length = inst.a[4];
        w.ddr = shared(inst);
        w.state = inst.op == Op::prefetch ? WindowState::filling : WindowState::draining;
        if (inst.op == Op::flush) ddr_.invalidate(w.ddr);
    }
    return {};
}

Check Fabric::finish(Route route, const Instruction& inst, Check outcome) {
    auto it = windows_.table_.find(inst.a[0]);
    if (it == windows_.table_.end()) return {Status::window, inst.a[0]};
    auto& w = it->second;
    const bool read = inst.op == Op::prefetch;
    if (w.state != (read ? WindowState::filling : WindowState::draining) ||
        w.active_route != route || w.active_command != inst)
        return {Status::window, inst.a[0]};
    if (!outcome) {
        w.state = WindowState::poisoned;
        return outcome;
    }
    if (read) {
        if (windows_.numeric_) {
            auto data = ddr_.observe(w.ddr);
            w.data.assign(data.begin(), data.end());
        }
        w.state = WindowState::input_ready;
    } else {
        ddr_.commit(w.ddr, w.data);
        release(w);
    }
    return {};
}
} // namespace siant
