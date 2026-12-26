#include "siant/llama.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <stdexcept>

namespace siant::llama {
namespace {
using Wide = std::uint64_t;
constexpr Wide align(Wide bytes) { return (bytes + 31) / 32 * 32; }
Size narrow(Wide n) {
    if (!n || n > UINT32_MAX) throw std::invalid_argument("invalid Llama tensor length");
    return static_cast<Size>(n);
}

class Allocator {
public:
    Allocator(Layout& target, const Hardware& hw)
        : layout_(target), model_(target.model), hw_(hw), memory_(hw.pools, false) {}

    void allocate() {
        const auto& m = model_;
        matrix("model.embed_tokens.weight", m.vocabulary, m.hidden, true);
        const Size kv = m.kv_heads * m.dim;
        Size norm = 0;
        for (Size layer = 0; layer < m.layers; ++layer) {
            const auto prefix = layer_name(layer, "");
            add(prefix + "input_layernorm.weight", Role::norm, 1, m.hidden, Type::f32, norm++);
            matrix(prefix + "self_attn.q_proj.weight", m.hidden, m.hidden);
            matrix(prefix + "self_attn.k_proj.weight", kv, m.hidden);
            matrix(prefix + "self_attn.v_proj.weight", kv, m.hidden);
            matrix(prefix + "self_attn.o_proj.weight", m.hidden, m.hidden);
            add(prefix + "post_attention_layernorm.weight", Role::norm, 1, m.hidden, Type::f32, norm++);
            matrix(prefix + "mlp.gate_proj.weight", m.intermediate, m.hidden);
            matrix(prefix + "mlp.up_proj.weight", m.intermediate, m.hidden);
            matrix(prefix + "mlp.down_proj.weight", m.hidden, m.intermediate);
        }
        add("model.norm.weight", Role::norm, 1, m.hidden, Type::f32, norm);
        layout_.image_bytes = layout_.ddr_bytes;
        add("rope", Role::rotation, m.capacity, m.dim);
        for (auto id : {"Kcache", "Vcache"})
            add(id, Role::cache, m.layers * m.kv_heads * m.capacity, m.dim);
        for (auto id : {"input", "u", "o", "down", "final"})
            add(id, Role::scratch, 1, m.hidden);
        // A DDR output slice has exactly one publishing Fabric endpoint.
        // The final normalizer already has its own "final" destination.
        if (layout_.options.norms != NormPolicy::stream)
            for (Size owner = 1; owner < std::min(2 * m.layers, layout_.options.nodes); ++owner)
                add("u." + std::to_string(owner), Role::scratch, 1, m.hidden);
        for (auto id : {"gate", "up", "product"})
            add(id, Role::scratch, 1, m.intermediate);
        add("logits", Role::scratch, 1, m.vocabulary);
        // Each per-layer checkpoint is a committed slice of the actual
        // device data path. Scratch is invalidated before the next position.
        for (Size layer = 0; layer < m.layers; ++layer) {
            for (auto id : {"q", "q_rope", "heads", "h", "x"})
                add(layer_name(layer, id), Role::scratch, 1, m.hidden);
            for (auto id : {"k_raw", "v"})
                add(layer_name(layer, id), Role::scratch, 1, kv);
        }
        if (layout_.ddr_bytes > hw_.storage.ddr_bytes)
            throw std::invalid_argument("insufficient DDR: decoder requires " +
                std::to_string(layout_.ddr_bytes) + " bytes, short by " +
                std::to_string(layout_.ddr_bytes - hw_.storage.ddr_bytes) + " bytes");
        local_memory();
    }

private:
    void add(std::string label, Role role, Size rows, Size columns, Type type = Type::f32,
             Size ordinal = 0) {
        const Wide stride = type == Type::f32 ? Wide{columns} * 4 :
                            type == Type::i8 ? columns : columns / 2 + columns % 2;
        auto bytes = narrow(stride * rows);
        const Wide start = layout_.ddr_bytes;
        if (!layout_.indices.emplace(label, layout_.tensors.size()).second)
            throw std::logic_error("repeated tensor " + label);
        layout_.tensors.push_back({std::move(label), role, type, rows, columns,
                                   ordinal, {start, bytes}});
        layout_.ddr_bytes += align(bytes);
    }

    void matrix(std::string label, Size rows, Size columns, bool embedding = false) {
        const auto type = !model_.quantized() ? Type::f32 :
                          model_.precision == Precision::w4a8 && !embedding ? Type::i4 : Type::i8;
        add(label, Role::matrix, rows, columns, type, ++ordinal_);
        if (model_.quantized()) add(label + ".scale", Role::scale, 1, rows, Type::f32, ordinal_);
    }

    void bind(std::string id, Size bytes, bool dma = true) {
        auto& cursor = dma ? layout_.peak_axi : layout_.peak_dtcm;
        const auto occupied = narrow(align(bytes));
        const Region r{(dma ? axi : dtcm) + cursor, bytes};
        if (!memory_.allocate(r, 32)) throw std::invalid_argument("local pool cannot fit " + id);
        layout_.locals.push_back({std::move(id), r, occupied});
        cursor += occupied;
    }

    void local_memory() {
        const auto& m = model_;
        const auto& opt = layout_.options;
        const auto window = hw_.storage.window_bytes;
        const auto full = std::max(m.hidden, m.intermediate);
        const auto tile = std::min(opt.tile_rows, std::max(full, m.vocabulary));
        const auto history = 4 * opt.block * m.dim;
        const auto group = m.group() * m.dim * 4;
        if (window < std::max(4 * full, history))
            throw std::invalid_argument("window cannot fit a full activation or KV block");
        Size weights = 0, unpacked = 0, output = 0;
        for (const auto& t : layout_.tensors) {
            if (t.role != Role::matrix) continue;
            auto rows = std::min({t.rows, tile, window / t.stride(), window / 4});
            if (t.type == Type::i4) rows = std::min(rows, 65536u / t.columns);
            if (!rows) throw std::invalid_argument("no room for a matrix row");
            weights = std::max(weights, rows * t.stride());
            if (t.type == Type::i4) unpacked = std::max(unpacked, rows * t.columns);
            output = std::max(output, rows);
        }
        bind("W", weights);
        if (opt.grouped()) bind("W_next", weights);
        bind("X", full * 4);
        bind("G", full * 4);
        bind("Y", std::max(full, output) * 4);
        bind("Q", group);
        bind("K", history);
        bind("V", history);
        bind("P", m.dim * 4);
        bind("heads", group);
        bind("state", m.group() * (m.dim + 2) * 4, false);
        if (m.quantized()) {
            bind("S", (opt.grouped() ? std::max(full, output) : output) * 4);
            bind("codes", full, false);
            bind("U", 4, false);
        }
        if (unpacked) bind("decoded", unpacked, false);
        if (opt.norms == NormPolicy::resident) {
            // Equal-sized pools on all nodes. Charge the unused final slot
            // too when the number of gains is not a multiple of node count.
            const auto start = layout_.peak_axi;
            const auto slots = (2 * m.layers + opt.nodes) / opt.nodes;
            for (Size slot = 0; slot < slots; ++slot)
                bind("resident_norm." + std::to_string(slot), 4 * m.hidden);
            layout_.norm_reserved_bytes = layout_.peak_axi - start;
        }
    }

    Layout& layout_;
    const Model& model_;
    const Hardware& hw_;
    Memory memory_;
    Size ordinal_ = 0;
};

float synthetic(const Model& model, Size b, Size i, Size j) {
    if (model.id == "tiny-zero") {
        if (b != 1 || i % model.hidden != j) return 0;
        return i < model.hidden ? 1.0f : -1.0f;
    }
    const int value = static_cast<int>((17 * i + 13 * j + 7 * b + i * j) % 31) - 15;
    return static_cast<float>(value) / 128;
}

void emit(Bytes& bytes, float v) {
    const auto data = f32_bytes(v);
    bytes.insert(bytes.end(), data.begin(), data.end());
}

// Synthetic conversion happens offline before reset. Matrix numbers increase
// once per distinct matrix; embedding and LM head share exactly one object.
Bytes convert(const Layout& layout, const Tensor& t) {
    const auto& model = layout.model;
    Bytes bytes;
    bytes.reserve(t.region.size);
    if (t.role == Role::norm) {
        for (Size i = 0; i < t.columns; ++i) emit(bytes, 1);
    } else if (t.role == Role::rotation) {
        for (Size p = 0; p < model.capacity; ++p)
            for (Size j = 0; j < model.dim / 2; ++j) {
                const auto angle = p * std::pow(double(model.theta), -2.0 * j / model.dim);
                emit(bytes, static_cast<float>(std::cos(angle)));
                emit(bytes, static_cast<float>(std::sin(angle)));
            }
    } else {
        const bool scale_only = t.role == Role::scale;
        const auto& matrix = scale_only ?
            layout.tensor(t.name.substr(0, t.name.size() - 6)) : t;
        const float bound = matrix.type == Type::i4 ? 7.0f : 127.0f;
        for (Size i = 0; i < matrix.rows; ++i) {
            auto value = [&](Size j) { return synthetic(model, matrix.ordinal, i, j); };
            float maxabs = 0;
            if (matrix.type != Type::f32)
                for (Size j = 0; j < matrix.columns; ++j)
                    maxabs = std::max(maxabs, std::abs(value(j)));
            const float scale = maxabs == 0 ? 1.0f : maxabs / bound;
            if (scale_only) {
                emit(bytes, scale);
                continue;
            }
            for (Size j = 0; j < matrix.columns; ++j) {
                if (matrix.type == Type::f32) {
                    emit(bytes, value(j));
                    continue;
                }
                const auto q = std::clamp(std::nearbyint(value(j) / scale), -bound, bound);
                const auto code = static_cast<std::uint8_t>(static_cast<int>(q));
                if (matrix.type == Type::i8) bytes.push_back(code);
                else if (j % 2 == 0) bytes.push_back(code & 15);
                else bytes.back() |= static_cast<std::uint8_t>(code << 4);
            }
        }
    }
    return bytes;
}
} // namespace

Model tiny(std::string id, Precision precision) {
    if (id != "tiny-zero" && id != "tiny-dense") throw std::invalid_argument("unknown Tiny model");
    return {std::move(id), precision};
}
Model smollm2(Precision precision) {
    return {"HuggingFaceTB/SmolLM2-135M", precision, 30, 576, 1536, 9, 3,
            64, 49152, 512, 100000.0f, .00001f, true};
}
std::string layer_name(Size layer, std::string_view suffix) {
    return "model.layers." + std::to_string(layer) + "." + std::string(suffix);
}
std::string_view name(NormPolicy policy) {
    switch (policy) {
    case NormPolicy::stream: return "stream";
    case NormPolicy::distributed: return "distributed";
    case NormPolicy::resident: return "resident";
    }
    throw std::invalid_argument("unsupported normalization placement");
}
std::string_view name(Strategy strategy) {
    switch (strategy) {
    case Strategy::serial: return "serial";
    case Strategy::row_sharded: return "row-sharded";
    case Strategy::batched: return "batched";
    case Strategy::pipeline: return "pipeline";
    case Strategy::paired: return "paired";
    }
    throw std::invalid_argument("unsupported decoder strategy");
}
std::string_view name(Precision precision) {
    switch (precision) {
    case Precision::f32: return "f32";
    case Precision::w8a8: return "w8a8";
    case Precision::w4a8: return "w4a8";
    }
    throw std::invalid_argument("unsupported model precision");
}
std::string_view name(Type type) {
    switch (type) {
    case Type::f32: return "f32";
    case Type::i8: return "i8";
    case Type::i4: return "i4";
    }
    throw std::logic_error("unknown tensor type");
}
std::string_view name(Role role) {
    switch (role) {
    case Role::matrix: return "matrix";
    case Role::scale: return "scale";
    case Role::norm: return "norm";
    case Role::rotation: return "rope";
    case Role::cache: return "cache";
    case Role::scratch: return "scratch";
    }
    throw std::logic_error("unknown tensor role");
}
SharedRegion Tensor::slice(Size first, Size count) const {
    if (!count || first > rows || count > rows - first)
        throw std::invalid_argument("row range exceeds " + name);
    return {region.address + Wide{first} * stride(), count * stride()};
}
const Tensor& Layout::tensor(std::string_view id) const {
    if (id == "lm_head.weight") id = "model.embed_tokens.weight";
    const auto it = indices.find(id);
    if (it == indices.end()) throw std::invalid_argument("unknown tensor " + std::string(id));
    return tensors.at(it->second);
}
Size Layout::norm_owner(const Tensor& gain) const {
    if (gain.role != Role::norm) throw std::invalid_argument("expected normalization weight");
    return options.norms == NormPolicy::stream ? 0 : gain.ordinal % options.nodes;
}
std::string Layout::norm_slot(const Tensor& gain) const {
    if (gain.role != Role::norm) throw std::invalid_argument("expected normalization weight");
    if (options.norms != NormPolicy::resident) return "G";
    return "resident_norm." + std::to_string(gain.ordinal / options.nodes);
}
Region Layout::local(std::string_view id) const {
    for (const auto& obj : locals) if (obj.name == id) return obj.region;
    throw std::invalid_argument("unknown local object " + std::string(id));
}
SharedRegion Layout::cache(bool key, Size layer, Size head, Size first, Size count) const {
    if (layer >= model.layers || head >= model.kv_heads || first > model.capacity ||
        !count || count > model.capacity - first) throw std::invalid_argument("invalid KV range");
    const auto row = (layer * model.kv_heads + head) * model.capacity + first;
    return tensor(key ? "Kcache" : "Vcache").slice(row, count);
}
Layout make_layout(Model model, Options options, const Hardware& hw) {
    if (!model.kv_heads || !model.heads || model.heads % model.kv_heads || model.dim % 2 ||
        Wide{model.heads} * model.dim != model.hidden)
        throw std::invalid_argument("invalid GQA dimensions");
    const auto spec = model.external ? smollm2(model.precision) : tiny(model.id, model.precision);
    if (model.id != spec.id || model.layers != spec.layers || model.hidden != spec.hidden ||
        model.intermediate != spec.intermediate || model.heads != spec.heads ||
        model.kv_heads != spec.kv_heads || model.dim != spec.dim || model.vocabulary != spec.vocabulary ||
        model.capacity != spec.capacity || model.epsilon != spec.epsilon || model.theta != spec.theta)
        throw std::invalid_argument("model shape does not match a supported profile");
    (void)name(options.strategy);
    (void)name(options.norms);
    if (!options.nodes || options.nodes > 8 || !options.block || options.block > model.capacity ||
        !options.tile_rows || !options.windows_per_node ||
        options.windows_per_node > (options.grouped() ? 2u : 1u) ||
        options.windows() > hw.storage.windows || !hw.records || hw.records > max_records)
        throw std::invalid_argument("invalid node, block, tile or window configuration");
    if (options.paired() && ((options.nodes != 2 && options.nodes != 4) || options.windows_per_node != 2))
        throw std::invalid_argument("paired requires 2 or 4 nodes and two windows per node");
    if (options.grouped()) {
        const Size gemv_records = model.precision == Precision::f32 ? 1 :
                                  model.precision == Precision::w8a8 ? 2 : 3;
        // Paired frames can carry two complete async-load / compute / wait
        // groups, or both KV loads and an entire final attention group.
        const Size required = options.paired()
            ? std::max(2 * (gemv_records + 2), 2 + 2 * model.group())
            : gemv_records + (options.strategy == Strategy::pipeline ? 2 : 1);
        if (hw.records < required)
            throw std::invalid_argument("grouped projection requires max_records >= " +
                                        std::to_string(required));
    }
    Layout layout;
    layout.model = std::move(model);
    layout.options = options;
    Allocator(layout, hw).allocate();
    return layout;
}

void initialize(const Layout& layout, Ddr& ddr, bool numeric, const std::filesystem::path& image) {
    std::ifstream input;
    if (layout.model.external) {
        if (image.empty() || std::filesystem::file_size(image) != layout.image_bytes)
            throw std::invalid_argument("unexpected external image length");
        input.open(image, std::ios::binary);
        if (!input) throw std::invalid_argument("unreadable external image");
    } else if (!image.empty()) throw std::invalid_argument("Tiny has no external image");
    for (const auto& t : layout.tensors) {
        const bool writable = t.role == Role::cache || t.role == Role::scratch;
        Bytes bytes;
        if (numeric && !writable) {
            if (layout.model.external && t.role != Role::rotation) {
                bytes.resize(t.region.size);
                input.seekg(static_cast<std::streamoff>(t.region.address));
                if (!input.read(reinterpret_cast<char*>(bytes.data()), bytes.size()))
                    throw std::invalid_argument("truncated tensor " + t.name);
            } else bytes = convert(layout, t);
        }
        if (!ddr.allocate(t.region, writable, bytes))
            throw std::invalid_argument("cannot allocate DDR tensor " + t.name);
    }
}
} // namespace siant::llama
