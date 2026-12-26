#include "siant/w8a8.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
Region Partition::local(std::string_view id) const {
    for (const auto& binding : locals) if (binding.id == id) return binding.region;
    throw std::logic_error("missing local allocation");
}

namespace {
constexpr std::uint32_t align(std::uint32_t n, std::uint32_t a = 32) {
    return (n + a - 1) & ~(a - 1);
}

void place(Partition& p, const W8Plan& plan, const Hardware& hw) {
    const auto buffer = plan.tile_rows * width;
    const bool pipeline = plan.workload.pipeline;
    const auto activation = plan.workload.replan ? (pipeline ? 2u : 1u) * buffer : 0x20000;
    const auto scale = activation + width;
    const auto u = scale + align(4 * p.rows);
    const auto output = plan.workload.replan ? u + 32 : std::max(0x28000u, u + 32);
    p.locals = {
        {"A", {axi, buffer}, 32}, {"X", {axi + activation, width}, 32},
        {"S", {axi + scale, 4 * p.rows}, 32}, {"U", {axi + u, 4}, 32},
        {"D", {dtcm, 4 * p.rows}, 4}, {"Y", {axi + output, 4 * p.rows}, 32}
    };
    if (pipeline) p.locals.push_back({"B", {axi + buffer, buffer}, 32});
    Memory check(hw.pools, false);
    for (const auto& binding : p.locals) {
        const auto region = binding.region;
        if (!check.allocate(region, binding.alignment))
            throw std::invalid_argument("node pool cannot fit W8A8 layout including alignment");
        if (region.address >= dtcm) {
            p.peak_dtcm += binding.occupied();
            p.high_dtcm = std::max(p.high_dtcm, region.address - dtcm + binding.occupied());
        } else {
            p.peak_axi += binding.occupied();
            p.high_axi = std::max(p.high_axi, region.address - axi + binding.occupied());
        }
    }
}

struct Ticket {
    std::uint32_t id, generation, size;
};

// Each row partition has independent endpoint sequences. Parallel steps add
// both predecessors to the next step. A local buffer and the window that
// delivered it have separate lifetimes.
class Planner {
public:
    Planner(W8Plan& plan, const Partition& partition)
        : plan_(plan), p_(partition), pipeline_(plan.workload.pipeline),
          blocks_((p_.rows + plan.tile_rows - 1) / plan.tile_rows) {}

    void emit() {
        prepare("X", plan_.x, 0);
        prepare("S", {plan_.s.address + 4 * p_.first, p_.rows * 4}, pipeline_ ? 1 : 0);
        prepare("U", plan_.u, 0);
        if (pipeline_) emit_pipeline();
        else emit_serial();
        const auto y = plan_.y.address + 4 * p_.first;
        auto flush = Instruction{Op::flush, {result_.id, result_.generation,
            static_cast<std::uint32_t>(y), static_cast<std::uint32_t>(y >> 32), result_.size}};
        append(true, {flush});
    }

private:
    std::uint32_t append(bool fabric, std::vector<Instruction> program,
                         std::optional<std::uint32_t> block = {}) {
        const auto id = static_cast<std::uint8_t>((fabric ? 0x80 : 0) + p_.node);
        plan_.batches.push_back({id, std::move(program), predecessors_, block});
        return static_cast<std::uint32_t>(plan_.batches.size());
    }
    Ticket acquire(std::uint32_t slot, std::uint32_t size) {
        return {p_.node * (pipeline_ ? 2u : 1u) + slot, ++generation_[slot], size};
    }
    Instruction prefetch(Ticket ticket, std::uint64_t address) {
        return {Op::prefetch, {ticket.id, ticket.generation, static_cast<std::uint32_t>(address),
                              static_cast<std::uint32_t>(address >> 32), ticket.size}};
    }
    Instruction load(std::uint32_t address, Ticket ticket, bool async) {
        return {async ? Op::load_async : Op::load,
                {address, ticket.id, ticket.generation, ticket.size, async ? 1u : 0u}};
    }
    void prepare(std::string_view id, SharedRegion region, std::uint32_t slot) {
        const auto ticket = acquire(slot, region.size);
        predecessors_ = {append(true, {prefetch(ticket, region.address)})};
        predecessors_ = {append(false, {load(p_.local(id).address, ticket, false)})};
    }
    std::uint32_t rows(std::uint32_t block) const {
        return std::min(plan_.tile_rows, p_.rows - block * plan_.tile_rows);
    }
    std::uint32_t buffer(std::uint32_t block) const {
        return p_.local(pipeline_ && block % 2 ? "B" : "A").address;
    }
    std::uint32_t fetch_weight(std::uint32_t block) {
        auto ticket = acquire(pipeline_ ? block % 2 : 0, width * rows(block));
        weights_.push_back(ticket);
        auto start = plan_.w.address + std::uint64_t{p_.first + block * plan_.tile_rows} * width;
        return append(true, {prefetch(ticket, start)}, block);
    }
    Instruction gemv(std::uint32_t block) {
        const auto dest = p_.local("D").address + 4 * block * plan_.tile_rows;
        return {Op::gemv, {dest, buffer(block), p_.local("X").address, rows(block), width}, 2};
    }
    Instruction restore() {
        return {Op::dequantize, {p_.local("Y").address, p_.local("D").address,
                p_.local("S").address, 1, p_.rows, p_.local("U").address}, 3};
    }
    std::uint32_t reserve() {
        // For an odd block count the final LOAD uses A; reserve B instead.
        result_ = acquire(pipeline_ ? blocks_ % 2 : 0, p_.rows * 4);
        return append(true, {{Op::reserve, {result_.id, result_.generation, result_.size}}});
    }
    Instruction store() const {
        return {Op::store, {p_.local("Y").address, result_.id, result_.generation, result_.size}};
    }
    void emit_pipeline() {
        predecessors_ = {fetch_weight(0)};
        auto second = fetch_weight(1);
        auto first_load = append(false, {load(buffer(0), weights_[0], false)}, 0);
        predecessors_ = {second, first_load};
        for (std::uint32_t block = 0; block + 1 < blocks_; ++block) {
            auto control = block + 2 < blocks_ ? fetch_weight(block + 2) : reserve();
            auto compute = append(false, {load(buffer(block + 1), weights_[block + 1], true),
                                           gemv(block), {Op::wait, {1}}}, block);
            predecessors_ = {control, compute};
        }
        predecessors_ = {append(false, {gemv(blocks_ - 1), restore(), store()}, blocks_ - 1)};
    }
    void emit_serial() {
        for (std::uint32_t block = 0; block < blocks_; ++block) {
            predecessors_ = {fetch_weight(block)};
            predecessors_ = {append(false, {load(buffer(block), weights_[block], false),
                                             gemv(block)}, block)};
        }
        predecessors_ = {reserve()};
        predecessors_ = {append(false, {restore(), store()})};
    }

    W8Plan& plan_;
    const Partition& p_;
    bool pipeline_;
    std::uint32_t blocks_;
    std::vector<std::uint32_t> predecessors_;
    std::array<std::uint32_t, 2> generation_{};
    std::vector<Ticket> weights_;
    Ticket result_{};
};
} // namespace

W8Plan make_plan(Workload options, const Hardware& hw) {
    const auto nodes = options.nodes, m = options.rows;
    if ((nodes != 1 && nodes != 2 && nodes != 4 && nodes != 8) || (m != 4096 && m != 4099))
        throw std::invalid_argument("W8A8 supports 1/2/4/8 nodes and 4096 or 4099 rows");
    const auto buffers = options.pipeline ? 2u : 1u;
    if (hw.storage.windows < nodes * buffers || hw.records < (options.pipeline ? 3 : 2))
        throw std::invalid_argument("insufficient windows or records per MCU for W8A8 schedule");
    const auto largest = (m + nodes - 1) / nodes;
    const auto fixed = width + 2 * align(4 * largest) + 32;
    if (hw.pools.axi_bytes <= fixed || hw.pools.dtcm_bytes < 4 * largest ||
        hw.storage.window_bytes < std::max(width, 4 * largest))
        throw std::invalid_argument("W8A8 activations and output do not fit");
    W8Plan plan{};
    plan.workload = options;
    plan.tile_rows = options.replan ? std::min({16u, hw.storage.window_bytes / width,
                                  (hw.pools.axi_bytes - fixed) / (width * buffers)}) : 16;
    if (!plan.tile_rows || hw.storage.window_bytes < plan.tile_rows * width)
        throw std::invalid_argument("W8A8 weight tile does not fit the window");
    plan.w = {0, m * width};
    plan.x = {plan.w.size, width};
    plan.s = {plan.w.size + width, 4 * m};
    const auto u = align(plan.w.size + width + plan.s.size);
    plan.u = {u, 4};
    plan.y = {align(u + 4, 4096), 4 * m};
    if (hw.storage.ddr_bytes < plan.y.address + plan.y.size)
        throw std::invalid_argument("W8A8 DDR output exceeds capacity");
    for (std::uint32_t i = 0; i < nodes; ++i) {
        const auto first = i * m / nodes, end = (i + 1) * m / nodes;
        Partition p{i, first, end - first, {}};
        place(p, plan, hw);
        Planner(plan, p).emit();
        plan.partitions.push_back(std::move(p));
    }
    return plan;
}
} // namespace siant
