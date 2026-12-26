cmake_minimum_required(VERSION 3.22)
project(SiANT VERSION 0.1 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")

add_library(siant_core
    src/core/clock.cpp
    src/runtime/runtime.cpp
    src/isa/wire.cpp
    src/hardware/endpoint.cpp
    src/hardware/memory.cpp)
target_include_directories(siant_core PUBLIC include)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant_core PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
endif()

include(CTest)
if(BUILD_TESTING)
    add_subdirectory(tests/simulator)
endif()
