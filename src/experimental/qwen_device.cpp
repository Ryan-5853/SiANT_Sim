#include "siant/experimental/qwen_device.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <bit>
#include <cmath>
#include <limits>
#include <ostream>

namespace siant::qwen::bounded {
namespace {
void expect(bool ok, const std::string& reason) {
    if (!ok) throw std::invalid_argument(reason);
}
void check(Check status, const std::string& context) {
    if (status) return;
    const auto message = context + " " + std::string(name(status.status)) +
                         " detail=" + std::to_string(status.detail);
    if (status.status == Status::numeric) throw std::domain_error(message);
    throw std::invalid_argument(message);
}
void ensure(bool ok, const char* why) {
    if (!ok) throw std::logic_error(why);
}
Limits validated(Limits limits) {
    limits.validate();
    return limits;
}
void write_floats(Memory& memory, Region dst, Input data) {
    if constexpr (std::endian::native == std::endian::little) {
        check(memory.write(dst, {reinterpret_cast<const std::uint8_t*>(data.data()), dst.size}),
              "local result");
    } else {
        for (Index i = 0; i < data.size(); ++i)
            check(memory.write(part(dst, 4 * i, 4), f32_bytes(data[i])), "local word");
    }
}
} // namespace

void Limits::validate() const {
    expect(context && context <= max_positions, "context must be in [1,512]");
    expect(ddr_bytes && ddr_bytes <= (1ull << 30), "DDR exceeds D1 capacity");
    expect(window_bytes >= 32 && !(window_bytes % 32) && window_bytes <= 65536,
           "window must use whole 32-byte lines up to 64 KiB");
    expect(pools.axi_bytes && pools.axi_bytes <= Pools{}.axi_bytes &&
           pools.dtcm_bytes && pools.dtcm_bytes <= Pools{}.dtcm_bytes,
           "local pools exceed D1 limits");
}

SharedRegion Layout::add(std::string name, Index size, bool writable) {
    const auto reserved = (std::uint64_t{size} + 31) & ~std::uint64_t{31};
    expect(!name.empty() && std::none_of(objects_.begin(), objects_.end(),
           [&](const Allocation& a) { return name == a.name; }), "duplicate or unnamed tensor");
    expect(size && reserved <= capacity_ - used_, "pool capacity exceeded by " + name);
    const SharedRegion result{used_, size};
    used_ += reserved;
    objects_.push_back({std::move(name), result, writable});
    return result;
}
SharedRegion part(SharedRegion object, Index offset, Index size) {
    expect(size && size <= object.size && offset <= object.size - size &&
           object.address <= UINT64_MAX - offset, "external tensor slice out of bounds");
    return {object.address + offset, size};
}
Region part(Region object, Index offset, Index size) {
    expect(size && size <= object.size && offset <= object.size - size &&
           object.address <= UINT32_MAX - offset, "local tensor slice out of bounds");
    return {object.address + offset, size};
}

Device::Device(Limits limits, std::ostream* trace)
    : limits_(validated(limits)), axi_(limits.pools.axi_bytes), dtcm_(limits.pools.dtcm_bytes),
      fabric_({limits.ddr_bytes, 2, limits.window_bytes}), node_(fabric_.windows(), 0, limits.pools),
      queue_(fabric_), trace_(trace) {
    issue(node_, {Op::report});
    issue(queue_, {Op::report});
    issue(node_, {Op::reset});
    issue(queue_, {Op::reset});
}

void Device::bind(const Allocation& object, View initial) {
    expect(!started_ && !(object.range.address % 32), "late or unaligned DDR object");
    check(fabric_.ddr().allocate(object.range, object.writable, initial), object.name);
    totals_.objects.try_emplace(object.range.address);
}
Region Device::local(std::string name, Index size, bool tightly_coupled) {
    expect(!started_, "local layout is fixed after boot");
    const auto offset = (tightly_coupled ? dtcm_ : axi_).add(name, size, true);
    const Region result{(tightly_coupled ? dtcm : axi) + static_cast<Index>(offset.address), size};
    check(node_.memory().allocate(result, 32), name);
    return result;
}
void Device::start() {
    expect(!started_, "device already started");
    started_ = true;
}
void Device::active() const {
    expect(started_ && !halted_, "device is not active");
}
void Device::halt() {
    active();
    ensure(drained() && !in_position_, "unreleased work at HALT");
    issue(node_, {Op::halt});
    halted_ = true;
}
bool Device::drained() {
    return !node_.busy() && !queue_.busy() && node_.events_empty() && node_.attention_empty() &&
           fabric_.windows().idle();
}

void Device::issue(Endpoint& endpoint, Instruction inst) {
    const bool probe = inst.op == Op::report;
    const Route route{endpoint.id(), probe ? 0u : 1u, probe ? 0u : endpoint.next_seq()};
    const auto request = encode_request(route, {&inst, 1});
    auto reception = endpoint.receive(request);
    ++totals_.requests;
    totals_.request_bytes += request.size();
    ++totals_.instructions[{inst.op, inst.fmt}];
    auto response = std::move(reception.reply);
    if (reception.action == Action::dispatch) {
        if (is_dma(inst.op) || inst.op == Op::prefetch || inst.op == Op::flush) {
            check(endpoint.begin_transfer(), "transfer start");
            if (is_dma(inst.op)) {
                const Region local{inst.a[0], inst.a[3]};
                ensure(node_.memory().writable(local).status == Status::hazard,
                       "missing DMA line lock");
                ++totals_.dma_locks_checked;
            } else if (inst.op == Op::flush) {
                const SharedRegion pending{inst.a[2] | (std::uint64_t{inst.a[3]} << 32), inst.a[4]};
                ensure(!visible(pending), "FLUSH bytes visible before completion");
                ++totals_.flush_checks;
            }
            response = endpoint.end_transfer();
        } else response = endpoint.complete();
    }
    ensure(!endpoint.busy(), "batch did not retire");
    const auto reply = decode_response(response, route);
    ensure(reply.has_value(), "invalid device response");
    ++totals_.replies;
    totals_.response_bytes += response.size();
    if (trace_) {
        *trace_ << "{\"request_hex\":\"" << hex(request) << "\",\"response_hex\":\""
                << hex(response) << "\"}\n";
    }
    check({reply->status, reply->detail}, "op=" + std::to_string(static_cast<unsigned>(inst.op)));
    ensure(reply->failed == no_index && reply->completed == 1, "incorrect completion count");
    if (probe) {
        const auto w = endpoint.is_fabric() ? 2u : limits_.pools.axi_bytes;
        const auto h = endpoint.is_fabric() ? limits_.window_bytes : limits_.pools.dtcm_bytes;
        ensure(reply->report == std::array<Index, 5>{static_cast<Index>(State::idle), 0, 0, w, h},
               "unexpected boot report");
    } else ensure(reply->report == std::array<Index, 5>{}, "unexpected response payload");
}

void Device::transfer(Region local, SharedRegion external, bool input) {
    active();
    auto& memory = node_.memory();
    expect(local.size == external.size, "DMA length mismatch");
    check(memory.dma_range(local), "DMA region");
    if (!input) check(memory.readable(local), "STORE source");
    check(fabric_.ddr().check(external, !input), "transfer DDR address");
    auto& usage = std::prev(totals_.objects.upper_bound(external.address))->second;
    const Index window = input ? 0 : 1;
    for (Index done = 0; done < local.size;) {
        const Index n = std::min(local.size - done, limits_.window_bytes);
        const auto addr = external.address + done;
        const auto lo = static_cast<Index>(addr), hi = static_cast<Index>(addr >> 32);
        const auto gen = ++generation_[window];
        if (input) {
            issue(queue_, {Op::prefetch, {window, gen, lo, hi, n}});
            totals_.prefetch_bytes += n;
            usage.reads += n;
            issue(node_, {Op::load, {local.address + done, window, gen, n}});
            totals_.load_bytes += n;
        } else {
            issue(queue_, {Op::reserve, {window, gen, n}});
            issue(node_, {Op::store, {local.address + done, window, gen, n}});
            totals_.store_bytes += n;
            issue(queue_, {Op::flush, {window, gen, lo, hi, n}});
            totals_.flush_bytes += n;
            usage.writes += n;
        }
        ensure(fabric_.windows().state(window) == WindowState::free, "leaked transfer window");
        done += n;
    }
}
void Device::load(Region dst, SharedRegion src) { transfer(dst, src, true); }
void Device::store(SharedRegion dst, Region src) { transfer(src, dst, false); }

void Device::compute(Instruction inst) {
    active();
    expect(is_kernel(inst.op) || is_dot(inst.op) || inst.op == Op::dequantize ||
           inst.op == Op::copy || inst.op == Op::fill, "not a local compute command");
    issue(node_, inst);
}

// Transfer only declared, validated local objects to a typed kernel adapter.
// These temporary host representations mirror the operands in the pool.
// They never contain a DDR tensor or an undeclared vector from another op.
void Device::extension(const std::string& name, std::initializer_list<Operand> operands,
                       const Operation& operation) {
    active();
    expect(!name.empty() && operands.size() && drained() &&
           name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_") == std::string::npos,
           "bad local extension");
    auto& memory = node_.memory();
    std::vector<std::vector<float>> storage;
    std::vector<Output> args;
    storage.reserve(operands.size());
    args.reserve(operands.size());
    for (auto it = operands.begin(); it != operands.end(); ++it) {
        const auto r = it->region;
        expect(!(r.address % 4 || r.size % 4), "unaligned local extension");
        check(memory.writable(r), "local extension range");
        for (auto prior = operands.begin(); prior != it; ++prior)
            expect(!overlaps(prior->region, r), "overlapping extension operands");
        auto& data = storage.emplace_back(r.size / 4, std::numeric_limits<float>::quiet_NaN());
        if (it->access != Access::write) {
            check(memory.readable(r), "local extension input");
            const auto raw = memory.observe(r);
            for (Index j = 0; j < data.size(); ++j) data[j] = read_f32(raw, j);
            totals_.extension_reads += r.size;
        }
        args.emplace_back(data);
    }
    ++totals_.extensions[name];
    if (trace_) {
        *trace_ << "{\"extension\":\"" << name << "\",\"operands\":[";
        for (auto it = operands.begin(); it != operands.end(); ++it) {
            if (it != operands.begin()) *trace_ << ',';
            *trace_ << '[' << it->region.address << ',' << it->region.size << ','
                    << static_cast<unsigned>(it->access) << ']';
        }
        *trace_ << "]}\n";
    }
    try {
        operation(args);
        for (auto it = operands.begin(); it != operands.end(); ++it) {
            if (it->access == Access::read) continue;
            const auto& data = storage.at(it - operands.begin());
            if (std::any_of(data.begin(), data.end(), [](float x) { return !std::isfinite(x); }))
                throw std::domain_error("invalid extension result");
            write_floats(memory, it->region, data);
            totals_.extension_writes += it->region.size;
        }
    } catch (...) {
        for (auto [region, access] : operands)
            if (access != Access::read) memory.invalidate(region);
        throw;
    }
}

void Device::position(Phase phase, Index index, Ticket ticket) {
    active();
    expect(drained() && index == published_ && index < limits_.context, "bad position boundary");
    if (phase == Phase::begin) {
        expect(!in_position_ && ticket > latest_, "duplicate or stale position");
        // Scratch is logically dead at each attempt boundary. Revoke
        // validity without synthesizing bytes or issuing a wire reset.
        auto revoke = [&](const Layout& slots, Index base) {
            for (const auto& obj : slots.entries())
                node_.memory().invalidate({base + static_cast<Index>(obj.range.address), obj.range.size});
        };
        revoke(axi_, axi);
        revoke(dtcm_, dtcm);
    } else {
        expect(in_position_ && ticket == latest_, "unmatched position ticket");
    }
    if (trace_) {
        const auto label = phase == Phase::begin ? "begin" :
                           phase == Phase::discard ? "discard" : "commit";
        *trace_ << "{\"transaction\":\"" << label << "\",\"position\":" << index
                << ",\"ticket\":" << ticket << "}\n";
    }
    in_position_ = phase == Phase::begin;
    latest_ = ticket;
    if (phase == Phase::commit) ++published_;
}

void Device::discard(SharedRegion r) {
    active();
    ensure(drained(), "rollback while a transfer is pending");
    check(fabric_.ddr().discard(r), "discard DDR range");
    ensure(!visible(r), "failed to revoke discarded range");
}
bool Device::visible(SharedRegion r) const { return bool(fabric_.ddr().check(r, false)); }
View Device::observe(SharedRegion r) const {
    check(fabric_.ddr().check(r, false), "DDR checkpoint");
    return fabric_.ddr().observe(r);
}
View Device::observe(Region r) const {
    check(node_.memory().readable(r), "local checkpoint");
    return node_.memory().observe(r);
}
} // namespace siant::qwen::bounded
