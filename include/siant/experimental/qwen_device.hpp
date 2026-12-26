#pragma once
#include "siant/endpoint.hpp"
#include "siant/experimental/qwen.hpp"

#include <iosfwd>
#include <map>
#include <string>

namespace siant::qwen::bounded {
// A serialized, numeric experiment. Transport uses actual v0.1 endpoints.
// Missing numerical operations are separately identified local extensions.
// No time, rate or deployability follows from this interface.
struct Limits {
    Index context = 512;
    std::uint64_t ddr_bytes = 1ull << 30;
    Pools pools{};
    Index window_bytes = 65536;
    void validate() const;
};
struct Allocation {
    std::string name;
    SharedRegion range;
    bool writable;
};
class Layout {
public:
    explicit Layout(std::uint64_t capacity) : capacity_(capacity) {}
    SharedRegion add(std::string name, Index size, bool writable);
    std::uint64_t size() const { return used_; }
    const std::vector<Allocation>& entries() const { return objects_; }
private:
    std::uint64_t capacity_, used_ = 0;
    std::vector<Allocation> objects_;
};
SharedRegion part(SharedRegion object, Index offset, Index size);
Region part(Region object, Index offset, Index size);

struct Totals {
    struct Traffic { std::uint64_t reads = 0, writes = 0; };
    std::map<std::uint64_t, Traffic> objects;
    std::uint64_t requests = 0, replies = 0, request_bytes = 0, response_bytes = 0;
    std::uint64_t prefetch_bytes = 0, flush_bytes = 0, load_bytes = 0, store_bytes = 0;
    std::uint64_t dma_locks_checked = 0, flush_checks = 0;
    std::uint64_t extension_reads = 0, extension_writes = 0;
    std::map<std::pair<Op, Index>, std::uint64_t> instructions;
    std::map<std::string, std::uint64_t> extensions;
    std::uint64_t traffic() const { return prefetch_bytes + flush_bytes; }
};
enum class Access { read, write, update };
enum class Phase { begin, discard, commit };
struct Operand { Region region; Access access; };
using Operation = std::function<void(std::span<Output>)>;

class Device {
public:
    explicit Device(Limits limits = {}, std::ostream* trace = nullptr);
    Device(const Device&) = delete;
    Device& operator=(const Device&) = delete;

    // Boot and diagnostics are distinct from execution. Immutable objects
    // are loaded once. The input, not its address, supplies the initial bytes.
    void bind(const Allocation& object, View initial = {});
    Region local(std::string name, Index size, bool tightly_coupled = false);
    void start();
    void halt();
    void load(Region dst, SharedRegion src);
    void store(SharedRegion dst, Region src);
    void compute(Instruction op);
    void extension(const std::string& name, std::initializer_list<Operand> operands,
                   const Operation& operation);
    void discard(SharedRegion range);
    void position(Phase phase, Index index, Ticket ticket);
    bool visible(SharedRegion range) const;
    View observe(SharedRegion range) const;
    View observe(Region range) const;
    bool drained();
    const Totals& totals() const { return totals_; }
    const Layout& axi_objects() const { return axi_; }
    const Layout& dtcm_objects() const { return dtcm_; }
    const Limits& limits() const { return limits_; }
private:
    void active() const;
    void issue(Endpoint& endpoint, Instruction command);
    void transfer(Region local, SharedRegion external, bool input);
    const Limits limits_;
    Layout axi_, dtcm_;
    Fabric fabric_;
    Endpoint node_, queue_;
    Index generation_[2]{};
    bool started_ = false, halted_ = false;
    bool in_position_ = false;
    Index published_ = 0;
    Ticket latest_ = 0;
    Totals totals_;
    std::ostream* trace_;
};
} // namespace siant::qwen::bounded
