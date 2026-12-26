cmake_minimum_required(VERSION 3.22)
project(ComputeBudget LANGUAGES C)
find_package(SiANTCompute CONFIG REQUIRED NO_DEFAULT_PATH PATHS "${SDK}/lib/cmake/SiANTCompute")
add_executable(budget.elf budget.c)
target_include_directories(budget.elf PRIVATE "${PROFILE}")
target_compile_options(budget.elf PRIVATE -Os -ffreestanding -fdata-sections -ffunction-sections
                       -Wall -Wextra -Werror)
target_link_libraries(budget.elf PRIVATE SiANT::compute)
target_link_options(budget.elf PRIVATE -nostdlib "-T${PROFILE}/budget.ld"
                    -Wl,--gc-sections,--build-id=none,-Map=budget.map
                    -Wl,-u,fw_hal_take,-u,fw_stream_push,-u,fw_compute_request,-u,application)
set_property(TARGET budget.elf APPEND PROPERTY LINK_DEPENDS "${PROFILE}/budget.ld")
