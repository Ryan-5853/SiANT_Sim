#include "siant/wire.hpp"

#include <stdexcept>

namespace siant {
namespace {
std::uint16_t get16(View b, std::size_t pos) {
    return static_cast<std::uint16_t>(b[pos] | (b[pos + 1] << 8));
}
std::uint32_t get32(View b, std::size_t pos) {
    return get16(b, pos) | (std::uint32_t{get16(b, pos + 2)} << 16);
}
void put16(Bytes& b, std::uint16_t v) {
    b.push_back(static_cast<std::uint8_t>(v));
    b.push_back(static_cast<std::uint8_t>(v >> 8));
}
void put32(Bytes& b, std::uint32_t v) {
    put16(b, static_cast<std::uint16_t>(v));
    put16(b, static_cast<std::uint16_t>(v >> 16));
}
Bytes header(Route route, Kind kind, std::size_t count) {
    Bytes bytes{0x53, 0x41, 0, 1, static_cast<std::uint8_t>(kind), route.endpoint};
    bytes.reserve(20 + record_size * count);
    put16(bytes, static_cast<std::uint16_t>(count));
    put32(bytes, route.epoch);
    put32(bytes, route.seq);
    return bytes;
}
} // namespace

std::string_view name(Status status) {
    constexpr std::array names{"OK", "VERSION", "FRAME", "SEQUENCE", "STATE", "OPCODE",
                               "FORMAT", "SHAPE", "RANGE", "ALIGN", "HAZARD", "WINDOW",
                               "EVENT", "NUMERIC", "IO", "TIMEOUT", "PLAN"};
    const auto index = static_cast<std::size_t>(status);
    return index < names.size() ? names[index] : "UNKNOWN";
}

std::uint32_t crc32(View bytes) {
    std::uint32_t crc = 0xffffffff;
    for (auto byte : bytes) {
        crc ^= byte;
        for (int i = 0; i < 8; ++i)
            crc = (crc >> 1) ^ ((crc & 1) ? 0xedb88320u : 0u);
    }
    return ~crc;
}

Bytes encode_request(Route route, std::span<const Instruction> instructions) {
    if (instructions.empty() || instructions.size() > max_records)
        throw std::invalid_argument("MCU request count must be in [1, 16]");
    Bytes bytes = header(route, Kind::request, instructions.size());
    for (const auto& op : instructions) {
        bytes.push_back(static_cast<std::uint8_t>(op.op));
        bytes.push_back(op.fmt);
        bytes.push_back(op.flags);
        bytes.push_back(op.reserved);
        for (auto arg : op.a) put32(bytes, arg);
    }
    put32(bytes, crc32(bytes));
    return bytes;
}

Bytes encode_response(Route route, const Result& result) {
    const auto kind = result.status == Status::ok ? Kind::success : Kind::failure;
    Bytes bytes = header(route, kind, 1);
    put16(bytes, static_cast<std::uint16_t>(result.status));
    put16(bytes, result.failed);
    put32(bytes, result.completed);
    put32(bytes, result.detail);
    for (auto field : result.report) put32(bytes, field);
    put32(bytes, crc32(bytes));
    return bytes;
}

std::optional<FrameView> inspect_frame(View b) {
    if (b.size() < 20 || b.size() > max_frame || b[0] != 0x53 || b[1] != 0x41)
        return std::nullopt;
    auto count = get16(b, 6);
    if (b.size() != 20 + record_size * count ||
        crc32(b.first(b.size() - 4)) != get32(b, b.size() - 4))
        return std::nullopt;
    return FrameView{{b[5], get32(b, 8), get32(b, 12)}, b[2], b[3],
                     static_cast<Kind>(b[4]), count, b.subspan(16, count * record_size)};
}

Instruction FrameView::instruction(std::size_t index) const {
    if (index >= body.size() / record_size)
        throw std::out_of_range("instruction index outside frame");
    const auto b = body.subspan(index * record_size, record_size);
    Instruction inst{static_cast<Op>(b[0]), {}, b[1], b[2], b[3]};
    for (std::size_t i = 0; i < inst.a.size(); ++i) inst.a[i] = get32(b, i * 4 + 4);
    return inst;
}

std::optional<Result> decode_response(View bytes, Route expected) {
    const auto frame = inspect_frame(bytes);
    if (!frame || frame->count != 1 || frame->route != expected ||
        frame->major != 0 || frame->minor != 1)
        return std::nullopt;
    auto b = frame->body;
    Result result{static_cast<Status>(get16(b, 0)), get16(b, 2), get32(b, 4), get32(b, 8)};
    const bool ok = result.status == Status::ok;
    if (frame->kind != (ok ? Kind::success : Kind::failure) ||
        result.status > Status::plan || result.completed > max_records ||
        (ok && (result.failed != no_index || !result.completed || result.detail)) ||
        (result.failed != no_index && result.failed >= max_records))
        return std::nullopt;
    for (std::size_t i = 0; i < result.report.size(); ++i)
        result.report[i] = get32(b, 12 + 4 * i);
    return result;
}

std::string hex(View bytes) {
    constexpr std::string_view digits = "0123456789abcdef";
    std::string out;
    out.reserve(bytes.size() * 2);
    for (auto byte : bytes) {
        out += digits[byte >> 4];
        out += digits[byte & 15];
    }
    return out;
}
} // namespace siant
