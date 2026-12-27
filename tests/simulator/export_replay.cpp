#include "replay_stream.hpp"

int main(int argc, char** argv) {
    using namespace siant;
    using namespace siant::llama;
    using namespace siant::test;
    try {
        check(argc >= 7, "use siant-export-replay --help");
        const Hardware hw;
        const auto precision = option(argv[2], {Precision::f32, Precision::w8a8, Precision::w4a8});
        auto model = std::string_view(argv[1]) == "smollm2" ? smollm2(precision)
                                                             : tiny(argv[1], precision);
        Options opts;
        opts.strategy = option(argv[3], {Strategy::serial, Strategy::row_sharded,
                                         Strategy::batched, Strategy::pipeline, Strategy::paired});
        opts.norms = option(argv[4], {NormPolicy::stream, NormPolicy::distributed, NormPolicy::resident});
        opts.windows_per_node = opts.grouped() ? 2 : 1;
        if (model.external) opts.tile_rows = opts.block = 128;
        check(static_cast<Size>(argc - 6) <= model.capacity, "replay exceeds context");
        auto layout = make_layout(model, opts, hw);
        auto image = std::string_view(argv[5]) == "-" ? "" : argv[5];
        Session session(layout, hw, Policy{}, true, image);
        write_layout(layout, hw);
        auto out = file("replay.jsonl");
        Export replay{layout, session, out};
        replay.start();
        for (int i = 6; i < argc; ++i) replay.position(number(argv[i]), "prefill");
        out.close();
        std::cout << "{\"model_id\":\"" << model.id << "\",\"positions\":" << session.past()
                  << ",\"kv_block\":" << opts.block << ",\"tile_rows\":" << opts.tile_rows
                  << ",\"windows_per_node\":" << opts.windows_per_node
                  << ",\"ddr_capacity_bytes\":" << hw.storage.ddr_bytes
                  << ",\"workload_batches\":" << replay.batches
                  << ",\"commands\":" << replay.commands << ",\"seed_bytes\":" << replay.seed_bytes
                  << ",\"checkpoint_bytes\":" << replay.read_bytes << ",\"locals\":";
        write_locals(std::cout, layout);
        std::cout << "}\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "cannot export replay: " << error.what() << '\n';
        return 2;
    }
}
