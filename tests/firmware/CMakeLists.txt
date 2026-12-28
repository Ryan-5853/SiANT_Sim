cmake_minimum_required(VERSION 3.22)
project(siant_fw_offline_tests LANGUAGES C)

include(CTest)
find_package(Python3 3.10 REQUIRED COMPONENTS Interpreter)
add_test(NAME firmware.check COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_check.py" -v)
set_tests_properties(firmware.check PROPERTIES LABELS "firmware;offline;fw-config" TIMEOUT 90)

add_test(NAME firmware.command_plan COMMAND "${Python3_EXECUTABLE}" -B
         "${CMAKE_CURRENT_SOURCE_DIR}/test_review.py" PlanTests -v)
set_tests_properties(firmware.command_plan PROPERTIES LABELS "firmware;offline;fw-config" TIMEOUT 30)

set(runtime_dir "${CMAKE_CURRENT_SOURCE_DIR}/../../firmware/runtime")
add_library(siant_fw_command STATIC "${runtime_dir}/command.c" "${runtime_dir}/stream.c")
target_include_directories(siant_fw_command PUBLIC "${runtime_dir}")
target_compile_features(siant_fw_command PUBLIC c_std_11)
add_executable(siant-fw-endpoint endpoint.c)
target_link_libraries(siant-fw-endpoint PRIVATE siant_fw_command)
add_executable(siant-fw-runtime-test test_runtime.c)
target_link_libraries(siant-fw-runtime-test PRIVATE siant_fw_command)
add_test(NAME firmware.runtime COMMAND siant-fw-runtime-test)
set_tests_properties(firmware.runtime PROPERTIES LABELS "firmware;offline;fw-runtime" TIMEOUT 15)

option(SIANT_FW_BUILD_TESTS "Run offline Arm cross-build and image verification tests" OFF)
if(SIANT_FW_BUILD_TESTS)
  add_test(NAME firmware.rehearse COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_rehearse.py" -v)
  set_tests_properties(firmware.rehearse PROPERTIES LABELS "firmware;offline;fw-build;fw-rehearse" TIMEOUT 240)
  add_test(NAME firmware.build COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_build.py" -v)
  set_tests_properties(firmware.build PROPERTIES LABELS "firmware;offline;fw-build" TIMEOUT 240)
endif()
add_test(NAME firmware.mock COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_mock_stage.py" -v)
set_tests_properties(firmware.mock PROPERTIES LABELS "firmware;offline;fw-mock" TIMEOUT 90)
add_test(NAME firmware.preview COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_preview.py" -v)
set_tests_properties(firmware.preview PROPERTIES LABELS "firmware;offline;fw-config;fw-preview" TIMEOUT 90)
add_test(NAME firmware.ioc COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_ioc.py" -v)
set_tests_properties(firmware.ioc PROPERTIES LABELS "firmware;offline;fw-config;fw-preview;fw-ioc" TIMEOUT 90)
set(SIANT_FW_ST_ROOT "" CACHE PATH "Optional local pinned ST pin-data + STM32CubeH7 1.13.1 tree")
if(SIANT_FW_ST_ROOT)
  add_test(NAME firmware.st COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_st.py"
           "${SIANT_FW_ST_ROOT}" -v)
  set_tests_properties(firmware.st PROPERTIES LABELS "firmware;offline;fw-build;fw-st" TIMEOUT 90)
endif()
set(SIANT_FW_CUBE_DB "" CACHE PATH "Installed Linux STM32CubeMX 6.18.1 db directory")
set(SIANT_FW_CUBE_RUN "" CACHE PATH "Existing SiANT_H723ZE run directory, read only")
if(SIANT_FW_CUBE_RUN)
  if(NOT SIANT_FW_ST_ROOT OR NOT SIANT_FW_CUBE_DB)
    message(FATAL_ERROR "A CubeMX run check requires SIANT_FW_CUBE_DB and SIANT_FW_ST_ROOT")
  endif()
  add_test(NAME firmware.cubemx COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_cubemx.py"
           "${SIANT_FW_ST_ROOT}" "${SIANT_FW_CUBE_DB}" "${SIANT_FW_CUBE_RUN}" -v)
  set_tests_properties(firmware.cubemx PROPERTIES LABELS "firmware;offline;fw-build;fw-st;fw-cubemx" TIMEOUT 90)
endif()
add_library(siant_fw_compute STATIC "${runtime_dir}/compute.c" "${runtime_dir}/layout.c"
            "${runtime_dir}/kernels.c" "${runtime_dir}/port_hal.c")
target_link_libraries(siant_fw_compute PUBLIC siant_fw_command m)
target_compile_features(siant_fw_compute PUBLIC c_std_11)
target_compile_options(siant_fw_compute PRIVATE -ffp-contract=off -fno-fast-math)
set(selftest_dir "${CMAKE_CURRENT_SOURCE_DIR}/../../firmware/selftest")
add_executable(siant-fw-loop-test test_loop.c "${selftest_dir}/ram_loop.c")
target_include_directories(siant-fw-loop-test PRIVATE "${selftest_dir}")
target_link_libraries(siant-fw-loop-test PRIVATE siant_fw_compute)
add_test(NAME firmware.compute_loop COMMAND siant-fw-loop-test)
set_tests_properties(firmware.compute_loop PROPERTIES LABELS "firmware;offline;fw-runtime;fw-compute" TIMEOUT 30)
add_executable(siant-fw-hal-test test_hal.c)
target_link_libraries(siant-fw-hal-test PRIVATE siant_fw_compute)
add_test(NAME firmware.compute_hal COMMAND siant-fw-hal-test)
set_tests_properties(firmware.compute_hal PROPERTIES LABELS "firmware;offline;fw-runtime;fw-compute" TIMEOUT 30)
add_executable(siant-fw-compute compute_driver.c)
target_link_libraries(siant-fw-compute PRIVATE siant_fw_compute)
add_test(NAME firmware.compute COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_compute.py"
         "$<TARGET_FILE:siant-fw-compute>" -v)
set_tests_properties(firmware.compute PROPERTIES LABELS "firmware;offline;fw-runtime;fw-compute" TIMEOUT 90)
set(SIANT_FW_QEMU_ROOT "" CACHE PATH "Extracted Jammy QEMU 6.2.0 mps2-an500 package tree")
if(SIANT_FW_BUILD_TESTS)
  add_test(NAME firmware.compute_budget COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_budget.py" -v)
  set_tests_properties(firmware.compute_budget PROPERTIES LABELS "firmware;offline;fw-build;fw-compute" TIMEOUT 90)
  add_test(NAME firmware.compute_arm COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_m7.py")
  set_tests_properties(firmware.compute_arm PROPERTIES LABELS "firmware;offline;fw-build;fw-compute" TIMEOUT 90)
endif()
if(SIANT_FW_QEMU_ROOT)
  add_test(NAME firmware.compute_qemu COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_m7.py"
           "$<TARGET_FILE:siant-fw-compute>" "${SIANT_FW_QEMU_ROOT}")
  set_tests_properties(firmware.compute_qemu PROPERTIES LABELS "firmware;offline;fw-build;fw-compute;fw-qemu" TIMEOUT 120)
endif()
set(SIANT_FW_TINY_TAPES "" CACHE PATH "Optional Tiny decode JSONL frame tapes for isolated M7 replay")
if(SIANT_FW_TINY_TAPES)
  if(NOT SIANT_FW_QEMU_ROOT)
    message(FATAL_ERROR "Set SIANT_FW_QEMU_ROOT to run the M7 Tiny tapes")
  endif()
  set(siant_fw_tapes "")
  foreach(suite dense zero)
    foreach(profile f32 w4a8 w8a8)
      list(APPEND siant_fw_tapes "${SIANT_FW_TINY_TAPES}/tiny-${suite}-${profile}.jsonl")
    endforeach()
  endforeach()
  add_test(NAME firmware.tiny_qemu COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_m7.py"
           "$<TARGET_FILE:siant-fw-compute>" "${SIANT_FW_QEMU_ROOT}" ${siant_fw_tapes})
  set_tests_properties(firmware.tiny_qemu PROPERTIES LABELS "firmware;offline;fw-build;fw-compute;fw-qemu;tiny" TIMEOUT 180)
endif()
set(SIANT_H723_SUITE "" CACHE PATH "Optional complete eight-project Linux HAL archive")
set(SIANT_FW_UNICORN_WHEEL "" CACHE FILEPATH "Pinned Unicorn 2.1.4 CPython Linux x86-64 wheel")
if(SIANT_FW_ST_ROOT AND SIANT_H723_SUITE)
  add_test(NAME firmware.image_audit COMMAND "${Python3_EXECUTABLE}" -I -B -S
           "${CMAKE_CURRENT_SOURCE_DIR}/test_image_audit.py"
           --st-root "${SIANT_FW_ST_ROOT}" --suite "${SIANT_H723_SUITE}")
  set_tests_properties(firmware.image_audit PROPERTIES LABELS "firmware;offline;fw-build;fw-st;fw-cubemx;fw-memory"
                       TIMEOUT 420 RUN_SERIAL TRUE ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
endif()
if(SIANT_FW_UNICORN_WHEEL)
  set(siant_route_extras "")
  set(siant_route_labels "firmware;offline;fw-build;fw-boot;fw-uart")
  if(SIANT_H723_SUITE)
    if(NOT SIANT_FW_ST_ROOT)
      message(FATAL_ERROR "SIANT_H723_SUITE requires SIANT_FW_ST_ROOT for the UART resource audit")
    endif()
    list(APPEND siant_route_extras --st-root "${SIANT_FW_ST_ROOT}" --suite "${SIANT_H723_SUITE}")
    list(APPEND siant_route_labels fw-st fw-cubemx)
  endif()
  add_test(NAME firmware.routes COMMAND "${Python3_EXECUTABLE}" -B
           "${CMAKE_CURRENT_SOURCE_DIR}/test_routes.py" --wheel "${SIANT_FW_UNICORN_WHEEL}" ${siant_route_extras})
  set_tests_properties(firmware.routes PROPERTIES LABELS "${siant_route_labels}" TIMEOUT 420 PROCESSORS 2
                       ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
  if(SIANT_H723_SUITE)
    add_test(NAME firmware.routes_exact COMMAND "${Python3_EXECUTABLE}" -I -B -S
             "${CMAKE_CURRENT_SOURCE_DIR}/test_routes_exact.py" --wheel "${SIANT_FW_UNICORN_WHEEL}" ${siant_route_extras})
    set_tests_properties(firmware.routes_exact PROPERTIES LABELS "${siant_route_labels}" TIMEOUT 450 RUN_SERIAL TRUE
                         ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
  endif()
  set(siant_clock_extras "")
  set(siant_clock_labels "firmware;offline;fw-build;fw-boot;fw-clock")
  if(SIANT_FW_ST_ROOT)
    list(APPEND siant_clock_extras "${SIANT_FW_ST_ROOT}")
    list(APPEND siant_clock_labels fw-st)
  endif()
  add_test(NAME firmware.clock COMMAND "${Python3_EXECUTABLE}" -B
           "${CMAKE_CURRENT_SOURCE_DIR}/test_clock.py" "${SIANT_FW_UNICORN_WHEEL}" ${siant_clock_extras})
  set_tests_properties(firmware.clock PROPERTIES LABELS "${siant_clock_labels}" TIMEOUT 300)
  add_test(NAME firmware.review COMMAND "${Python3_EXECUTABLE}" -B
           "${CMAKE_CURRENT_SOURCE_DIR}/test_review.py" --wheel "${SIANT_FW_UNICORN_WHEEL}" ReviewTests -v)
  set_tests_properties(firmware.review PROPERTIES LABELS "firmware;offline;fw-build;fw-boot" TIMEOUT 300)
  add_test(NAME firmware.boot_guards COMMAND "${Python3_EXECUTABLE}" -B
           "${CMAKE_CURRENT_SOURCE_DIR}/test_boot_guards.py" "${SIANT_FW_UNICORN_WHEEL}")
  set_tests_properties(firmware.boot_guards PROPERTIES LABELS "firmware;offline;fw-build;fw-boot" TIMEOUT 180)
  add_test(NAME firmware.boot_model COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_boot.py"
           "${SIANT_FW_UNICORN_WHEEL}")
  set_tests_properties(firmware.boot_model PROPERTIES LABELS "firmware;offline;fw-build;fw-boot" TIMEOUT 180)
endif()
set_target_properties(siant_fw_command siant_fw_compute PROPERTIES POSITION_INDEPENDENT_CODE ON)
add_library(siant-fw-replay SHARED replay.c)
target_link_libraries(siant-fw-replay PRIVATE siant_fw_compute)
target_compile_options(siant-fw-replay PRIVATE -Wall -Wextra -Werror)
add_test(NAME firmware.replay COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_replay.py"
         "$<TARGET_FILE:siant-fw-replay>" -v)
set_tests_properties(firmware.replay PROPERTIES LABELS "firmware;offline;fw-runtime;fw-compute;fw-replay" TIMEOUT 45)
set(bench_dir "${CMAKE_CURRENT_SOURCE_DIR}/../../firmware/bench")
add_executable(siant-fw-dot-test bench/test_dot.c "${bench_dir}/dot.c")
target_include_directories(siant-fw-dot-test PRIVATE "${bench_dir}")
target_compile_features(siant-fw-dot-test PRIVATE c_std_11)
target_compile_options(siant-fw-dot-test PRIVATE -Wall -Wextra -Werror)
add_test(NAME firmware.bench_dot COMMAND siant-fw-dot-test)
set_tests_properties(firmware.bench_dot PROPERTIES LABELS "firmware;offline;fw-compute;fw-bench" TIMEOUT 10)
add_executable(siant-fw-counter-test bench/test_counter.c "${bench_dir}/counter.c")
target_include_directories(siant-fw-counter-test PRIVATE "${bench_dir}")
target_compile_features(siant-fw-counter-test PRIVATE c_std_11)
target_compile_options(siant-fw-counter-test PRIVATE -Wall -Wextra -Werror)
add_test(NAME firmware.bench_counter COMMAND siant-fw-counter-test)
set_tests_properties(firmware.bench_counter PROPERTIES LABELS "firmware;offline;fw-bench" TIMEOUT 10)
add_executable(siant-fw-bench bench/driver.c "${bench_dir}/counter.c" "${bench_dir}/bench.c" "${bench_dir}/dot.c")
target_link_libraries(siant-fw-bench PRIVATE siant_fw_compute)
target_include_directories(siant-fw-bench PRIVATE "${bench_dir}")
target_compile_features(siant-fw-bench PRIVATE c_std_11)
target_compile_options(siant-fw-bench PRIVATE -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math)
add_test(NAME firmware.bench COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/bench/report.py"
         "$<TARGET_FILE:siant-fw-bench>" --summary --include-nops)
set_tests_properties(firmware.bench PROPERTIES LABELS "firmware;offline;fw-compute;fw-bench" TIMEOUT 90)
set(port_dir "${CMAKE_CURRENT_SOURCE_DIR}/../../firmware/port")
file(MAKE_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/console")
file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/console/config.h" "/* Board API only, no peripheral defaults */\n")
add_executable(siant-fw-console-test port/test_console.c "${port_dir}/console.c")
target_link_libraries(siant-fw-console-test PRIVATE siant_fw_compute)
target_include_directories(siant-fw-console-test PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}" "${port_dir}"
                           "${port_dir}/../h723" "${CMAKE_CURRENT_BINARY_DIR}/console")
target_compile_options(siant-fw-console-test PRIVATE -Wall -Wextra -Werror)
add_test(NAME firmware.compute_console COMMAND siant-fw-console-test)
set_tests_properties(firmware.compute_console PROPERTIES LABELS "firmware;offline;fw-compute;fw-runtime" TIMEOUT 15)
add_test(NAME firmware.bench_bridge COMMAND "${Python3_EXECUTABLE}"
         "${CMAKE_CURRENT_SOURCE_DIR}/bench/test_bridge.py" "$<TARGET_FILE:siant-fw-bench>")
set_tests_properties(firmware.bench_bridge PROPERTIES LABELS "firmware;offline;fw-compute;fw-bench" TIMEOUT 180)

if(SIANT_FW_UNICORN_WHEEL)
  set(siant_stack_extras "")
  set(siant_stack_labels "firmware;offline;fw-build;fw-boot;fw-stack")
  if(SIANT_FW_ST_ROOT)
    list(APPEND siant_stack_extras "${SIANT_FW_ST_ROOT}" "$<TARGET_FILE:siant-fw-bench>")
    list(APPEND siant_stack_labels fw-st)
  endif()
  add_test(NAME firmware.stack COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_stack.py"
           "${SIANT_FW_UNICORN_WHEEL}" ${siant_stack_extras})
  set_tests_properties(firmware.stack PROPERTIES LABELS "${siant_stack_labels}" TIMEOUT 480)
endif()

set(SIANT_FW_OSPI_CAPTURE "" CACHE PATH "Optional isolated H723 CPU replay export directory")
if(SIANT_FW_OSPI_CAPTURE AND (NOT SIANT_FW_ST_ROOT OR NOT SIANT_FW_UNICORN_WHEEL))
  message(FATAL_ERROR "SIANT_FW_OSPI_CAPTURE requires SIANT_FW_ST_ROOT and SIANT_FW_UNICORN_WHEEL")
endif()
if(SIANT_FW_ST_ROOT)
  add_test(NAME firmware.ospi_compile COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/port/test_ospi.py"
           "${SIANT_FW_ST_ROOT}")
  set_tests_properties(firmware.ospi_compile PROPERTIES LABELS "firmware;offline;fw-build;fw-st;fw-ospi" TIMEOUT 120)
  if(SIANT_FW_UNICORN_WHEEL)
    add_test(NAME firmware.bench_dwt COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/bench/test_dwt.py"
             "${SIANT_FW_ST_ROOT}" "${SIANT_FW_UNICORN_WHEEL}" "$<TARGET_FILE:siant-fw-bench>")
    set_tests_properties(firmware.bench_dwt PROPERTIES LABELS "firmware;offline;fw-build;fw-st;fw-bench" TIMEOUT 240)
    set(siant_linear_extras "")
    set(siant_linear_labels "firmware;offline;fw-build;fw-st;fw-ospi;fw-replay")
    if(SIANT_H723_SUITE)
      list(APPEND siant_linear_extras --suite "${SIANT_H723_SUITE}")
      list(APPEND siant_linear_labels fw-cubemx)
    endif()
    add_test(NAME firmware.ospi_linear19 COMMAND "${Python3_EXECUTABLE}" -B
             "${CMAKE_CURRENT_SOURCE_DIR}/port/test_linear19.py" --st-root "${SIANT_FW_ST_ROOT}"
             --wheel "${SIANT_FW_UNICORN_WHEEL}" ${siant_linear_extras})
    set_tests_properties(firmware.ospi_linear19 PROPERTIES LABELS "${siant_linear_labels}" TIMEOUT 240
                         RUN_SERIAL TRUE ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
    if(SIANT_H723_SUITE)
      add_test(NAME firmware.ospi_hal19 COMMAND "${Python3_EXECUTABLE}" -B
               "${CMAKE_CURRENT_SOURCE_DIR}/port/test_hal19.py" --st-root "${SIANT_FW_ST_ROOT}"
               --wheel "${SIANT_FW_UNICORN_WHEEL}" --suite "${SIANT_H723_SUITE}")
      set_tests_properties(firmware.ospi_hal19 PROPERTIES LABELS "${siant_linear_labels};fw-uart" TIMEOUT 240
                           RUN_SERIAL TRUE ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
      add_test(NAME firmware.ospi_reset19 COMMAND "${Python3_EXECUTABLE}" -B
               "${CMAKE_CURRENT_SOURCE_DIR}/port/test_reset19.py" --st-root "${SIANT_FW_ST_ROOT}"
               --wheel "${SIANT_FW_UNICORN_WHEEL}" --suite "${SIANT_H723_SUITE}")
      set_tests_properties(firmware.ospi_reset19 PROPERTIES LABELS "${siant_linear_labels};fw-uart;fw-boot"
                           TIMEOUT 240 RUN_SERIAL TRUE ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
      add_test(NAME firmware.ospi_handoff19 COMMAND "${Python3_EXECUTABLE}" -B
               "${CMAKE_CURRENT_SOURCE_DIR}/port/test_handoff19.py" --st-root "${SIANT_FW_ST_ROOT}"
               --wheel "${SIANT_FW_UNICORN_WHEEL}" --suite "${SIANT_H723_SUITE}")
      set_tests_properties(firmware.ospi_handoff19 PROPERTIES LABELS "${siant_linear_labels};fw-uart;fw-boot"
                           TIMEOUT 240 RUN_SERIAL TRUE ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
      add_test(NAME firmware.feedback_hal19 COMMAND "${Python3_EXECUTABLE}" -B
               "${CMAKE_CURRENT_SOURCE_DIR}/port/feedback_hal19_test.py"
               "${SIANT_FW_ST_ROOT}" "${SIANT_FW_UNICORN_WHEEL}" "${SIANT_H723_SUITE}")
      set_tests_properties(firmware.feedback_hal19 PROPERTIES LABELS "${siant_linear_labels};fw-uart;fw-feedback"
                           TIMEOUT 240 RUN_SERIAL TRUE ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
    endif()
    add_test(NAME firmware.feedback_port COMMAND "${Python3_EXECUTABLE}" -B
             "${CMAKE_CURRENT_SOURCE_DIR}/port/feedback_test.py" "${SIANT_FW_ST_ROOT}" "${SIANT_FW_UNICORN_WHEEL}")
    set_tests_properties(firmware.feedback_port PROPERTIES TIMEOUT 180 RUN_SERIAL TRUE
                         LABELS "firmware;offline;fw-build;fw-st;fw-ospi;fw-uart;fw-feedback"
                         ENVIRONMENT "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}")
    add_test(NAME firmware.ospi_model COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/port/test_ospi.py"
             "${SIANT_FW_ST_ROOT}" "${SIANT_FW_UNICORN_WHEEL}")
    set_tests_properties(firmware.ospi_model PROPERTIES LABELS "firmware;offline;fw-build;fw-st;fw-ospi;fw-boot" TIMEOUT 180)
    add_test(NAME firmware.ospi_peer COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/port/test_ospi.py"
             "${SIANT_FW_ST_ROOT}" "${SIANT_FW_UNICORN_WHEEL}" --self-check)
    set_tests_properties(firmware.ospi_peer PROPERTIES LABELS "firmware;offline;fw-build;fw-st;fw-ospi;fw-replay" TIMEOUT 180)
    foreach(stream IN ITEMS uart uart-rx2)
      add_test(NAME firmware.ospi_${stream} COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/port/test_ospi.py"
               "${SIANT_FW_ST_ROOT}" "${SIANT_FW_UNICORN_WHEEL}" --self-check "--${stream}")
      set_tests_properties(firmware.ospi_${stream} PROPERTIES
                           LABELS "firmware;offline;fw-build;fw-st;fw-ospi;fw-replay;fw-uart" TIMEOUT 180)
    endforeach()
    if(SIANT_FW_OSPI_CAPTURE)
      add_test(NAME firmware.ospi_cluster COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/port/test_ospi.py"
               "${SIANT_FW_ST_ROOT}" "${SIANT_FW_UNICORN_WHEEL}" "${SIANT_FW_OSPI_CAPTURE}")
      set_tests_properties(firmware.ospi_cluster PROPERTIES
                           LABELS "firmware;offline;fw-build;fw-st;fw-ospi;fw-replay" TIMEOUT 720)
    endif()
  endif()
endif()

# The standalone C firmware test build has no simulator libraries. Build the
# plan-only C++ adapter when this directory belongs to the main test build.
if(TARGET siant_core)
  add_executable(siant-fw-resume-plan resume_plan.cpp)
  target_link_libraries(siant-fw-resume-plan PRIVATE siant_core)
  if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-fw-resume-plan PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
  endif()
  add_test(NAME firmware.resume
           COMMAND "${Python3_EXECUTABLE}" -I -B -S "${CMAKE_CURRENT_SOURCE_DIR}/port/test_resume.py"
                   "$<TARGET_FILE:siant-fw-resume-plan>" "$<TARGET_FILE:siant-fw-replay>")
  set_tests_properties(firmware.resume PROPERTIES LABELS "firmware;offline;fw-runtime;fw-replay" TIMEOUT 90)
  add_test(NAME firmware.resume_mmio
           COMMAND "${Python3_EXECUTABLE}" -I -B -S "${CMAKE_CURRENT_SOURCE_DIR}/port/test_resume_mmio.py")
  set_tests_properties(firmware.resume_mmio PROPERTIES LABELS "firmware;offline;fw-runtime;fw-replay" TIMEOUT 30)
  add_executable(siant-fw-steady-plan steady_plan.cpp)
  target_link_libraries(siant-fw-steady-plan PRIVATE siant_core)
  if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-fw-steady-plan PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
  endif()
  add_test(NAME firmware.steady
           COMMAND "${Python3_EXECUTABLE}" -I -B -S "${CMAKE_CURRENT_SOURCE_DIR}/port/test_steady.py"
                   "$<TARGET_FILE:siant-fw-steady-plan>")
  set_tests_properties(firmware.steady PROPERTIES LABELS "firmware;offline;fw-runtime;fw-replay" TIMEOUT 90)
  if(SIANT_FW_ST_ROOT AND SIANT_FW_UNICORN_WHEEL AND SIANT_H723_SUITE)
    if(TARGET siant-feedback-engine)
      add_test(NAME firmware.vector_feedback19
               COMMAND "${Python3_EXECUTABLE}" -I -B -S "${CMAKE_CURRENT_SOURCE_DIR}/port/test_vector_feedback.py"
                       --st-root "${SIANT_FW_ST_ROOT}" --suite "${SIANT_H723_SUITE}" --wheel "${SIANT_FW_UNICORN_WHEEL}"
                       --engine "$<TARGET_FILE:siant-feedback-engine>")
      set_tests_properties(firmware.vector_feedback19 PROPERTIES
                           LABELS "firmware;offline;fw-build;fw-st;fw-ospi;fw-uart;fw-boot;fw-feedback"
                           TIMEOUT 300)
      add_test(NAME firmware.limit19
               COMMAND "${Python3_EXECUTABLE}" -I -B -S "${CMAKE_CURRENT_SOURCE_DIR}/port/test_limit19.py"
                       --st-root "${SIANT_FW_ST_ROOT}" --suite "${SIANT_H723_SUITE}" --wheel "${SIANT_FW_UNICORN_WHEEL}"
                       --engine "$<TARGET_FILE:siant-feedback-engine>")
      set_tests_properties(firmware.limit19 PROPERTIES
                           LABELS "firmware;offline;fw-build;fw-st;fw-ospi;fw-uart;fw-boot;fw-feedback"
                           TIMEOUT 480)
      add_test(NAME firmware.auto19
               COMMAND "${Python3_EXECUTABLE}" -I -B -S "${CMAKE_CURRENT_SOURCE_DIR}/port/test_auto19.py"
                       --st-root "${SIANT_FW_ST_ROOT}" --suite "${SIANT_H723_SUITE}" --wheel "${SIANT_FW_UNICORN_WHEEL}"
                       --engine "$<TARGET_FILE:siant-feedback-engine>")
      set_tests_properties(firmware.auto19 PROPERTIES
                           LABELS "firmware;offline;fw-build;fw-st;fw-ospi;fw-uart;fw-boot;fw-feedback"
                           TIMEOUT 480)
    endif()
    foreach(test IN ITEMS steady_mmio steady_ingress)
      add_test(NAME firmware.${test}
               COMMAND "${Python3_EXECUTABLE}" -I -B -S "${CMAKE_CURRENT_SOURCE_DIR}/port/test_${test}.py"
                       "${SIANT_FW_ST_ROOT}" "${SIANT_FW_UNICORN_WHEEL}" "${SIANT_H723_SUITE}")
      set_tests_properties(firmware.${test} PROPERTIES LABELS "firmware;offline;fw-runtime;fw-replay;fw-build"
                           TIMEOUT 300)
    endforeach()
  endif()
endif()
