#pragma once

#include "siant/cluster.hpp"

#include <filesystem>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>

namespace siant::llama {
using Size = std::uint32_t;
enum class Precision { f32, w8a8, w4a8 };
enum class Strategy { serial, row_sharded, batched, pipeline, paired };
enum class NormPolicy { stream, distributed, resident };
enum class Type { f32, i8, i4 };
enum class Role { matrix, scale, norm, rotation, cache, scratch };

struct Model {
    std::string id;
    Precision precision = Precision::f32;
    Size layers = 2, hidden = 32, intermediate = 64, heads = 4, kv_heads = 2;
    Size dim = 8, vocabulary = 64, capacity = 16;
    float theta = 10000.0f, epsilon = 0.00001f;
    bool external = false;
    Size group() const {
        if (!heads || !kv_heads || heads % kv_heads)
            throw std::invalid_argument("invalid GQA head ratio");
        return heads / kv_heads;
    }
    bool quantized() const { return precision != Precision::f32; }
};
Model tiny(std::string id, Precision precision = Precision::f32);
Model smollm2(Precision precision);
std::string layer_name(Size layer, std::string_view suffix);
std::string_view name(Precision precision);
std::string_view name(Strategy strategy);
std::string_view name(NormPolicy policy);
std::string_view name(Type type);
std::string_view name(Role role);

struct Options {
    Size nodes = 4, block = 2, tile_rows = 16;
    Strategy strategy = Strategy::row_sharded;
    Size windows_per_node = 1;
    NormPolicy norms = NormPolicy::stream;
    bool paired() const { return strategy == Strategy::paired; }
    bool grouped() const { return strategy == Strategy::batched || strategy == Strategy::pipeline || paired(); }
    Size windows() const { return nodes * windows_per_node; }
};
struct Tensor {
    std::string name;
    Role role;
    Type type;
    Size rows, columns;
    Size ordinal; // 1-based matrix/scale or 0-based normalization order
    SharedRegion region;
    Size stride() const { return region.size / rows; }
    SharedRegion slice(Size first, Size count) const;
};
struct Local {
    std::string name;
    Region region;
    Size occupied;
};

struct Layout {
    Model model;
    Options options;
    std::vector<Tensor> tensors;
    std::map<std::string, std::size_t, std::less<>> indices;
    std::vector<Local> locals;
    Size peak_axi = 0, peak_dtcm = 0;
    Size norm_reserved_bytes = 0;
    std::uint64_t image_bytes = 0, ddr_bytes = 0;
    const Tensor& tensor(std::string_view id) const;
    Region local(std::string_view id) const;
    Size norm_owner(const Tensor& gain) const;
    std::string norm_slot(const Tensor& gain) const;
    SharedRegion cache(bool key, Size layer, Size head, Size first, Size count) const;
};
Layout make_layout(Model model, Options options, const Hardware& hw);
// External image verification belongs to the configuration adapter. The
// native side checks every offset and reads only the declared tensor bytes.
void initialize(const Layout& layout, Ddr& ddr, bool numeric,
                const std::filesystem::path& image = {});

struct Mark {
    std::optional<Size> layer;
    std::string stage;
    std::string tensor;
    std::optional<Size> head;
    std::optional<Size> first_row;
    Size rows = 0;
};
struct Program {
    Size position = 0, input_id = 0;
    std::vector<LogicalBatch> batches;
    std::vector<Mark> marks;
    std::vector<Size> generations;
};
Program plan_step(const Layout& layout, const Hardware& hw, Size position, Size input_id,
                  std::span<const Size> generations);

} // namespace siant::llama
