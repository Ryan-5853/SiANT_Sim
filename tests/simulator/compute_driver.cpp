#include "siant/endpoint.hpp"

#include <charconv>
#include <iostream>
#include <sstream>

namespace {
using namespace siant;
constexpr std::uint32_t capacity = 1u << 20;
bool decimal(std::string_view text, std::uint32_t& value) {
    auto end = text.data() + text.size();
    auto result = std::from_chars(text.data(), end, value);
    return result.ec == std::errc{} && result.ptr == end;
}
Bytes parse(std::string_view text, std::size_t limit) {
    if (text.size() % 2 || text.size() / 2 > limit) return {};
    Bytes bytes(text.size() / 2);
    for (std::size_t i = 0; i < bytes.size(); ++i) {
        auto begin = text.data() + 2 * i;
        auto result = std::from_chars(begin, begin + 2, bytes[i], 16);
        if (result.ec != std::errc{} || result.ptr != begin + 2) return {};
    }
    return bytes;
}
std::string auxiliary(const std::string& line, Ddr& ddr, const Memory& local) {
    std::istringstream fields(line);
    std::string op, a, b, extra;
    std::uint32_t address = 0, length = 0;
    if (!(fields >> op >> a >> b) || fields >> extra || !decimal(a, address)) return "!";
    if (op == "W") {
        auto raw = parse(b, capacity);
        if (raw.empty() || !ddr.load_input({address, static_cast<std::uint32_t>(raw.size())}, raw))
            return "!";
        return "ok";
    }
    if ((op != "L" && op != "R") || !decimal(b, length) || !length) return "!";
    auto view = op == "R" ? ddr.observe({address, length}) : local.observe({address, length});
    return view.empty() ? "!" : hex(view);
}

// Drive one incoming frame through the real endpoint. This fixture compares
// protocol and data semantics only. Timed tests use the event queue instead.
std::string frame(std::string_view line, Endpoint& mcu, Endpoint& control) {
    auto request = parse(line, max_frame);
    if (request.size() < 6) return "-";
    auto& device = request[5] >= 128 ? control : mcu;
    auto reply = device.receive(request).reply;
    while (device.busy()) {
        auto op = device.current().op;
        if (is_dma(op) || op == Op::prefetch || op == Op::flush) {
            auto check = device.begin_transfer();
            reply = check ? device.end_transfer() : device.complete(check);
        } else reply = device.complete();
    }
    return reply.empty() ? "-" : hex(reply);
}
} // namespace

int main() {
    using namespace siant;
    Fabric fabric({capacity, 2, 65536});
    Endpoint mcu(fabric.windows(), 0), control(fabric);
    if (!mcu.memory().allocate({axi, Pools{}.axi_bytes}, 32) ||
        !mcu.memory().allocate({dtcm, Pools{}.dtcm_bytes}, 4) ||
        !fabric.ddr().allocate({0, capacity}, true)) return 2;
    std::string line;
    while (std::getline(std::cin, line)) {
        if (line.ends_with('\r')) line.pop_back();
        if (!line.empty() && (line[0] == 'W' || line[0] == 'R' || line[0] == 'L'))
            std::cout << auxiliary(line, fabric.ddr(), mcu.memory()) << std::endl;
        else std::cout << frame(line, mcu, control) << std::endl;
    }
}
