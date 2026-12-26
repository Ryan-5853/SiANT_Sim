#include "siant/memory.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
namespace {
bool fits(Region r, std::uint32_t base, std::size_t capacity) {
    return r.address >= base && r.size && r.size <= capacity &&
           r.address - base <= capacity - r.size;
}
bool contains(Region r, std::uint32_t address) {
    return address >= r.address && address - r.address < r.size;
}
} // namespace

Memory::Memory(Pools pools, bool numeric) : pools_(pools), numeric_(numeric) {
    if (!pools.axi_bytes || !pools.dtcm_bytes || pools.axi_bytes > Pools{}.axi_bytes ||
        pools.dtcm_bytes > Pools{}.dtcm_bytes)
        throw std::invalid_argument("pool exceeds STM32H723 memory budget");
}

Check Memory::allocate(Region r) {
    if (!fits(r, axi, pools_.axi_bytes) && !fits(r, dtcm, pools_.dtcm_bytes))
        return {Status::range, r.address};
    const auto next = objects_.lower_bound(r.address);
    if (next != objects_.end() && contains(r, next->first))
        return {Status::hazard, next->first};
    if (next != objects_.begin()) {
        const auto prev = std::prev(next);
        if (r.address - prev->first < prev->second.valid.size())
            return {Status::hazard, r.address};
    }
    objects_.emplace(r.address, Object{Bytes(numeric_ ? r.size : 0), std::vector<bool>(r.size)});
    return {};
}

Memory::Objects::const_iterator Memory::find(Region r) const {
    auto it = objects_.upper_bound(r.address);
    if (it == objects_.begin()) return objects_.end();
    --it;
    return fits(r, it->first, it->second.valid.size()) ? it : objects_.end();
}

Check Memory::writable(Region r) const {
    return find(r) == objects_.end() ? Check{Status::range, r.address} : Check{};
}

Check Memory::readable(Region r, std::span<const Region> pending) const {
    const auto it = find(r);
    if (it == objects_.end()) return {Status::range, r.address};
    for (std::uint32_t i = 0; i < r.size; ++i) {
        const auto addr = r.address + i;
        if (it->second.valid[addr - it->first]) continue;
        if (std::none_of(pending.begin(), pending.end(), [addr](auto p) { return contains(p, addr); }))
            return {Status::hazard, addr};
    }
    return {};
}

Check Memory::can_copy(std::uint32_t dest, Region src, std::span<const Region> pending) const {
    if (const auto c = writable({dest, src.size}); !c) return c;
    if (const auto c = writable(src); !c) return c;
    if (contains(src, dest) || contains({dest, src.size}, src.address))
        return {Status::hazard, std::max(dest, src.address)};
    return readable(src, pending);
}

void Memory::set_valid(Region r, bool value) {
    const auto it = std::prev(objects_.upper_bound(r.address));
    std::fill_n(it->second.valid.begin() + (r.address - it->first), r.size, value);
}

Check Memory::fill(Region r, std::uint8_t byte) {
    if (const auto c = writable(r); !c) return c;
    if (numeric_) {
        auto it = std::prev(objects_.upper_bound(r.address));
        std::fill_n(it->second.data.begin() + (r.address - it->first), r.size, byte);
    }
    set_valid(r, true);
    return {};
}

Check Memory::copy(std::uint32_t dest, Region src) {
    if (const auto c = can_copy(dest, src); !c) return c;
    if (numeric_) {
        const auto data = observe(src);
        auto it = std::prev(objects_.upper_bound(dest));
        std::copy(data.begin(), data.end(), it->second.data.begin() + (dest - it->first));
    }
    set_valid({dest, src.size}, true);
    return {};
}

void Memory::reset() {
    for (auto& [_, obj] : objects_) std::fill(obj.valid.begin(), obj.valid.end(), false);
}

void Memory::invalidate(Region r) {
    if (writable(r)) set_valid(r, false);
}

std::size_t Memory::valid_bytes() const {
    std::size_t total = 0;
    for (const auto& [_, obj] : objects_)
        total += std::count(obj.valid.begin(), obj.valid.end(), true);
    return total;
}

View Memory::observe(Region r) const {
    if (!numeric_ || !readable(r)) return {};
    const auto it = find(r);
    return View(it->second.data).subspan(r.address - it->first, r.size);
}
} // namespace siant
