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

Check Memory::allocate(Region r, std::uint32_t alignment) {
    if (alignment != 1 && alignment != 4 && alignment != 32)
        return {Status::align, alignment};
    if (r.address % alignment) return {Status::align, alignment};
    if (!r.size || r.size > UINT32_MAX - (alignment - 1)) return {Status::range, r.address};
    Region occupied{r.address, (r.size + alignment - 1) & ~(alignment - 1)};
    if (!fits(occupied, axi, pools_.axi_bytes) && !fits(occupied, dtcm, pools_.dtcm_bytes))
        return {Status::range, r.address};
    const auto next = objects_.lower_bound(r.address);
    if (next != objects_.end() && contains(occupied, next->first))
        return {Status::hazard, next->first};
    if (next != objects_.begin()) {
        const auto prev = std::prev(next);
        if (r.address - prev->first < prev->second.reserved)
            return {Status::hazard, r.address};
    }
    objects_.emplace(r.address, Object{Bytes(numeric_ ? r.size : 0),
                                       Bytes(r.size), occupied.size});
    return {};
}

Memory::Objects::const_iterator Memory::find(Region r) const {
    auto it = objects_.upper_bound(r.address);
    if (it == objects_.begin()) return objects_.end();
    --it;
    return fits(r, it->first, it->second.valid.size()) ? it : objects_.end();
}

Check Memory::writable(Region r) const {
    if (find(r) == objects_.end()) return {Status::range, r.address};
    for (auto held : locks_)
        if (overlaps(held, r)) return {Status::hazard, std::max(r.address, held.address)};
    return {};
}

Check Memory::dma_range(Region r) const {
    if ((r.address >> 24) != 1) return {Status::range, r.address};
    if (r.address % 32) return {Status::align, 32};
    if (auto c = writable(r); !c) return c;
    const auto it = find(r);
    if (!fits(cache_lines(r), it->first, it->second.reserved)) return {Status::range, r.address};
    return {};
}

Check Memory::lock(Region r) {
    if (auto c = dma_range(r); !c) return c;
    locks_.push_back(cache_lines(r));
    return {};
}

void Memory::unlock(Region r) {
    if (std::erase(locks_, cache_lines(r)) != 1)
        throw std::logic_error("DMA does not own this cache line");
}

Check Memory::write(Region r, View bytes) {
    if (auto c = writable(r); !c) return c;
    if (numeric_) {
        if (bytes.size() != r.size) return {Status::range, r.address};
        auto it = std::prev(objects_.upper_bound(r.address));
        std::copy(bytes.begin(), bytes.end(), it->second.data.begin() + (r.address - it->first));
    }
    set_valid(r, true);
    return {};
}

Check Memory::readable(Region r, std::span<const Region> pending) const {
    if (auto c = writable(r); !c) return c;
    const auto it = find(r);
    for (auto prior : pending)
        if (fits(r, prior.address, prior.size)) return {};
    if (pending.empty()) {
        auto first = it->second.valid.begin() + (r.address - it->first);
        auto missing = std::find(first, first + r.size, 0);
        if (missing != first + r.size)
            return {Status::hazard, r.address + static_cast<std::uint32_t>(missing - first)};
        return {};
    }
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
    auto start = it->second.valid.begin() + (r.address - it->first);
    valid_bytes_ -= std::count(start, start + r.size, 1);
    if (value) valid_bytes_ += r.size;
    std::fill_n(start, r.size, value);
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
    locks_.clear();
    valid_bytes_ = 0;
    for (auto& [_, obj] : objects_) std::fill(obj.valid.begin(), obj.valid.end(), false);
}

void Memory::invalidate(Region r) {
    if (writable(r)) set_valid(r, false);
}

View Memory::observe(Region r) const {
    if (!numeric_ || !readable(r)) return {};
    const auto it = find(r);
    return View(it->second.data).subspan(r.address - it->first, r.size);
}
} // namespace siant
