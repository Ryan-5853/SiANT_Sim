#pragma once

#include "siant/runtime.hpp"

namespace simulation {
void write_events(const siant::Transaction& transaction, siant::Time offset, std::size_t batch);
int run_gemv(const siant::Hardware& hardware, siant::Policy policy, bool numeric);
} // namespace simulation
