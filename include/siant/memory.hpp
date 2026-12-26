#pragma once

#include "siant/wire.hpp"

#include <map>

namespace siant {
constexpr std::uint32_t axi = 0x01000000;
constexpr std::uint32_t dtcm = 0x02000000;
struct Pools {
    std::uint32_t axi_bytes = 256 * 1024, dtcm_bytes = 96 * 1024;
};
struct Region {
    std::uint32_t address, size;
    bool operator==(const Region&) const = default;
};
constexpr bool overlaps(Region a, Region b) {
    return a.address < b.address ? b.address - a.address < a.size
                                 : a.address - b.address < b.size;
}
constexpr Region cache_lines(Region r) {
    return {r.address, (r.size + 31u) & ~31u}; // called only for bounded, aligned AXI ranges
}

// Per-node logical SRAM. An object is an allocation boundary even if the next
// object immediately follows it. No backing tensor values are kept in Timing.
class Memory {
public:
    explicit Memory(Pools pools = {}, bool numeric = true);
    Pools pools() const { return pools_; }
    bool numeric() const { return numeric_; }
    Check allocate(Region region, std::uint32_t alignment = 1);
    Check writable(Region region) const;
    Check write(Region region, View bytes);
    Check readable(Region region, std::span<const Region> pending = {}) const;
    Check can_copy(std::uint32_t dest, Region src, std::span<const Region> pending = {}) const;
    Check fill(Region region, std::uint8_t byte);
    Check copy(std::uint32_t dest, Region src);
    Check dma_range(Region region) const;
    Check lock(Region region);
    void unlock(Region region);
    void reset();
    void invalidate(Region region);
    std::size_t valid_bytes() const { return valid_bytes_; }
    // Verification only. An empty view means unavailable or invalid.
    View observe(Region region) const;

private:
    struct Object {
        Bytes data;
        Bytes valid;
        std::uint32_t reserved;
    };
    using Objects = std::map<std::uint32_t, Object>;
    Objects::const_iterator find(Region region) const;
    void set_valid(Region region, bool value);
    Pools pools_;
    bool numeric_;
    std::size_t valid_bytes_ = 0;
    Objects objects_;
    std::vector<Region> locks_;
};
} // namespace siant
