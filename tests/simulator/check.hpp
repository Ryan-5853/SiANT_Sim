#pragma once

#include "siant/wire.hpp"

#include <sstream>
#include <stdexcept>
#include <type_traits>

namespace test {
template<class T> std::string show(const T& x) {
    std::ostringstream out;
    if constexpr (std::is_same_v<T, siant::Status>) out << siant::name(x);
    else if constexpr (std::is_enum_v<T>) out << static_cast<unsigned>(x);
    else if constexpr (std::is_integral_v<T>) out << +x;
    else out << x;
    return out.str();
}
template<class A, class B>
void equal(const A& actual, const B& expected, const char* expr, const char* file, int line) {
    if (actual != expected)
        throw std::runtime_error(std::string(file) + ":" + std::to_string(line) + " " +
            expr + " expected " + show(expected) + ", got " + show(actual));
}
#define EQ(a, b) test::equal((a), (b), #a, __FILE__, __LINE__)
#define CHECK(a) EQ(static_cast<bool>(a), true)
void memory();
void isolation();
void wire();
void malformed();
void sequence();
void batch();
void control();
void clock();
void retry();
void storage();
void windows();
void dot();
void dma();
void commit();
void quantized();
void arbitration();
void plan();
void w8a8();
void gemm();
void vector_ops();
void norm();
void quantize();
void attention();
void llama_layout();
void transformer_plan();
void tiny_zero();
void tiny_dense();
void session();
void decoder_schedule();
void paired_schedule();
void norm_placement();
void cpu_cost();
} // namespace test
