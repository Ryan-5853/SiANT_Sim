#pragma once

#include <array>
#include <cstdint>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

namespace siant {
using Bytes = std::vector<std::uint8_t>;
using View = std::span<const std::uint8_t>;
constexpr std::size_t max_records = 16;
constexpr std::size_t record_size = 32;
constexpr std::size_t max_frame = 20 + record_size * max_records;
constexpr std::uint16_t no_index = 0xffff;

enum class Status : std::uint16_t {
    ok, version, frame, sequence, state, opcode, format, shape, range, align,
    hazard, window, event, numeric, io, timeout, plan
};
std::string_view name(Status status);
struct Check {
    Status status = Status::ok;
    std::uint32_t detail = 0;
    explicit operator bool() const { return status == Status::ok; }
};
enum class State : std::uint32_t { idle, ready, running, halted, fault };
enum class Op : std::uint8_t {
    nop = 0, halt = 1, reset = 2, report = 3, wait = 4, signal = 5,
    load = 0x10, store = 0x11, copy = 0x12, fill = 0x13,
    load_async = 0x14, store_async = 0x15, dot = 0x20, gemv = 0x21, gemm = 0x22,
    add = 0x23, mul = 0x24, scale = 0x25, rmsnorm = 0x26, softmax = 0x27,
    silu = 0x28, rope = 0x29, quantize = 0x2a, dequantize = 0x2b,
    att_step = 0x2c, att_end = 0x2d, unpack4 = 0x2e,
    prefetch = 0x80, reserve = 0x81, flush = 0x82, drop = 0x83
};
constexpr bool is_load(Op op) { return op == Op::load || op == Op::load_async; }
constexpr bool is_async(Op op) { return op == Op::load_async || op == Op::store_async; }
constexpr bool is_dma(Op op) { return is_load(op) || op == Op::store || op == Op::store_async; }
constexpr bool is_dot(Op op) { return op == Op::dot || op == Op::gemv || op == Op::gemm; }
constexpr bool is_kernel(Op op) {
    return (op >= Op::add && op <= Op::quantize) || (op >= Op::att_step && op <= Op::unpack4);
}
enum class Kind : std::uint8_t { request = 1, success = 0x81, failure = 0xff };
struct Route {
    std::uint8_t endpoint = 0;
    std::uint32_t epoch = 0, seq = 0;
    bool operator==(const Route&) const = default;
};
struct Instruction {
    Op op = Op::nop;
    std::array<std::uint32_t, 7> a{};
    std::uint8_t fmt = 0, flags = 0, reserved = 0;
    bool operator==(const Instruction&) const = default;
};
struct Result {
    Status status = Status::ok;
    std::uint16_t failed = no_index;
    std::uint32_t completed = 0, detail = 0;
    std::array<std::uint32_t, 5> report{};
    bool operator==(const Result&) const = default;
};

// The caller retains the input. A bad boundary or CRC never reaches the endpoint.
struct FrameView {
    Route route;
    std::uint8_t major, minor;
    Kind kind;
    std::uint16_t count;
    View body;
    Instruction instruction(std::size_t index) const;
};

std::uint32_t crc32(View bytes);
Bytes encode_request(Route route, std::span<const Instruction> instructions);
Bytes encode_response(Route route, const Result& result);
std::optional<FrameView> inspect_frame(View bytes);
std::optional<Result> decode_response(View bytes, Route expected);
std::string hex(View bytes);
} // namespace siant
