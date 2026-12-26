#pragma once
#include "siant/experimental/qwen.hpp"

#include <algorithm>
#include <bit>
#include <charconv>
#include <cmath>
#include <cstring>
#include <iomanip>
#include <iostream>
#include <limits>
#include <optional>
#include <string>
#include <string_view>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

namespace {
using namespace siant::qwen;
using Vec = std::vector<float>;
constexpr double atol = 1e-4, rtol = 1e-3;

Index number(std::string_view text) {
    Index n = 0;
    const auto last = text.data() + text.size();
    auto [end, code] = std::from_chars(text.data(), last, n);
    if (code != std::errc{} || end != last) throw std::invalid_argument("invalid integer");
    return n;
}

Vec tensor(Index count, std::istream& stream = std::cin) {
    Vec data(count);
    auto* bytes = reinterpret_cast<char*>(data.data());
    if (!stream.read(bytes, static_cast<std::streamsize>(count * sizeof(float))))
        throw std::invalid_argument("truncated attention input");
    if constexpr (std::endian::native != std::endian::little)
        for (Index i = 0; i < count; ++i)
            std::reverse(bytes + i * 4, bytes + i * 4 + 4);
    if (!std::all_of(data.begin(), data.end(), [](float x) { return std::isfinite(x); }))
        throw std::invalid_argument("nonfinite tensor entry");
    return data;
}

struct Point {
    std::string_view field;
    Index pos, index, width;
    float actual, expected;
    double error, limit;
    void write() const {
        std::cout << "{\"field\":\"" << field << "\",\"position\":" << pos
                  << ",\"index\":" << index << ",\"head\":";
        if (width) std::cout << index / width;
        else std::cout << "null";
        std::cout << ",\"component\":" << (width ? index % width : index)
                  << ",\"actual\":" << actual << ",\"expected\":" << expected
                  << ",\"absolute_error\":" << error << ",\"limit\":" << limit << '}';
    }
};

struct Comparison {
    Index count = 0, mismatches = 0;
    std::optional<Point> first, worst;
    double peak_ratio = 0, sum_square = 0;

    void add(const Point& point) {
        ++count;
        if (!worst || point.error > worst->error) worst = point;
        peak_ratio = std::max(peak_ratio, point.error / point.limit);
        sum_square += point.error * point.error;
        if (point.error > point.limit) {
            if (!first) first = point;
            ++mismatches;
        }
    }
    void fields() const {
        std::cout << "\"elements\":" << count << ",\"mismatches\":" << mismatches
                  << ",\"max_abs_error\":" << worst->error
                  << ",\"max_error_over_limit\":" << peak_ratio
                  << ",\"rmse\":" << std::sqrt(sum_square / count)
                  << ",\"max_error_at\":";
        worst->write();
        std::cout << ",\"first_mismatch\":";
        if (first) first->write();
        else std::cout << "null";
    }
};

void verify_abort(Input old, Input now, Index before, Index after) {
    if (before != after || old.size() != now.size() ||
        (!old.empty() && std::memcmp(old.data(), now.data(), old.size_bytes()) != 0))
        throw std::logic_error("failed position modified committed state");
}

} // namespace
