#pragma once

#include "siant/runtime.hpp"
#include "siant/session.hpp"
#include "siant/w8a8.hpp"

namespace simulation {
void write_events(const siant::Transaction& transaction, siant::Time offset, std::size_t batch,
                  const siant::Hardware& hardware);
void write_batch(const siant::Transaction& transaction, siant::Time offset, std::size_t batch);
void write_records(std::span<const siant::Instruction> records);
int run_gemv(const siant::Hardware& hardware, siant::Policy policy, bool numeric);
int run_w8a8(const siant::Hardware& hw, siant::Policy policy, bool numeric, siant::Workload work);
int run_llama(const siant::Hardware& hw, siant::Policy policy, bool numeric,
              siant::llama::Model model, siant::llama::Options options,
              const siant::llama::Prompt& prompt, const std::filesystem::path& image);
} // namespace simulation
