#pragma once

#include "siant/memory.hpp"

namespace siant {
struct SharedRegion {
    std::uint64_t address;
    std::uint32_t size;
};
struct Storage {
    std::uint64_t ddr_bytes = 1ull << 30;
    std::uint32_t windows = 8, window_bytes = 65536;
};

// Host-side allocation table. Only objects are backed, not the entire DDR.
// Readonly inputs retain their data over RESET. Outputs begin invalid.
class Ddr {
public:
    Ddr(std::uint64_t capacity, bool numeric) : capacity_(capacity), numeric_(numeric) {}
    Check allocate(SharedRegion r, bool writable, View initial = {});
    Check check(SharedRegion r, bool write) const;
    View observe(SharedRegion r) const;
    // Host setup / rollback only. These operate on mutable DDR objects and
    // are never exposed through the MCU-facing Windows interface.
    Check load_input(SharedRegion r, View bytes);
    Check discard(SharedRegion r);
    void reset();
private:
    friend class Fabric;
    struct Object {
        bool writable;
        Bytes bytes;
        std::vector<bool> valid;
    };
    void commit(SharedRegion r, View data);
    void invalidate(SharedRegion r);
    std::uint64_t capacity_;
    bool numeric_;
    std::map<std::uint64_t, Object> objects_;
};

enum class WindowState {
    free, filling, input_ready, reading, output_reserved, writing,
    output_ready, draining, poisoned
};
struct Window {
    WindowState state = WindowState::free;
    std::uint32_t generation = 0, length = 0;
    std::uint8_t owner = 0;
    Bytes data;
    SharedRegion ddr{};
    Route active_route{};
    Instruction active_command{};
    const Memory* active_memory = nullptr; // identity only, never serialized
};

// Diagnostic snapshot. No payload or mutable device state crosses this API.
struct HeldWindow {
    std::uint32_t index, generation;
    Route holder;
};

// MCU-facing interface. This type has no references to DDR or Host buffers.
class Windows {
public:
    Check check_dma(Route route, const Instruction& dma) const;
    Check start_dma(Route route, const Instruction& dma, Memory& memory);
    Check finish_dma(Route route, const Instruction& dma, Memory& memory, Check outcome = {});
    WindowState state(std::uint32_t index) const;
    std::vector<HeldWindow> held() const;
    bool idle() const;
    bool busy() const;

private:
    friend class Fabric;
    explicit Windows(Storage spec, bool numeric) : spec_(spec), numeric_(numeric) {}
    const Window& lookup(std::uint32_t index) const;
    Storage spec_;
    bool numeric_;
    std::uint32_t epoch_ = 0;
    std::map<std::uint32_t, Window> table_;
};

class Fabric {
public:
    explicit Fabric(Storage spec = {}, bool numeric = true);
    Ddr& ddr() { return ddr_; }
    const Ddr& ddr() const { return ddr_; }
    Windows& windows() { return windows_; }
    Storage spec() const { return windows_.spec_; }
    std::uint32_t epoch() const { return windows_.epoch_; }
    Check reset(std::uint32_t epoch);
    Check validate(Route route, const Instruction& command) const;
    Check begin(Route route, const Instruction& command);
    Check finish(Route route, const Instruction& command, Check outcome = {});

private:
    Ddr ddr_;
    Windows windows_;
};
} // namespace siant
