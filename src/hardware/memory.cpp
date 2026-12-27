#include "siant/memory.hpp"

#include <algorithm>
#include <cstring>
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
    // Search the byte map for actual gaps, even when an unrelated earlier
    // instruction is pending. A pending write covers only its own subrange.
    const auto* start = it->second.valid.data() + (r.address - it->first);
    std::size_t offset = 0;
    while (offset < r.size) {
        const auto* gap = static_cast<const std::uint8_t*>(
            std::memchr(start + offset, 0, r.size - offset));
        if (!gap) break;
        offset = static_cast<std::size_t>(gap - start);
        const auto addr = r.address + static_cast<std::uint32_t>(offset);
        const auto prior = std::find_if(pending.begin(), pending.end(),
                                        [addr](auto p) { return contains(p, addr); });
        if (prior == pending.end()) return {Status::hazard, addr};
        // contains() guarantees progress. Use differences to avoid overflow
        // when a supplied pending span extends past the end of the read.
        offset += std::min<std::size_t>(r.size - offset, prior->size - (addr - prior->address));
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
    auto* start = it->second.valid.data() + (r.address - it->first);
    // Reusing an already valid tile still overwrites its payload. Only the
    // validity map and its counter can be left untouched.
    if (!std::memchr(start, value ? 0 : 1, r.size)) return;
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
