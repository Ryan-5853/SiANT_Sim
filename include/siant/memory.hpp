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
};

// Per-node logical SRAM. An object is an allocation boundary even if the next
// object immediately follows it. No backing tensor values are kept in Timing.
class Memory {
public:
    explicit Memory(Pools pools = {}, bool numeric = true);
    Pools pools() const { return pools_; }
    Check allocate(Region region);
    Check writable(Region region) const;
    Check readable(Region region, std::span<const Region> pending = {}) const;
    Check can_copy(std::uint32_t dest, Region src, std::span<const Region> pending = {}) const;
    Check fill(Region region, std::uint8_t byte);
    Check copy(std::uint32_t dest, Region src);
    void reset();
    void invalidate(Region region);
    std::size_t valid_bytes() const;
    // Verification only. An empty view means unavailable or invalid.
    View observe(Region region) const;

private:
    struct Object {
        Bytes data;
        std::vector<bool> valid;
    };
    using Objects = std::map<std::uint32_t, Object>;
    Objects::const_iterator find(Region region) const;
    void set_valid(Region region, bool value);
    Pools pools_;
    bool numeric_;
    Objects objects_;
};
} // namespace siant
