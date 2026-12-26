#include "siant/endpoint.hpp"

#include <charconv>
#include <iostream>

// Raw test bridge for comparing independently built firmware and simulator.
namespace {
siant::Bytes parse(std::string_view line) {
    siant::Bytes raw;
    if (line.size() % 2 || line.size() > 2 * siant::max_frame) return {};
    for (std::size_t i = 0; i < line.size(); i += 2) {
        std::uint8_t value = 0;
        auto p = line.data() + i;
        auto result = std::from_chars(p, p + 2, value, 16);
        if (result.ec != std::errc{} || result.ptr != p + 2) return {};
        raw.push_back(value);
    }
    return raw;
}
} // namespace

int main() {
    using namespace siant;
    Endpoint mcu;
    if (!mcu.memory().allocate({axi, Pools{}.axi_bytes}) ||
        !mcu.memory().allocate({dtcm, Pools{}.dtcm_bytes})) return 2;
    std::string line;
    while (std::getline(std::cin, line)) {
        if (line.ends_with('\r')) line.pop_back();
        auto reception = mcu.receive(parse(line));
        auto reply = reception.reply;
        while (mcu.busy()) reply = mcu.complete();
        std::cout << (reply.empty() ? "-" : hex(reply)) << std::endl;
    }
}
