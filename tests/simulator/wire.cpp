#include "check.hpp"

namespace test {
using namespace siant;
void wire() {
    const Bytes digits{'1', '2', '3', '4', '5', '6', '7', '8', '9'};
    EQ(crc32(digits), 0xcbf43926u);
    // Literal ISA §7.1 data, independent of decoder or simulation.
    const Route route{0, 1, 1};
    const Instruction fill{Op::fill, {0x01000000, 32, 0xa5}};
    auto request = encode_request(route, std::array{fill});
    EQ(hex(request), "53410001010001000100000001000000"
                     "130000000000000120000000a5000000"
                     "00000000000000000000000000000000c3f1e49f");
    auto response = encode_response(route, {Status::ok, no_index, 1});
    EQ(hex(response), "53410001810001000100000001000000"
                      "0000ffff010000000000000000000000"
                      "00000000000000000000000000000000554b9f27");
    CHECK(inspect_frame(request).value().instruction(0) == fill);
    EQ(decode_response(response, route).value().completed, 1u);
    CHECK(!decode_response(response, {0, 2, 1}));
    CHECK(!decode_response(request, route));
    for (std::size_t i = 0; i < request.size(); ++i) {
        CHECK(!inspect_frame(View(request).first(i)));
        auto corrupt = request;
        corrupt[i] ^= 1;
        CHECK(!inspect_frame(corrupt));
    }
    auto batch = encode_request(route, std::array<Instruction, 16>{});
    EQ(batch.size(), 532u);
    EQ(inspect_frame(batch).value().count, 16u);
    batch.resize(564);
    batch[6] = 17;
    CHECK(!inspect_frame(batch));
    for (auto count : {0, 17}) {
        bool refused = false;
        try { (void)encode_request(route, std::vector<Instruction>(count)); }
        catch (const std::invalid_argument&) { refused = true; }
        CHECK(refused);
    }
    malformed();
}
} // namespace test
