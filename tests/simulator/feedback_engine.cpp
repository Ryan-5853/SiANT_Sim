// Test-only command source. The external consumer chooses every input token.
#include "replay_stream.hpp"

#include <filesystem>
#include <string_view>

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

void ready(const Layout& layout) {
    const auto& model = layout.model;
    std::cout << "{\"stream\":\"ready\",\"model_id\":\"" << model.id
              << "\",\"precision\":\"" << name(model.precision)
              << "\",\"schedule\":\"" << name(layout.options.strategy)
              << "\",\"norm_policy\":\"stream\",\"locals\":";
    write_locals(std::cout, layout);
    std::cout << ",\"vocab\":" << model.vocabulary
              << ",\"logits_address\":" << layout.tensor("logits").region.address << "}\n" << std::flush;
}

void counters(const Export& replay) {
    std::cout << ",\"positions\":" << replay.session.past()
              << ",\"commands\":" << replay.commands
              << ",\"workload_batches\":" << replay.batches
              << ",\"seed_bytes\":" << replay.seed_bytes
              << ",\"checkpoint_bytes\":" << replay.read_bytes << "}\n" << std::flush;
}

void feedback(Export& replay) {
    ready(replay.layout);
    replay.start();
    std::cout << "{\"stream\":\"seeded\"";
    counters(replay);

    const auto& model = replay.layout.model;
    bool decoding = false;
    for (;;) {
        // Longest valid command: "prefill 49151\n". Require a complete LF-terminated
        // line even at EOF. Keep embedded NULs visible to the decimal parser.
        char line[16];
        std::cin.getline(line, sizeof line);
        check(std::cin.good(), "missing, truncated or oversized feedback request");
        const std::string_view request(line, static_cast<std::size_t>(std::cin.gcount() - 1));
        if (request == "stop") {
            std::cout << "{\"stream\":\"done\",\"positions\":" << replay.session.past()
                      << "}\n" << std::flush;
            return;
        }
        const bool decode = request.starts_with("decode ");
        check(decode || request.starts_with("prefill "), "expected prefill ID, decode ID or stop");
        check(decode ? replay.session.past() > 0 : !decoding, "invalid feedback phase transition");
        const std::string_view phase = decode ? "decode" : "prefill";
        const auto digits = request.substr(phase.size() + 1);
        check(!digits.empty() && (digits.size() == 1 || digits.front() != '0'), "invalid token ID");
        const Size token = number(digits);
        check(token < model.vocabulary && replay.session.past() < model.capacity,
              "token or position outside model bounds");
        // Session::submit executes only this position. Never call infer() or greedy().
        replay.position(token, phase);
        decoding = decode;
        std::cout << "{\"stream\":\"position\",\"input_id\":" << token
                  << ",\"phase\":\"" << phase << '"';
        counters(replay);
    }
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 6, "usage: siant-feedback-engine MODEL PRECISION SCHEDULE stream IMAGE");
        const auto precision = option(argv[2], {Precision::f32, Precision::w8a8, Precision::w4a8});
        const auto model = std::string_view(argv[1]) == "smollm2" ? smollm2(precision)
                                                                  : tiny(argv[1], precision);
        Options opts;
        opts.strategy = option(argv[3], {Strategy::pipeline, Strategy::paired});
        opts.norms = option(argv[4], {NormPolicy::stream});
        opts.windows_per_node = 2;
        std::filesystem::path image;
        if (model.external) {
            opts.tile_rows = opts.block = 128;
            image = argv[5];
            check(image.is_absolute() && std::filesystem::is_regular_file(image),
                  "expected an absolute path to the verified image");
        } else {
            check(std::string_view(argv[5]) == "-", "Tiny expects - for IMAGE");
        }
        check(std::filesystem::is_empty("."), "feedback requires an empty working directory");
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        std::cout.exceptions(std::ios::failbit | std::ios::badbit);
        const Hardware hw;
        const auto layout = make_layout(model, opts, hw);
        Session session(layout, hw, Policy{}, true, image);
        write_layout(layout, hw);
        Export replay{layout, session, std::cout};
        feedback(replay);
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "cannot stream replay: " << error.what() << '\n';
        return 2;
    }
}
