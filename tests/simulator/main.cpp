#include "check.hpp"

#include <iostream>
#include <map>

int main(int argc, char** argv) {
    const std::map<std::string, void (*)()> tests{
        {"memory", test::memory}, {"isolation", test::isolation}, {"wire", test::wire},
        {"sequence", test::sequence}, {"batch", test::batch}, {"control", test::control},
        {"clock", test::clock}, {"retry", test::retry}, {"storage", test::storage},
        {"windows", test::windows}, {"dot", test::dot}, {"dma", test::dma},
        {"commit", test::commit}, {"quantized", test::quantized}, {"arbitration", test::arbitration},
        {"plan", test::plan}, {"w8a8", test::w8a8}, {"gemm", test::gemm},
        {"vector", test::vector_ops}, {"norm", test::norm}, {"quantize", test::quantize},
        {"attention", test::attention}, {"llama_layout", test::llama_layout},
        {"transformer_plan", test::transformer_plan}, {"tiny_zero", test::tiny_zero},
        {"tiny_dense", test::tiny_dense}, {"session", test::session},
        {"decoder_schedule", test::decoder_schedule}, {"norm_placement", test::norm_placement},
        {"paired_schedule", test::paired_schedule}, {"cpu_cost", test::cpu_cost}
    };
    if (argc != 2 || !tests.contains(argv[1])) {
        std::cerr << "Expected a registered test name\n";
        return 2;
    }
    try {
        tests.at(argv[1])();
    } catch (const std::exception& e) {
        std::cerr << argv[1] << ": " << e.what() << '\n';
        return 1;
    }
}
