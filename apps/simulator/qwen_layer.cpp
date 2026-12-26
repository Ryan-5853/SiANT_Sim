#include "qwen_layer_io.hpp"

int main(int argc, char** argv) {
    try {
#ifdef _WIN32
        _setmode(_fileno(stdin), _O_BINARY);
#endif
        std::ios::sync_with_stdio(false);
        require(argc >= 6, "use siant-qwen-layer --help");
        const std::string_view kind = argv[1];
        Image image;
        if (kind == "gather") {
            image.bits = precision(argv[2]);
            image.offsets = {number(argv[3]), number(argv[4])};
            require(argc - 5 <= static_cast<int>(max_positions), "too many input tokens");
            std::ofstream dst;
            dst.exceptions(std::ios::badbit | std::ios::failbit);
            dst.open("embedding.bin", std::ios::binary);
            for (int i = 5; i < argc; ++i) {
                const auto x = image.gather(number(argv[i]));
                for (float value : x) {
                    auto bytes = std::bit_cast<std::array<char, 4>>(value);
                    if constexpr (std::endian::native != std::endian::little)
                        std::reverse(bytes.begin(), bytes.end());
                    dst.write(bytes.data(), 4);
                }
            }
            dst.close();
            return 0;
        }
        require(argc >= 9, "use siant-qwen-layer --help");
        const Index n = number(argv[2]), tile = number(argv[3]);
        require(n && n <= max_positions && tile && tile <= linear_width, "invalid shape");
        image.bits = precision(argv[7]);
        for (int i = 8; i < argc; ++i) image.offsets.push_back(number(argv[i]));
        Archive report(n);
        Decoder run{image, report, n, tile, {}, {}, {}};
        if (std::string_view(argv[4]) != "-") {
            run.abort = number(argv[4]);
            require(*run.abort < n && kind != "lm_head", "invalid fault position");
            const std::string_view site = argv[5];
            if (site == "commit") run.fault.site = Fault::Site::commit;
            else if (site == "history") run.fault.site = Fault::Site::history;
            else if (site.starts_with("tile-")) run.fault = {Fault::Site::tile, number(site.substr(5))};
            else throw std::invalid_argument("unknown fault site");
        }
        if (kind == "lm_head") run.head(argv[6]);
        else {
            require(kind == "linear_attention" || kind == "full_attention", "unknown layer");
            run.layer(kind == "linear_attention", argv[6]);
        }
        require(image.cursor == image.offsets.size(), "unused tensor offsets");
        return report.finish();
    } catch (const std::invalid_argument& e) {
        std::cerr << e.what() << '\n';
        return 2;
    } catch (const std::domain_error& e) {
        std::cerr << e.what() << '\n';
        return 3;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 5;
    }
}
