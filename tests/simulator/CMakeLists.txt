add_executable(siant-endpoint-test endpoint_driver.cpp)
target_link_libraries(siant-endpoint-test PRIVATE siant_core)

add_executable(siant-export-replay-engine export_replay.cpp)
target_link_libraries(siant-export-replay-engine PRIVATE siant_core)
configure_file(export_replay.py "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-export-replay"
    FILE_PERMISSIONS OWNER_READ OWNER_WRITE OWNER_EXECUTE GROUP_READ GROUP_EXECUTE
                     WORLD_READ WORLD_EXECUTE @ONLY NEWLINE_STYLE UNIX)
add_custom_target(siant-export-replay DEPENDS siant-export-replay-engine)
add_test(NAME p6.export_tiny
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/export_check.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}" "${PROJECT_SOURCE_DIR}/configs/experiments"
            "missing" "Export.tiny" "Export.invalid")
set_tests_properties(p6.export_tiny PROPERTIES LABELS "p6;replay" TIMEOUT 180)
if(SIANT_MODEL_DIR)
    add_test(NAME p6.export_assets
        COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/export_check.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}" "${PROJECT_SOURCE_DIR}/configs/experiments"
                "${SIANT_MODEL_DIR}" "Export.assets")
    set_tests_properties(p6.export_assets PROPERTIES LABELS "p6;replay;model-assets"
        TIMEOUT 1800 RUN_SERIAL TRUE)
endif()

add_executable(siant-feedback-engine feedback_engine.cpp)
target_link_libraries(siant-feedback-engine PRIVATE siant_core)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-feedback-engine PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
endif()
add_test(NAME p6.feedback_stream
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/feedback_check.py"
            "$<TARGET_FILE:siant-feedback-engine>" "$<TARGET_FILE:siant-export-replay-engine>")
set_tests_properties(p6.feedback_stream PROPERTIES LABELS "p6;replay" TIMEOUT 180)

add_test(NAME p6.paired_scan
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/paired_scan.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim" "missing" "Sweep.matrix" "Sweep.invalid")
set_tests_properties(p6.paired_scan PROPERTIES LABELS "p6" TIMEOUT 90)
if(SIANT_MODEL_DIR AND SIANT_REFERENCE_PYTHON)
    add_test(NAME p6.paired_scan_assets
        COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${CMAKE_CURRENT_SOURCE_DIR}/paired_scan.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim" "${SIANT_MODEL_DIR}" "Sweep.assets")
    set_tests_properties(p6.paired_scan_assets PROPERTIES
        LABELS "p6;model-assets" TIMEOUT 2400 RUN_SERIAL TRUE)
endif()

set(SIANT_PAIRED_SWEEP_DIR "" CACHE PATH "Optional 53-point paired sweep evidence")
set(SIANT_PAIRED_BASELINE_DIR "" CACHE PATH "Optional original 43-point extended decoder sweep")
if(SIANT_PAIRED_SWEEP_DIR AND SIANT_PAIRED_BASELINE_DIR)
    add_test(NAME p6.paired_scan_evidence
        COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/paired_scan.py"
                "${SIANT_PAIRED_SWEEP_DIR}" "${SIANT_PAIRED_BASELINE_DIR}" "Sweep.evidence")
    set_tests_properties(p6.paired_scan_evidence PROPERTIES LABELS "p6;model-assets" TIMEOUT 300)
endif()

add_test(NAME p6.ospi_sensitivity
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/ospi_scan.py")
set_tests_properties(p6.ospi_sensitivity PROPERTIES LABELS "p6;offline" TIMEOUT 90)
set(SIANT_OSPI_SENSITIVITY_DIR "" CACHE PATH "Optional Linux OSPI sensitivity evidence")
if(SIANT_OSPI_SENSITIVITY_DIR)
    add_test(NAME p6.ospi_sensitivity_evidence
        COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/experiments/ospi_sensitivity.py"
                --check "${SIANT_OSPI_SENSITIVITY_DIR}")
    set_tests_properties(p6.ospi_sensitivity_evidence PROPERTIES LABELS "p6;model-assets" TIMEOUT 180)
endif()

add_executable(siant-qwen-test qwen.cpp)
add_executable(siant-qwen-device-test qwen_device.cpp)
target_link_libraries(siant-qwen-device-test PRIVATE siant_qwen_device)
add_test(NAME p6.qwen_device COMMAND siant-qwen-device-test)
set_tests_properties(p6.qwen_device PROPERTIES LABELS "p6;qwen-experiment" TIMEOUT 90)
set_source_files_properties(qwen_kernels.c PROPERTIES LANGUAGE CXX)
add_executable(siant-qwen-kernels-test qwen_kernels.c)
target_link_libraries(siant-qwen-kernels-test PRIVATE siant_qwen_experiment)
add_test(NAME p6.qwen_kernels COMMAND siant-qwen-kernels-test)
set_tests_properties(p6.qwen_kernels PROPERTIES LABELS "p6;qwen-experiment")
target_link_libraries(siant-qwen-test PRIVATE siant_qwen_experiment)
foreach(case IN ITEMS recurrence transaction full layer)
    add_test(NAME p6.qwen_${case} COMMAND siant-qwen-test ${case})
    set_tests_properties(p6.qwen_${case} PROPERTIES LABELS "p6;qwen-experiment" TIMEOUT 180)
endforeach()
add_test(NAME p6.qwen_cli
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_cli.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-attention"
            "missing" "Qwen.synthetic" "Qwen.invalid")
set_tests_properties(p6.qwen_cli PROPERTIES LABELS "p6;qwen-experiment" TIMEOUT 180)
add_test(NAME p6.qwen_layer_cli
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_layers.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-layer" "missing" "Decoder.synthetic" "Decoder.coded")
set_tests_properties(p6.qwen_layer_cli PROPERTIES LABELS "p6;qwen-experiment" TIMEOUT 300)
add_test(NAME p6.qwen_generate
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_generate.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-generate"
            "missing" "missing" "Generation.synthetic")
set_tests_properties(p6.qwen_generate PROPERTIES LABELS "p6;qwen-experiment" TIMEOUT 1200 RUN_SERIAL TRUE)
set(SIANT_QWEN_DECODER_DIR "" CACHE PATH "Optional complete Qwen F32 prefix snapshots")
if(SIANT_QWEN_DECODER_DIR)
    add_test(NAME p6.qwen_decoder_assets
        COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_layers.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-layer"
                "${SIANT_QWEN_DECODER_DIR}" "Decoder.assets")
    add_test(NAME p6.qwen_prefix_assets
        COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_layers.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-layer"
                "${SIANT_QWEN_DECODER_DIR}" "Decoder.position")
    set_tests_properties(p6.qwen_decoder_assets p6.qwen_prefix_assets PROPERTIES
        LABELS "p6;qwen-experiment;model-assets" TIMEOUT 3600 RUN_SERIAL TRUE)
endif()
foreach(precision IN ITEMS W8A8 W4A8)
    set(fixture "SIANT_QWEN_${precision}_DIR")
    set(${fixture} "" CACHE PATH "Optional complete Qwen ${precision} prefix snapshots")
    if(${fixture})
        string(TOLOWER "${precision}" slug)
        add_test(NAME p6.qwen_${slug}_assets
            COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_layers.py"
                    "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-layer"
                    "${${fixture}}" "Decoder.position")
        add_test(NAME p6.qwen_bounded_${slug}_assets
            COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_layers.py"
                    "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-layer"
                    "${${fixture}}" "Decoder.bounded")
        if(SIANT_REFERENCE_PYTHON AND SIANT_QWEN_DECODER_DIR)
            add_test(NAME p6.qwen_generate_${slug}_assets
                COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_generate.py"
                        "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-generate"
                        "${${fixture}}" "${SIANT_QWEN_DECODER_DIR}" "Generation.assets")
            set_tests_properties(p6.qwen_generate_${slug}_assets PROPERTIES
                LABELS "p6;qwen-experiment;model-assets;reference" TIMEOUT 3600 RUN_SERIAL TRUE)
        endif()
        set_tests_properties(p6.qwen_${slug}_assets p6.qwen_bounded_${slug}_assets PROPERTIES
            LABELS "p6;qwen-experiment;model-assets" TIMEOUT 3600 RUN_SERIAL TRUE)
    endif()
endforeach()
set(SIANT_QWEN_DIR "" CACHE PATH "Optional directory of verified Qwen attention snapshots")
if(SIANT_QWEN_DIR)
    add_test(NAME p6.qwen_assets
        COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/qwen_cli.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-attention"
                "${SIANT_QWEN_DIR}" "Qwen.assets")
    set_tests_properties(p6.qwen_assets PROPERTIES
        LABELS "p6;qwen-experiment;model-assets" TIMEOUT 1800 RUN_SERIAL TRUE)
endif()

add_executable(siant-compute-test compute_driver.cpp)
target_link_libraries(siant-compute-test PRIVATE siant_core)
add_test(NAME p4.compute_bridge
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/compute_bridge.py"
            "$<TARGET_FILE:siant-compute-test>")
set_tests_properties(p4.compute_bridge PROPERTIES LABELS p4 TIMEOUT 30)
add_test(NAME p5.decoder_config
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/decoder.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim" "${PROJECT_SOURCE_DIR}/configs/experiments"
            "missing" "Decoder.config")
set_tests_properties(p5.decoder_config PROPERTIES LABELS "p5;model-format" TIMEOUT 60)
if(SIANT_MODEL_DIR)
    add_test(NAME p5.decoder_assets
        COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/decoder.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim" "${PROJECT_SOURCE_DIR}/configs/experiments"
                "${SIANT_MODEL_DIR}" "Decoder.assets")
    set_tests_properties(p5.decoder_assets PROPERTIES LABELS "p5;model-assets" TIMEOUT 1800 RUN_SERIAL TRUE)
endif()
foreach(group IN ITEMS zero dense quantized invalid)
    add_test(NAME p4.language_${group}
        COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/language.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim"
                "${PROJECT_SOURCE_DIR}/configs/experiments" "Language.${group}")
    set_tests_properties(p4.language_${group} PROPERTIES LABELS p4 TIMEOUT 300)
endforeach()
add_executable(siant-tests main.cpp memory.cpp wire.cpp endpoint.cpp runtime.cpp data.cpp dma.cpp
    quantized.cpp cluster.cpp plan.cpp gemm.cpp vector.cpp attention.cpp llama_layout.cpp session.cpp cost.cpp)
target_link_libraries(siant-tests PRIVATE siant_core)
add_test(NAME p7.cpu_cost COMMAND siant-tests cpu_cost)
set_tests_properties(p7.cpu_cost PROPERTIES LABELS "p7;offline")
add_test(NAME p7.cost_cli
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/cost_cli.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim" "${PROJECT_SOURCE_DIR}/configs")
set_tests_properties(p7.cost_cli PROPERTIES LABELS "p7;offline" TIMEOUT 180)
add_test(NAME p6.decoder_schedule COMMAND siant-tests decoder_schedule)
add_test(NAME p6.paired_schedule COMMAND siant-tests paired_schedule)
set_tests_properties(p6.paired_schedule PROPERTIES LABELS "p6" TIMEOUT 240)
add_test(NAME p6.paired_cli
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/language.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim"
            "${PROJECT_SOURCE_DIR}/configs/experiments" "Language.paired")
set_tests_properties(p6.paired_cli PROPERTIES LABELS p6 TIMEOUT 300)
if(SIANT_MODEL_DIR)
    add_test(NAME p6.paired_assets
        COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/decoder.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim" "${PROJECT_SOURCE_DIR}/configs/experiments"
                "${SIANT_MODEL_DIR}" "Decoder.paired")
    set_tests_properties(p6.paired_assets PROPERTIES LABELS "p6;model-assets" TIMEOUT 1800 RUN_SERIAL TRUE)
endif()
set_tests_properties(p6.decoder_schedule PROPERTIES LABELS "p6" TIMEOUT 240)
add_test(NAME p6.schedule_cli
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/language.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim"
            "${PROJECT_SOURCE_DIR}/configs/experiments" "Language.schedule")
set_tests_properties(p6.schedule_cli PROPERTIES LABELS "p6" TIMEOUT 300)
add_test(NAME p6.norm_placement COMMAND siant-tests norm_placement)
add_test(NAME p6.norm_cli
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/language.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim"
            "${PROJECT_SOURCE_DIR}/configs/experiments" "Language.norm")
set_tests_properties(p6.norm_placement p6.norm_cli PROPERTIES LABELS "p6" TIMEOUT 180)
foreach(group IN ITEMS gemm vector norm quantize attention llama_layout transformer_plan
                       tiny_zero tiny_dense session)
    add_test(NAME p4.${group} COMMAND siant-tests ${group})
    set_tests_properties(p4.${group} PROPERTIES LABELS p4)
endforeach()
foreach(group IN ITEMS memory isolation wire sequence batch control clock retry)
    add_test(NAME p1.${group} COMMAND siant-tests ${group})
    set_tests_properties(p1.${group} PROPERTIES LABELS p1)
endforeach()
foreach(group IN ITEMS fill replay)
    add_test(NAME p1.${group}
        COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/cli.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim"
                "${PROJECT_SOURCE_DIR}/configs/experiments/p1-fill.json" "Cli.${group}")
    set_tests_properties(p1.${group} PROPERTIES LABELS p1 TIMEOUT 90)
endforeach()
foreach(group IN ITEMS storage windows dot dma commit)
    add_test(NAME p2.${group} COMMAND siant-tests ${group})
    set_tests_properties(p2.${group} PROPERTIES LABELS p2)
endforeach()
add_test(NAME p2.gemv
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/gemv.py"
            "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim"
            "${PROJECT_SOURCE_DIR}/configs/experiments/p2-gemv.json")
set_tests_properties(p2.gemv PROPERTIES LABELS p2 TIMEOUT 90)
foreach(group IN ITEMS quantized arbitration plan w8a8)
    add_test(NAME p3.${group} COMMAND siant-tests ${group})
    set_tests_properties(p3.${group} PROPERTIES LABELS p3)
endforeach()
foreach(group IN ITEMS timeline variants scaling stress interruption)
    add_test(NAME p3.${group}
        COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/w8a8.py"
                "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-sim"
                "${PROJECT_SOURCE_DIR}/configs/experiments/p3-w8a8.json" "Cluster.${group}")
    set_tests_properties(p3.${group} PROPERTIES LABELS p3 TIMEOUT 300)
endforeach()

add_executable(siant-arbitration-grid-test arbitration_grid.cpp)
target_link_libraries(siant-arbitration-grid-test PRIVATE siant_core)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-arbitration-grid-test PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
endif()
add_test(NAME p3.arbitration_grid COMMAND siant-arbitration-grid-test)
set_tests_properties(p3.arbitration_grid PROPERTIES LABELS p3 TIMEOUT 300)

# Standalone numerical controls. No experimental reducer is linked into siant_core.
find_program(f32_row_gcc NAMES gcc NO_CACHE)
if(CMAKE_HOST_SYSTEM_NAME STREQUAL "Linux" AND f32_row_gcc)
    add_test(NAME p5.f32_rows COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/f32_rows.py")
    set_tests_properties(p5.f32_rows PROPERTIES LABELS "p5;offline" TIMEOUT 60)
    if(SIANT_FW_UNICORN_WHEEL)
        add_test(NAME p5.f32_rows_m7
            COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/f32_rows.py"
                    --wheel "${SIANT_FW_UNICORN_WHEEL}")
        set_tests_properties(p5.f32_rows_m7 PROPERTIES LABELS "p5;offline;m7" TIMEOUT 120)
    endif()
endif()

add_executable(siant-stream-timing stream_timing.cpp)
add_dependencies(siant-stream-timing siant-feedback-engine)
target_link_libraries(siant-stream-timing PRIVATE siant_core)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-stream-timing PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
endif()
add_test(NAME p6.stream_timing
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/stream_timing.py"
            "$<TARGET_FILE:siant-stream-timing>" "$<TARGET_FILE:siant-feedback-engine>")
set_tests_properties(p6.stream_timing PROPERTIES LABELS "p6;offline" TIMEOUT 90)
set(SIANT_STREAM_TIMING_DIR "" CACHE PATH "Optional archived stream-only decoder Timing evidence")
set(SIANT_STREAM_PLAN_SHA256 "" CACHE STRING "Trusted continuous/restore planner comparison digest")
if(SIANT_STREAM_TIMING_DIR AND SIANT_STREAM_PLAN_SHA256)
    add_test(NAME p6.stream_timing_evidence
        COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/experiments/stream_timing.py"
                --check "${SIANT_STREAM_TIMING_DIR}" --plans-sha256 "${SIANT_STREAM_PLAN_SHA256}")
    set_tests_properties(p6.stream_timing_evidence PROPERTIES LABELS "p6;model-assets" TIMEOUT 120)
endif()

# Closed W4A8 pilot. Only this private session object calls the checked test
# transform. Its class and free functions have distinct names, even when
# siant_core is shared or all symbols are loaded. Do not patch core sources.
add_library(siant-packed-session OBJECT ../../src/runtime/session.cpp)
target_compile_definitions(siant-packed-session
    PUBLIC Session=PackedSession infer=packed_infer greedy=packed_greedy
    PRIVATE plan_step=packed_plan_step)
target_link_libraries(siant-packed-session PUBLIC siant_core)

add_library(siant-packed-plan STATIC packed_plan.cpp)
target_link_libraries(siant-packed-plan PUBLIC siant_core)
add_executable(siant-packed-feedback feedback_engine.cpp)
target_compile_definitions(siant-packed-feedback PRIVATE make_layout=packed_layout)
add_executable(siant-packed-run packed_run.cpp)
add_executable(siant-packed-check packed_check.cpp)
add_dependencies(siant-packed-check siant-packed-run siant-packed-feedback)
foreach(target IN ITEMS siant-packed-feedback siant-packed-run siant-packed-check)
    target_link_libraries(${target} PRIVATE siant-packed-session siant-packed-plan)
endforeach()
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    foreach(target IN ITEMS siant-packed-session siant-packed-plan
                            siant-packed-feedback siant-packed-run siant-packed-check)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
    endforeach()
endif()
add_test(NAME p6.packed_load
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/packed_check.py"
            --check "$<TARGET_FILE:siant-packed-check>" --engine "$<TARGET_FILE:siant-packed-run>"
            --feedback "$<TARGET_FILE:siant-packed-feedback>")
set_tests_properties(p6.packed_load PROPERTIES LABELS "p6;offline" TIMEOUT 240)

# Optional short Timing reconstruction for the two paired frame streams.
add_executable(siant-paired-path EXCLUDE_FROM_ALL packed_path.cpp)
target_link_libraries(siant-paired-path PRIVATE siant_core)
add_executable(siant-packed-path EXCLUDE_FROM_ALL packed_path.cpp)
target_link_libraries(siant-packed-path PRIVATE siant-packed-session siant-packed-plan)
add_dependencies(siant-packed-path siant-paired-path)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    foreach(target IN ITEMS siant-paired-path siant-packed-path)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
    endforeach()
endif()

# Synthetic observations only. The offline audit never publishes a cost profile.
add_executable(siant-link-trace link_trace.cpp)
target_link_libraries(siant-link-trace PRIVATE siant_core)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-link-trace PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
endif()
add_test(NAME p7.link_trace
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/link_trace.py"
            "$<TARGET_FILE:siant-link-trace>")
set_tests_properties(p7.link_trace PROPERTIES LABELS "p7;offline" TIMEOUT 90)
add_test(NAME p7.link_ambiguity
    COMMAND "${Python3_EXECUTABLE}" -IBS "${CMAKE_CURRENT_SOURCE_DIR}/test_link_ambiguity.py")
set_tests_properties(p7.link_ambiguity PROPERTIES LABELS "p7;offline" TIMEOUT 30)

# Isolated W8A8 paired experiment. Keep the production Session, frame
# planners, and the earlier W4A8 study untouched.
add_library(siant-norm-session OBJECT ../../src/runtime/session.cpp)
target_compile_definitions(siant-norm-session
    PUBLIC Session=NormSession infer=norm_infer greedy=norm_greedy
    PRIVATE plan_step=norm_plan_step)
target_link_libraries(siant-norm-session PUBLIC siant_core)
add_library(siant-norm-plan STATIC norm_plan.cpp)
target_link_libraries(siant-norm-plan PUBLIC siant_core)
add_executable(siant-norm-feedback feedback_engine.cpp)
target_compile_definitions(siant-norm-feedback PRIVATE make_layout=norm_layout)
add_executable(siant-norm-run norm_run.cpp)
add_executable(siant-norm-check norm_check.cpp)
foreach(target IN ITEMS siant-norm-feedback siant-norm-run siant-norm-check)
    target_link_libraries(${target} PRIVATE siant-norm-session siant-norm-plan)
endforeach()
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    foreach(target IN ITEMS siant-norm-session siant-norm-plan siant-norm-feedback siant-norm-run siant-norm-check)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
    endforeach()
endif()
add_dependencies(siant-norm-check siant-norm-run siant-norm-feedback)
add_test(NAME p6.norm_reuse
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/norm_check.py"
            --check "$<TARGET_FILE:siant-norm-check>" --engine "$<TARGET_FILE:siant-norm-run>"
            --feedback "$<TARGET_FILE:siant-norm-feedback>")
set_tests_properties(p6.norm_reuse PROPERTIES LABELS "p6;offline" TIMEOUT 240)

# Optional archival reproduction. Each callable planner has a separate symbol.
# No extra transforms are linked into the original Full or feedback workers.
add_library(siant-sync-session OBJECT EXCLUDE_FROM_ALL ../../src/runtime/session.cpp)
target_compile_definitions(siant-sync-session
    PUBLIC Session=SyncSession infer=sync_infer greedy=sync_greedy
    PRIVATE plan_step=sync_plan_step)
target_link_libraries(siant-sync-session PUBLIC siant_core)
foreach(target IN ITEMS siant-sync-probe siant-norm-sync-probe)
    add_executable(${target} EXCLUDE_FROM_ALL norm_run.cpp sync_probe.cpp)
    target_link_libraries(${target} PRIVATE siant-sync-session siant-norm-plan)
endforeach()
target_compile_definitions(siant-norm-sync-probe PRIVATE LOCAL_NORM)

add_library(siant-packed-gated-wire OBJECT EXCLUDE_FROM_ALL packed_check.cpp)
target_compile_definitions(siant-packed-gated-wire PRIVATE packed_plan_step=checked_packed_plan_step)
target_link_libraries(siant-packed-gated-wire PRIVATE siant-packed-session)
add_executable(siant-packed-preflight EXCLUDE_FROM_ALL packed_preflight.cpp)
target_link_libraries(siant-packed-preflight PRIVATE
    siant-packed-gated-wire siant-packed-session siant-packed-plan)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    foreach(target IN ITEMS siant-sync-session siant-sync-probe siant-norm-sync-probe
                            siant-packed-gated-wire siant-packed-preflight)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
    endforeach()
endif()
add_custom_target(siant-replay-studies DEPENDS siant-norm-run siant-sync-probe
                  siant-norm-sync-probe siant-packed-preflight)

# The next two projection schedules use the existing packed V2 and norm
# transformations. No WaveSession symbol enters the original executables.
add_library(siant-wave-session OBJECT ../../src/runtime/session.cpp)
target_compile_definitions(siant-wave-session
    PUBLIC Session=WaveSession infer=wave_infer greedy=wave_greedy
    PRIVATE plan_step=wave_plan_step)
target_link_libraries(siant-wave-session PUBLIC siant_core)
add_library(siant-wave-plan STATIC wave_plan.cpp)
target_link_libraries(siant-wave-plan PUBLIC siant-packed-plan siant-norm-plan)
add_executable(siant-wave-feedback feedback_engine.cpp)
target_compile_definitions(siant-wave-feedback PRIVATE make_layout=wave_layout)
target_link_libraries(siant-wave-feedback PRIVATE siant-wave-session siant-wave-plan)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    foreach(target IN ITEMS siant-wave-session siant-wave-plan siant-wave-feedback)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
    endforeach()
endif()

add_executable(siant-wave-run wave_run.cpp)
target_link_libraries(siant-wave-run PRIVATE siant-wave-session siant-wave-plan)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-wave-run PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
endif()

add_executable(siant-wave-check wave_check.cpp)
target_link_libraries(siant-wave-check PRIVATE siant-wave-session siant-wave-plan)
add_dependencies(siant-wave-check siant-wave-feedback siant-wave-run)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-wave-check PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
endif()
add_test(NAME p6.wave_overlap
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/wave_check.py"
            --check "$<TARGET_FILE:siant-wave-check>" --engine "$<TARGET_FILE:siant-wave-run>"
            --feedback "$<TARGET_FILE:siant-wave-feedback>")
set_tests_properties(p6.wave_overlap PROPERTIES LABELS "p6;offline" TIMEOUT 240)

# Each fault test executes real four-node schedules. Avoid overlapping its
# sanitizer allocation history with other memory-heavy tests under ctest -j.
string(TOUPPER "${CMAKE_BUILD_TYPE}" wave_config)
if("${CMAKE_CXX_FLAGS} ${CMAKE_CXX_FLAGS_${wave_config}}" MATCHES "-fsanitize=")
    set_tests_properties(p6.wave_overlap PROPERTIES RUN_SERIAL TRUE)
endif()
unset(wave_config)

# Opt-in, no dependency from the production or frozen wave binaries.
add_library(siant-wave-gap-session OBJECT EXCLUDE_FROM_ALL ../../src/runtime/session.cpp)
target_compile_definitions(siant-wave-gap-session
    PUBLIC Session=WaveGapSession infer=wave_gap_infer greedy=wave_gap_greedy
    PRIVATE plan_step=wave_gap_step run_cluster=wave_gap_cluster)
target_link_libraries(siant-wave-gap-session PUBLIC siant_core)
add_executable(siant-wave-gap EXCLUDE_FROM_ALL wave_gap.cpp)
target_link_libraries(siant-wave-gap PRIVATE siant-wave-gap-session siant-wave-plan)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    foreach(target IN ITEMS siant-wave-gap-session siant-wave-gap)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
    endforeach()
endif()

add_executable(siant-quant-probe quant_probe.cpp)
target_link_libraries(siant-quant-probe PRIVATE siant_core)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-quant-probe PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
endif()
add_test(NAME p5.quant_probe
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/quant_probe.py"
            "$<TARGET_FILE:siant-quant-probe>")
set_tests_properties(p5.quant_probe PROPERTIES LABELS "p5;replay" TIMEOUT 90)

add_executable(siant-attention-probe attention_probe.cpp)
add_executable(siant-attention-all-probe attention_probe.cpp)
target_compile_definitions(siant-attention-all-probe PRIVATE SIANT_ALL_ATTENTION_POSITIONS)
add_dependencies(siant-attention-all-probe siant-attention-probe)
foreach(target IN ITEMS siant-attention-probe siant-attention-all-probe)
    target_link_libraries(${target} PRIVATE siant_core)
    if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
    endif()
endforeach()
add_test(NAME p5.attention_probe
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/attention_probe.py"
            "$<TARGET_FILE:siant-attention-probe>")
set_tests_properties(p5.attention_probe PROPERTIES LABELS "p5;offline" TIMEOUT 90)
add_test(NAME p5.attention_all_probe
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/attention_probe.py"
            "$<TARGET_FILE:siant-attention-all-probe>" --compare-legacy "$<TARGET_FILE:siant-attention-probe>")
set_tests_properties(p5.attention_all_probe PROPERTIES LABELS "p5;offline" TIMEOUT 90)

add_executable(siant-layer0-probe layer0_probe.cpp)
target_link_libraries(siant-layer0-probe PRIVATE siant_core)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(siant-layer0-probe PRIVATE -Wall -Wextra -Wpedantic -Wconversion -ffp-contract=off)
endif()
add_test(NAME p5.layer0_probe
    COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/layer0_probe.py"
            "$<TARGET_FILE:siant-layer0-probe>")
set_tests_properties(p5.layer0_probe PROPERTIES LABELS "p5;offline" TIMEOUT 90)

add_test(NAME p5.kv_cross
    COMMAND "${Python3_EXECUTABLE}" -IBS "${CMAKE_CURRENT_SOURCE_DIR}/test_kv_cross.py")
set_tests_properties(p5.kv_cross PROPERTIES LABELS "p5;offline" TIMEOUT 30)
