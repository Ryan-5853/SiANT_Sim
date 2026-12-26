cmake_minimum_required(VERSION 3.22)
project(SiANT VERSION 0.1 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")

add_library(siant_core
    src/core/clock.cpp
    src/runtime/runtime.cpp
    src/runtime/cost.cpp
    src/runtime/cluster.cpp
    src/runtime/w8a8.cpp
    src/runtime/session.cpp
    src/scheduler/plan.cpp
    src/scheduler/model.cpp
    src/scheduler/transformer.cpp
    src/isa/wire.cpp
    src/hardware/fabric.cpp
    src/operators/dot.cpp
    src/operators/dequant.cpp
    src/operators/kernel.cpp
    src/operators/vector.cpp
    src/hardware/endpoint.cpp
    src/hardware/validation.cpp
    src/hardware/memory.cpp)
target_include_directories(siant_core PUBLIC include)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant_core PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
endif()

find_package(Python3 3.10 REQUIRED COMPONENTS Interpreter)
add_executable(siant-sim-engine apps/simulator/main.cpp apps/simulator/gemv.cpp
    apps/simulator/w8a8.cpp apps/simulator/llama.cpp)
target_link_libraries(siant-sim-engine PRIVATE siant_core)

# Independent numeric experiment. Do not link it into the ISA v0.1 engine.
# The freestanding kernels are a C11 subset. Compile them as C++ in this
# project so the normal simulation still needs only a C++ toolchain.
set_source_files_properties(src/experimental/qwen_kernels.c PROPERTIES LANGUAGE CXX)
add_library(siant_qwen_experiment STATIC src/experimental/qwen.cpp src/experimental/qwen_kernels.c
    src/experimental/qwen_layer.cpp)
target_include_directories(siant_qwen_experiment PUBLIC include)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant_qwen_experiment PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
endif()
add_library(siant_qwen_device STATIC src/experimental/qwen_device.cpp src/experimental/qwen_bounded.cpp
    src/experimental/qwen_execute.cpp)
target_link_libraries(siant_qwen_device PUBLIC siant_core siant_qwen_experiment)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant_qwen_device PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
endif()
add_executable(siant-qwen-engine apps/simulator/qwen.cpp)
add_executable(siant-qwen-layer-engine apps/simulator/qwen_layer.cpp)
add_executable(siant-qwen-prefix-engine apps/simulator/qwen_prefix.cpp)
target_link_libraries(siant-qwen-prefix-engine PRIVATE siant_qwen_device)
target_link_libraries(siant-qwen-layer-engine PRIVATE siant_qwen_experiment)
target_link_libraries(siant-qwen-engine PRIVATE siant_qwen_experiment)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-qwen-engine PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
    target_compile_options(siant-qwen-layer-engine PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
    target_compile_options(siant-qwen-prefix-engine PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
endif()

# The standard-library CLI and the native engine form a relocatable pair.
if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/.git")
    execute_process(COMMAND git rev-parse --short=12 HEAD
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
        OUTPUT_VARIABLE SIANT_REVISION OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
endif()
if(NOT SIANT_REVISION)
    set(SIANT_REVISION "unversioned")
endif()
configure_file(apps/simulator/siant_sim.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim"
    FILE_PERMISSIONS OWNER_READ OWNER_WRITE OWNER_EXECUTE GROUP_READ GROUP_EXECUTE
                     WORLD_READ WORLD_EXECUTE @ONLY NEWLINE_STYLE UNIX)
configure_file(apps/simulator/siant_qwen.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-attention"
    FILE_PERMISSIONS OWNER_READ OWNER_WRITE OWNER_EXECUTE GROUP_READ GROUP_EXECUTE
                     WORLD_READ WORLD_EXECUTE @ONLY NEWLINE_STYLE UNIX)
add_custom_target(siant-qwen-attention DEPENDS siant-qwen-engine)
configure_file(apps/simulator/siant_qwen.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant_qwen.py"
    @ONLY NEWLINE_STYLE UNIX)
configure_file(apps/simulator/siant_qwen_layer.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-layer"
    FILE_PERMISSIONS OWNER_READ OWNER_WRITE OWNER_EXECUTE GROUP_READ GROUP_EXECUTE
                     WORLD_READ WORLD_EXECUTE @ONLY NEWLINE_STYLE UNIX)
add_custom_target(siant-qwen-layer DEPENDS siant-qwen-layer-engine siant-qwen-prefix-engine)
configure_file(apps/simulator/siant_qwen_layer.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant_qwen_layer.py"
    @ONLY NEWLINE_STYLE UNIX)
configure_file(apps/simulator/siant_qwen_generate.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-generate"
    FILE_PERMISSIONS OWNER_READ OWNER_WRITE OWNER_EXECUTE GROUP_READ GROUP_EXECUTE
                     WORLD_READ WORLD_EXECUTE @ONLY NEWLINE_STYLE UNIX)
add_custom_target(siant-qwen-generate DEPENDS siant-qwen-prefix-engine)
configure_file(apps/simulator/siant_profile.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant_profile.py"
    COPYONLY)
configure_file(tools/models/siant_image.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant_image.py"
    COPYONLY)
foreach(module IN ITEMS siant_language siant_reference siant_decoder)
    configure_file(apps/simulator/${module}.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/${module}.py"
        COPYONLY)
endforeach()
add_custom_target(siant-sim ALL DEPENDS siant-sim-engine)

include(CTest)
if(BUILD_TESTING)
    add_subdirectory(tests/simulator)
    option(SIANT_TEST_FIRMWARE "Build the offline firmware tests and host command driver" OFF)
    option(SIANT_TEST_WEBUI "Enable manager and Chromium tests (install locked dependencies first)" OFF)
    if(SIANT_TEST_FIRMWARE)
        add_subdirectory(tests/firmware)
    endif()
    add_subdirectory(tests/integration)
endif()
