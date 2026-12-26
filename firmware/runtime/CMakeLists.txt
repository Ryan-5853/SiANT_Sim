# This project emits only an Arm archive and its public C headers.
cmake_minimum_required(VERSION 3.22)
project(SiANTCompute VERSION 0.1 LANGUAGES C)
if(NOT CMAKE_CROSSCOMPILING OR NOT CMAKE_SYSTEM_PROCESSOR STREQUAL "arm" OR
   NOT CMAKE_C_COMPILER_ID STREQUAL "GNU")
  message(FATAL_ERROR "Use the GNU Arm Embedded toolchain at firmware/h723/arm-none-eabi.cmake")
endif()

set(sources command.c stream.c compute.c layout.c kernels.c port_hal.c)
set(headers command.h stream.h compute.h port_hal.h)
set(arch -mcpu=cortex-m7 -mthumb -mfpu=fpv5-d16 -mfloat-abi=hard)
set(options -std=c11 -Os -ffreestanding -Wall -Wextra -Werror -fstack-usage -fdata-sections
            -ffunction-sections -ffp-contract=off -fno-fast-math)
add_library(compute STATIC ${sources})
set_target_properties(compute PROPERTIES OUTPUT_NAME siant-compute)
target_compile_options(compute PUBLIC ${arch} PRIVATE ${options})
target_compile_features(compute PUBLIC c_std_11)
target_link_options(compute INTERFACE ${arch})
target_link_libraries(compute INTERFACE m c gcc)
target_include_directories(compute PUBLIC "$<INSTALL_INTERFACE:include/siant>")

add_custom_target(describe ALL
  COMMAND "${CMAKE_COMMAND}" "-Darchive=$<TARGET_FILE:compute>"
          "-Dcompiler=${CMAKE_C_COMPILER_ID} ${CMAKE_C_COMPILER_VERSION}"
          "-Dflags=${arch};${options}"
          "-Dinputs=${sources};${headers};compute_internal.h;CMakeLists.txt;describe.cmake"
          -P "${CMAKE_CURRENT_SOURCE_DIR}/describe.cmake"
  DEPENDS compute VERBATIM)
install(TARGETS compute EXPORT SiANTCompute ARCHIVE DESTINATION lib)
install(EXPORT SiANTCompute NAMESPACE SiANT:: FILE SiANTComputeConfig.cmake DESTINATION lib/cmake/SiANTCompute)
install(FILES ${headers} DESTINATION include/siant)
install(FILES "${CMAKE_CURRENT_BINARY_DIR}/compute.json" DESTINATION share/siant)
