#include "norm_plan.hpp"
#include <array>
#include <stdexcept>

namespace siant::llama {
// Short diagnostic only. Quantization is deliberately serialized with the
// first weight transfer. All later asynchronous overlap remains intact.
Program sync_plan_step(const Layout& layout, const Hardware& hw, Size p, Size token,
                       std::span<const Size> generations) {
    if (p >= 16) throw std::invalid_argument("first-weight study limited to 16 positions");
#ifdef LOCAL_NORM
    auto plan = norm_plan_step(layout,hw,p,token,generations);
#else
    auto plan = plan_step(layout,hw,p,token,generations);
#endif
    auto require = [](bool valid) {
        if (!valid) throw std::logic_error("unexpected first weight sequence");
    };
    std::array<Size,4> count{};
    for (Size i = 0; i < plan.batches.size(); ++i) {
        auto& b = plan.batches[i];
        auto& r = b.records;
        bool activation = false;
        for (const auto& op : r)
            if (op.op == Op::quantize) activation = true;
        if (!activation) continue;
        const Size owner = b.endpoint;
        const auto& stage = plan.marks.at(i).stage;
        const bool down = stage == "down_proj";
        require(owner < 4 && (stage == "q_proj" || stage == "o_proj" || stage == "gate_proj" ||
                              stage == "up_proj" || down || stage == "lm_head"));
        const Size k = down ? 1536 : 576;
        require(r.size() == 4 && r[0].op == Op::load && r[0].a[0] == layout.local("X").address &&
                r[0].a[1] == owner && r[0].a[3] == 4*k && r[1].op == Op::load_async &&
                r[1].a[0] == layout.local("W").address && r[1].a[1] == 4+owner &&
                r[1].a[3] == (down ? 64512u : 65088u) && r[1].a[4] == 1 &&
                r[2] == Instruction{Op::quantize,{layout.local("codes").address,
                                     layout.local("X").address,layout.local("U").address,1,k},2} &&
                r[3] == Instruction{Op::wait,{1}});
        r[1].op = Op::load;
        r[1].a[4] = 0;
        r.pop_back();
        ++count[owner];
    }
    for (auto n : count) require(n == 121);
    return plan;
}
} // namespace siant::llama
