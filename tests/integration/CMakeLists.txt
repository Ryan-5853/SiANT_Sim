# Keep the simulator build independent of the MCU and browser toolchains.
set(endpoint_drivers "$<TARGET_FILE:siant-endpoint-test>")
set(compute_drivers --driver "$<TARGET_FILE:siant-compute-test>")
set(simulator "${CMAKE_BINARY_DIR}/bin/siant-sim")
set(suite "${CMAKE_CURRENT_SOURCE_DIR}")

if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    find_program(SIANT_GIT_PROGRAM git)
    if(SIANT_GIT_PROGRAM)
        add_test(NAME integration.acceptance_cancel
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_acceptance_cancel.py")
        set_tests_properties(integration.acceptance_cancel PROPERTIES LABELS "integration;offline" TIMEOUT 90)
    endif()
    add_test(NAME integration.release_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_release_checks.py")
    set_tests_properties(integration.release_guards PROPERTIES LABELS "integration;offline" TIMEOUT 30)
    add_test(NAME integration.offline_review_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_offline_review.py")
    set_tests_properties(integration.offline_review_guards PROPERTIES LABELS "integration;offline" TIMEOUT 30)
endif()

add_test(NAME integration.lab
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_lab.py" "${simulator}")
set_tests_properties(integration.lab PROPERTIES LABELS "p1;integration" TIMEOUT 90)

add_test(NAME integration.gemv
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_gemv.py" "${simulator}")
set_tests_properties(integration.gemv PROPERTIES LABELS "p2;integration" TIMEOUT 90)

add_test(NAME integration.cluster
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_cluster.py" "${simulator}")
set_tests_properties(integration.cluster PROPERTIES LABELS "p3;integration" TIMEOUT 180)

# Replay the exact W4A8 workload while varying one service time at a time.
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    set(SIANT_LINK_TRACE_DIR "" CACHE PATH "Optional synthetic link service trace")
    if(SIANT_LINK_TRACE_DIR)
        add_test(NAME integration.link_trace_archive
            COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/calibration/trace_audit.py"
                    --check "${SIANT_LINK_TRACE_DIR}"
                    --sha256 "cf5343a161e774a02fcfa8ecb046e5ac5c0708fded61d71d3fcd1349634629a6")
        set_tests_properties(integration.link_trace_archive PROPERTIES
            LABELS "p7;integration;model-assets" TIMEOUT 60)
    endif()
    set(sim_tests "${PROJECT_SOURCE_DIR}/tests/simulator")
    add_executable(siant-board-sensitivity "${sim_tests}/board_sensitivity.cpp")
    target_link_libraries(siant-board-sensitivity PRIVATE siant_core)
    if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
        target_compile_options(siant-board-sensitivity PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
    endif()
    add_test(NAME integration.board_sensitivity
        COMMAND "${Python3_EXECUTABLE}" -I -B -S "${sim_tests}/calibration.py"
                --engine "$<TARGET_FILE:siant-board-sensitivity>")
    set_tests_properties(integration.board_sensitivity PROPERTIES LABELS "p6;offline;integration" TIMEOUT 90)

    set(SIANT_SENSITIVITY_DIR "" CACHE PATH "Optional six-run W4A8 sensitivity evidence")
    if(SIANT_SENSITIVITY_DIR)
        set(sensitivity_pin "5581564098a66a6cf7c38c91d1df470724ef6ced7eefebbfbe87483255e0c613")
        add_test(NAME integration.board_sensitivity_archive
            COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/experiments/board_sensitivity.py"
                --check "${SIANT_SENSITIVITY_DIR}" --sha256 "${sensitivity_pin}")
        add_test(NAME integration.board_sensitivity_independent
            COMMAND "${Python3_EXECUTABLE}" -I -B -S "${sim_tests}/calibration.py"
                --check "${SIANT_SENSITIVITY_DIR}" --sha256 "${sensitivity_pin}")
        set_tests_properties(integration.board_sensitivity_archive integration.board_sensitivity_independent
            PROPERTIES LABELS "p6;model-assets;integration" TIMEOUT 90)
    endif()
endif()

add_test(NAME integration.model_assets
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_model_assets.py")
set_tests_properties(integration.model_assets PROPERTIES LABELS "p4;model-format" TIMEOUT 45)

add_test(NAME integration.acceptance
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_acceptance.py")
set_tests_properties(integration.acceptance PROPERTIES LABELS "integration;offline" TIMEOUT 20)

add_test(NAME p5.rounding_trace
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_rounding_trace.py")
set_tests_properties(p5.rounding_trace PROPERTIES LABELS "p5;reference;integration" TIMEOUT 30)

add_test(NAME p5.greedy_teacher
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_greedy_teacher.py")
set_tests_properties(p5.greedy_teacher PROPERTIES LABELS "p5;reference;integration" TIMEOUT 30)

set(SIANT_CONTEXT_FORCED_DIR "" CACHE PATH "Six SmolLM2 forced context archives")
set(SIANT_CONTEXT_GREEDY_DIR "" CACHE PATH "Six SmolLM2 greedy context archives")
set(SIANT_CONTEXT_TEACHER "" CACHE FILEPATH "HF greedy and conditional predictions on these archives")
if(SIANT_CONTEXT_FORCED_DIR OR SIANT_CONTEXT_GREEDY_DIR OR SIANT_CONTEXT_TEACHER)
    if(NOT (SIANT_CONTEXT_FORCED_DIR AND SIANT_CONTEXT_GREEDY_DIR AND SIANT_CONTEXT_TEACHER))
        message(FATAL_ERROR "Context evidence needs both archive roots and the teacher report")
    endif()
    add_test(NAME p5.context_archive
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_context_archive.py"
            --forced "${SIANT_CONTEXT_FORCED_DIR}" --greedy "${SIANT_CONTEXT_GREEDY_DIR}"
            --teacher "${SIANT_CONTEXT_TEACHER}")
    set_tests_properties(p5.context_archive PROPERTIES
        LABELS "p5;reference;model-assets;integration" TIMEOUT 600 RUN_SERIAL TRUE)
endif()

set(SIANT_MODEL_DIR "" CACHE PATH "Optional directory of verified f32, w8a8 and w4a8 images")
if(SIANT_MODEL_DIR)
    foreach(precision IN ITEMS f32 w8a8 w4a8)
        add_test(NAME p5.image_${precision}
            COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/models/smollm2.py"
                    verify "${SIANT_MODEL_DIR}/${precision}/manifest.json")
        set_tests_properties(p5.image_${precision} PROPERTIES LABELS "p5;model-assets" TIMEOUT 60)
    endforeach()
endif()

set(SIANT_REFERENCE_PYTHON "" CACHE FILEPATH "Linux Python with tools/reference/requirements.txt")
set(SIANT_BALANCED_DIR "" CACHE PATH "Optional locked SmolLM2 channel search and converted images")
set(SIANT_ROW_FIT_DIR "" CACHE PATH "Optional locked SmolLM2 W4 fitted image and step table")
if(SIANT_REFERENCE_PYTHON)
    add_test(NAME p6.row_contract
        COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${suite}/check_rows.py")
    set_tests_properties(p6.row_contract PROPERTIES LABELS "p6;reference;model-format" TIMEOUT 30)
    if(SIANT_ROW_FIT_DIR AND SIANT_MODEL_DIR)
        add_test(NAME p6.row_image
            COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${suite}/check_rows.py"
                    --canonical "${SIANT_MODEL_DIR}" --fitted "${SIANT_ROW_FIT_DIR}" --simulator "${simulator}")
        set_tests_properties(p6.row_image PROPERTIES LABELS "p6;reference;integration;model-assets"
            TIMEOUT 480 RUN_SERIAL TRUE ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
    endif()
    add_test(NAME p5.channel_contract
        COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${suite}/check_channels.py")
    set_tests_properties(p5.channel_contract PROPERTIES LABELS "p5;reference;model-format" TIMEOUT 30)
    if(SIANT_BALANCED_DIR AND SIANT_MODEL_DIR)
        add_test(NAME p5.channel_images
            COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${suite}/check_channels.py"
                    --canonical "${SIANT_MODEL_DIR}" --balanced "${SIANT_BALANCED_DIR}" --simulator "${simulator}")
        set_tests_properties(p5.channel_images PROPERTIES LABELS "p5;reference;integration;model-assets"
            TIMEOUT 650 RUN_SERIAL TRUE ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
    endif()
    add_test(NAME p6.qwen_quant_rules
        COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${suite}/check_qwen_quant.py")
    set_tests_properties(p6.qwen_quant_rules PROPERTIES
        LABELS "p6;reference" TIMEOUT 45 ENVIRONMENT "OPENBLAS_NUM_THREADS=1")
    add_test(NAME p5.reference_contract
        COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${suite}/check_oracle.py")
    set_tests_properties(p5.reference_contract PROPERTIES LABELS "p5;reference" TIMEOUT 30)
    if(SIANT_MODEL_DIR)
        add_test(NAME p5.reference_decoder
            COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${suite}/check_oracle.py"
                    --images "${SIANT_MODEL_DIR}" --simulator "${simulator}")
        set_tests_properties(p5.reference_decoder PROPERTIES LABELS "p5;reference;integration"
            TIMEOUT 360 ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
    endif()
endif()

add_test(NAME p6.design_contract
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_design.py")
set_tests_properties(p6.design_contract PROPERTIES LABELS "p6;integration" TIMEOUT 30)
add_test(NAME p7.calibration
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_calibration.py" --simulator "${simulator}")
set_tests_properties(p7.calibration PROPERTIES LABELS "p7;integration" TIMEOUT 120)
add_test(NAME p6.qwen_storage
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_qwen_assets.py")
set_tests_properties(p6.qwen_storage PROPERTIES LABELS "p6;model-format" TIMEOUT 30)
set(SIANT_QWEN_SOURCE "" CACHE PATH "Optional pinned source for the Qwen text census")
set(SIANT_QWEN_FIXTURES "" CACHE PATH "Optional full 24-layer reference with head/manifest.json")
set(SIANT_QWEN_CHECK_PYTHON "" CACHE FILEPATH "Python with CPU torch for the independent weight check")
set(SIANT_QWEN_QUANT_IMAGES "" CACHE PATH "Parent of qwen-decoder-{w8a8,w4a8}-v1")
if(SIANT_QWEN_QUANT_IMAGES AND SIANT_QWEN_CHECK_PYTHON AND SIANT_QWEN_SOURCE)
    add_test(NAME p6.qwen_quant_weights
        COMMAND "${SIANT_QWEN_CHECK_PYTHON}" -B "${suite}/check_qwen_quant.py"
                --source "${SIANT_QWEN_SOURCE}" --images "${SIANT_QWEN_QUANT_IMAGES}")
    set_tests_properties(p6.qwen_quant_weights PROPERTIES LABELS "p6;reference;model-assets"
        TIMEOUT 360 RUN_SERIAL TRUE ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=2;HF_HUB_OFFLINE=1")
endif()
if(SIANT_QWEN_SOURCE OR SIANT_QWEN_FIXTURES)
    set(check_qwen_args "")
    if(SIANT_QWEN_SOURCE)
        list(APPEND check_qwen_args --source "${SIANT_QWEN_SOURCE}")
    endif()
    if(SIANT_QWEN_FIXTURES)
        list(APPEND check_qwen_args --decoder "${SIANT_QWEN_FIXTURES}")
    endif()
    add_test(NAME p6.qwen_inventory
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_qwen_assets.py" ${check_qwen_args})
    set_tests_properties(p6.qwen_inventory PROPERTIES LABELS "p6;model-assets" TIMEOUT 180)
endif()
set(SIANT_DESIGN_DIR "" CACHE PATH "Optional compact decoder design suite with design.json")
if(SIANT_DESIGN_DIR)
    add_test(NAME p6.design_report
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_design.py" --archive "${SIANT_DESIGN_DIR}")
    set_tests_properties(p6.design_report PROPERTIES LABELS "p6;integration" TIMEOUT 60)
endif()

add_test(NAME integration.arm_evidence
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_arm_evidence.py")
set_tests_properties(integration.arm_evidence PROPERTIES LABELS "fw-replay;integration" TIMEOUT 30)

add_test(NAME integration.feedback_contract
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_feedback_test.py")
set_tests_properties(integration.feedback_contract PROPERTIES LABELS "fw-replay;integration" TIMEOUT 30)

if(SIANT_TEST_FIRMWARE)
    list(APPEND endpoint_drivers "$<TARGET_FILE:siant-fw-endpoint>")
    list(APPEND compute_drivers --driver "$<TARGET_FILE:siant-fw-compute>")
    add_test(NAME integration.board
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_board.py" "${simulator}" ${endpoint_drivers})
    set_tests_properties(integration.board PROPERTIES LABELS "fw-config;integration" TIMEOUT 90)
    if(TARGET siant-fw-replay AND TARGET siant-export-replay)
        set(feedback_args "${suite}/check_feedback.py" --driver "$<TARGET_FILE:siant-fw-replay>"
            --engine "$<TARGET_FILE:siant-feedback-engine>" --exporter "${CMAKE_BINARY_DIR}/bin/siant-export-replay")
        add_test(NAME integration.feedback_decode COMMAND "${Python3_EXECUTABLE}" -B ${feedback_args}
            --model tiny-dense --precision w4a8 --schedule paired)
        add_test(NAME integration.feedback_eos COMMAND "${Python3_EXECUTABLE}" -B ${feedback_args}
            --model tiny-zero --precision f32 --schedule pipeline)
        set_tests_properties(integration.feedback_decode integration.feedback_eos PROPERTIES
            LABELS "p6;p7;fw-replay;integration" TIMEOUT 90)
        if(SIANT_REFERENCE_PYTHON AND SIANT_MODEL_DIR)
            add_test(NAME integration.feedback_model COMMAND "${SIANT_REFERENCE_PYTHON}" -B ${feedback_args}
                --model smollm2 --precision w4a8 --schedule paired
                --manifest "${SIANT_MODEL_DIR}/w4a8/manifest.json")
            set_tests_properties(integration.feedback_model PROPERTIES LABELS "p6;p7;fw-replay;model-assets;integration"
                TIMEOUT 600 RUN_SERIAL TRUE ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
        endif()
        set(cluster_replay "${Python3_EXECUTABLE}" -B "${suite}/check_cluster_replay.py"
            --driver "$<TARGET_FILE:siant-fw-replay>"
            --exporter "${CMAKE_BINARY_DIR}/bin/siant-export-replay")
        if(SIANT_FW_BUILD_TESTS AND SIANT_FW_ST_ROOT AND SIANT_FW_UNICORN_WHEEL)
            add_test(NAME integration.feedback_arm COMMAND "${Python3_EXECUTABLE}" -B
                "${suite}/check_feedback_matrix.py" ${feedback_args}
                --model tiny-dense --precision w8a8 --schedule pipeline --transport all
                --st-root "${SIANT_FW_ST_ROOT}" --wheel "${SIANT_FW_UNICORN_WHEEL}")
            set_tests_properties(integration.feedback_arm PROPERTIES
                LABELS "p6;p7;fw-replay;fw-boot;integration" TIMEOUT 600 RUN_SERIAL TRUE)
            add_test(NAME integration.arm_replay
                COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_arm_replay.py"
                    --driver "$<TARGET_FILE:siant-fw-replay>"
                    --exporter "${CMAKE_BINARY_DIR}/bin/siant-export-replay"
                    --st-root "${SIANT_FW_ST_ROOT}" --wheel "${SIANT_FW_UNICORN_WHEEL}"
                    --precisions w8a8 --jobs 2 --transport all)
            set_tests_properties(integration.arm_replay PROPERTIES
                LABELS "p6;p7;fw-replay;fw-boot;integration" TIMEOUT 600 RUN_SERIAL TRUE)
        endif()
        add_test(NAME integration.cluster_replay COMMAND ${cluster_replay})
        set_tests_properties(integration.cluster_replay PROPERTIES
            LABELS "p6;p7;fw-replay;integration" TIMEOUT 240)
        if(SIANT_MODEL_DIR)
            add_test(NAME integration.cluster_replay_assets COMMAND ${cluster_replay}
                --images "${SIANT_MODEL_DIR}" --real-only)
            set_tests_properties(integration.cluster_replay_assets PROPERTIES
                LABELS "p6;p7;fw-replay;model-assets;integration" TIMEOUT 1500 RUN_SERIAL TRUE)
        endif()
    endif()
endif()

add_test(NAME integration.tiny_replay
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/experiments/replay_tiny.py"
            --simulator "${simulator}" ${compute_drivers})
set_tests_properties(integration.tiny_replay PROPERTIES LABELS "p4;p7;integration" TIMEOUT 180)

add_test(NAME integration.lab_vectors
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_lab_vectors.py")
set_tests_properties(integration.lab_vectors PROPERTIES LABELS "fw-config;integration" TIMEOUT 30)
set(SIANT_HAL_BOARDS_DIR "" CACHE PATH "Optional directory with two verified hal-tick-rx{0,2} CubeMX runs")
if(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND SIANT_TEST_FIRMWARE AND SIANT_FW_BUILD_TESTS
   AND SIANT_FW_ST_ROOT AND SIANT_H723_SUITE)
    add_test(NAME integration.autoboot_limits
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_autoboot_limits.py"
                --st-root "${SIANT_FW_ST_ROOT}" --suite "${SIANT_H723_SUITE}")
    set_tests_properties(integration.autoboot_limits PROPERTIES
        LABELS "firmware;integration;fw-build;fw-boot;model-assets" TIMEOUT 240)
endif()
if(SIANT_TEST_FIRMWARE AND SIANT_FW_BUILD_TESTS AND SIANT_HAL_BOARDS_DIR)
    if(NOT SIANT_FW_ST_ROOT)
        message(FATAL_ERROR "SIANT_HAL_BOARDS_DIR also needs the verified SIANT_FW_ST_ROOT")
    endif()
    set(hal_options --boards "${SIANT_HAL_BOARDS_DIR}" --st-root "${SIANT_FW_ST_ROOT}")
    if(SIANT_FW_UNICORN_WHEEL)
        list(APPEND hal_options --wheel "${SIANT_FW_UNICORN_WHEEL}")
    endif()
    add_test(NAME integration.cubemx_command
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_cubemx_runtime.py" ${hal_options})
    add_test(NAME integration.cubemx_ram
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_cubemx_runtime.py" ${hal_options} --ram-selftest)
    set_tests_properties(integration.cubemx_command integration.cubemx_ram PROPERTIES
        LABELS "fw-config;fw-build;fw-boot;integration" TIMEOUT 240)
endif()

add_test(NAME integration.pin_review
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_pins.py")
set_tests_properties(integration.pin_review PROPERTIES LABELS "fw-config;integration" TIMEOUT 30)

add_test(NAME integration.link_map
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_board_suite.py")
set_tests_properties(integration.link_map PROPERTIES LABELS "fw-config;integration" TIMEOUT 30)
set(SIANT_H723_SUITE "" CACHE PATH "Optional complete eight-project Linux HAL archive")
set(SIANT_FEEDBACK_RUNS "" CACHE PATH "Optional live five-route reference archive (runs directory)")
set(SIANT_RESUME_RUNTIME "" CACHE PATH "Sealed independent HAL readbacks and C peers")
set(SIANT_STEADY_RUNTIME "" CACHE PATH "Sealed continuous sessions for cache checks")
set(SIANT_QWEN_GREEDY_DIR "" CACHE PATH "Two compact Qwen 512-position greedy archives")
set(SIANT_HOST_ARCHIVE_DIR "" CACHE PATH "Eight completed static Linux sessions")
set(SIANT_LAB_ASSETS "" CACHE PATH "Trusted lab root used by tools/acceptance.py")
set(SIANT_LAB_INPUTS "" CACHE FILEPATH "Exact lab profile used for this test matrix")
set(SIANT_RELEASE_REVISION "" CACHE STRING "Full Git commit ID of the source under test")
if(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND NOT CMAKE_CROSSCOMPILING)
    add_test(NAME p5.kv_f32 COMMAND "${Python3_EXECUTABLE}" -IBS
             "${PROJECT_SOURCE_DIR}/tests/simulator/test_kv_f32.py")
    set_tests_properties(p5.kv_f32 PROPERTIES LABELS "p5;integration;offline" TIMEOUT 30)
    if(SIANT_RESUME_RUNTIME)
        if(NOT SIANT_STEADY_RUNTIME OR NOT SIANT_FEEDBACK_RUNS)
            message(FATAL_ERROR "SIANT_RESUME_RUNTIME needs SIANT_STEADY_RUNTIME and SIANT_FEEDBACK_RUNS")
        endif()
        add_test(NAME integration.kv_f32
            COMMAND "${Python3_EXECUTABLE}" -IBS "${PROJECT_SOURCE_DIR}/tests/simulator/kv_f32.py"
                --runs "${SIANT_FEEDBACK_RUNS}" --runtime "${SIANT_STEADY_RUNTIME}" --resume "${SIANT_RESUME_RUNTIME}"
                --index "${SIANT_FEEDBACK_RUNS}/7dcd8eb/reference/index.json"
                --check "${SIANT_FEEDBACK_RUNS}/7dcd8eb/kv-f32.json")
        set_tests_properties(integration.kv_f32 PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 150)
    endif()
endif()
if(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND NOT CMAKE_CROSSCOMPILING)
    find_program(ORDERED_HOST_CC cc)
    if(ORDERED_HOST_CC)
        add_test(NAME p5.ordered_ops
            COMMAND "${Python3_EXECUTABLE}" -IBS "${PROJECT_SOURCE_DIR}/tests/simulator/ordered_ops.py"
                --source "${suite}/ordered_ops.c")
        set_tests_properties(p5.ordered_ops PROPERTIES LABELS "p5;integration;reference" TIMEOUT 60)
    endif()
endif()
set(SIANT_ORDERED_DIR "" CACHE PATH "Optional intervention studies of F32 arithmetic order")
set(SIANT_NATIVE_ORACLE_PYTHON "" CACHE FILEPATH "Optional CPU-only Transformers 4.52.4 environment")
set(SIANT_DOUBLE_REPORT "" CACHE FILEPATH "Optional double-precision controls for the native F32 path")
set(SIANT_NATIVE_MODEL_SOURCE "" CACHE PATH "Local, locked SmolLM2 BF16 source")
add_test(NAME integration.sequential_guards
    COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_sequential_native.py")
set_tests_properties(integration.sequential_guards PROPERTIES LABELS "p5;integration;offline" TIMEOUT 30)
set(SIANT_SEQUENTIAL_REPORT "" CACHE FILEPATH "Optional native sequential and teacher-forced comparison")
if(SIANT_SEQUENTIAL_REPORT)
    # Reproducing these failures does not grant numeric approval.
    set(sequential_sha "3eadc8d5a80125450fe7b7085412517f45c01ae9c7b715924c34118a27dbc5d8")
    add_test(NAME integration.sequential_archive
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_sequential_native.py"
            --check "${SIANT_SEQUENTIAL_REPORT}" --sha256 "${sequential_sha}")
    set_tests_properties(integration.sequential_archive PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 90)
    if(SIANT_NATIVE_ORACLE_PYTHON AND SIANT_NATIVE_MODEL_SOURCE AND SIANT_FEEDBACK_RUNS)
        add_test(NAME integration.sequential_replay
            COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${suite}/test_sequential_native.py" --replay
                --source "${SIANT_NATIVE_MODEL_SOURCE}" --runs "${SIANT_FEEDBACK_RUNS}"
                --sha256 "${sequential_sha}")
        set_tests_properties(integration.sequential_replay PROPERTIES LABELS "p5;integration;model-assets"
            ENVIRONMENT "OMP_NUM_THREADS=1;MKL_NUM_THREADS=1;OPENBLAS_NUM_THREADS=1;HF_HUB_OFFLINE=1;TRANSFORMERS_OFFLINE=1"
            TIMEOUT 1800 RUN_SERIAL TRUE)
    endif()
endif()
add_test(NAME integration.quality_guards
    COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_quality_audit.py")
set_tests_properties(integration.quality_guards PROPERTIES LABELS "p5;p6;integration;offline" TIMEOUT 30)
add_test(NAME integration.quality_restore_guards
    COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_quality_restore.py")
set_tests_properties(integration.quality_restore_guards PROPERTIES LABELS "p5;p6;integration;offline" TIMEOUT 30)

# A corpus, older reports and six images may be restored independently of SIANT_MODEL_DIR.
set(SIANT_QUALITY_MODELS "" CACHE PATH "Root with the D5 source, images, calibration and historical reports")
set(SIANT_QUALITY_REPORT "" CACHE FILEPATH "Optional fixed and held-out SmolLM2 metrics")
if(SIANT_QUALITY_REPORT AND NOT SIANT_QUALITY_MODELS)
    message(FATAL_ERROR "SIANT_QUALITY_REPORT requires an explicit SIANT_QUALITY_MODELS root")
endif()
if(SIANT_QUALITY_MODELS)
    set(restore_args --models "${SIANT_QUALITY_MODELS}")
    if(SIANT_QUALITY_REPORT)
        list(APPEND restore_args --report "${SIANT_QUALITY_REPORT}")
    endif()
    add_test(NAME integration.quality_restore
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_quality_restore.py" ${restore_args})
    set_tests_properties(integration.quality_restore PROPERTIES LABELS "p5;p6;integration;model-assets"
        FIXTURES_SETUP quality_inputs TIMEOUT 120)
endif()
if(SIANT_QUALITY_REPORT)
    set(quality_args --models "${SIANT_QUALITY_MODELS}" --sha256 "f6233e7d1a0d7f2c6a354c0919161bc3de49932633a7c634706c4add1ce23d5b")
    add_test(NAME integration.quality_archive
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_quality_audit.py"
            --check "${SIANT_QUALITY_REPORT}" ${quality_args})
    set_tests_properties(integration.quality_archive PROPERTIES LABELS "p5;p6;integration;model-assets"
        FIXTURES_REQUIRED quality_inputs FIXTURES_SETUP quality_report TIMEOUT 120)
    if(SIANT_NATIVE_ORACLE_PYTHON)
        add_test(NAME integration.quality_replay
            COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${suite}/test_quality_audit.py" --replay ${quality_args})
        set_tests_properties(integration.quality_replay PROPERTIES LABELS "p5;p6;integration;model-assets"
            ENVIRONMENT "OMP_NUM_THREADS=2;MKL_NUM_THREADS=2;OPENBLAS_NUM_THREADS=1;HF_HUB_OFFLINE=1;TRANSFORMERS_OFFLINE=1;TOKENIZERS_PARALLELISM=false"
            FIXTURES_REQUIRED quality_report TIMEOUT 2400 RUN_SERIAL TRUE)
    endif()
endif()

add_test(NAME p6.ack_samples
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tests/simulator/ack_samples_test.py")
set_tests_properties(p6.ack_samples PROPERTIES LABELS "p6;integration;offline" TIMEOUT 30)
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    add_test(NAME integration.export_interrupt
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_offline_export.py")
    set_tests_properties(integration.export_interrupt PROPERTIES LABELS "p5;p6;integration;offline" TIMEOUT 60)
endif()

add_test(NAME integration.combined_w4_guards
    COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_combined_w4.py")
add_test(NAME integration.combined_w4_replay_guards
    COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_replay_combined_w4.py")
set_tests_properties(integration.combined_w4_guards integration.combined_w4_replay_guards
    PROPERTIES LABELS "p5;p6;integration;offline" TIMEOUT 30)
set(SIANT_COMBINED_W4_DIR "" CACHE PATH "Optional fixed W4 selection, quality and native probe reports")
if(SIANT_COMBINED_W4_DIR)
    if(NOT SIANT_QUALITY_REPORT OR NOT SIANT_QUALITY_MODELS)
        message(FATAL_ERROR "Combined W4 requires the frozen baseline and the quality model root")
    endif()
    set(combined_args --models "${SIANT_QUALITY_MODELS}" --baseline "${SIANT_QUALITY_REPORT}"
        --check "${SIANT_COMBINED_W4_DIR}")
    add_test(NAME integration.combined_w4_archive
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_combined_w4.py" ${combined_args}
            --admission "${SIANT_COMBINED_W4_DIR}/admission.json")
    set_tests_properties(integration.combined_w4_archive PROPERTIES LABELS "p5;p6;integration;model-assets"
        FIXTURES_REQUIRED quality_report FIXTURES_SETUP combined_w4 TIMEOUT 120)
    if(SIANT_NATIVE_ORACLE_PYTHON)
        add_test(NAME integration.combined_w4_replay
            COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IBS "${suite}/replay_combined_w4.py"
                ${combined_args} --simulator "${simulator}")
        set_tests_properties(integration.combined_w4_replay PROPERTIES LABELS "p5;p6;integration;model-assets"
            ENVIRONMENT "OMP_NUM_THREADS=2;MKL_NUM_THREADS=2;OPENBLAS_NUM_THREADS=1;HF_HUB_OFFLINE=1;TRANSFORMERS_OFFLINE=1;TOKENIZERS_PARALLELISM=false"
            FIXTURES_REQUIRED combined_w4 RUN_SERIAL TRUE TIMEOUT 2400)
    endif()
endif()

set(SIANT_F32_NUMERIC "" CACHE PATH "Optional original short F32 residual and rounding reports")
if(SIANT_F32_NUMERIC)
    if(NOT SIANT_FEEDBACK_RUNS OR NOT SIANT_DOUBLE_REPORT OR NOT SIANT_SEQUENTIAL_REPORT OR NOT SIANT_ORDERED_DIR)
        message(FATAL_ERROR "The F32 witness requires all four long-form comparison sources")
    endif()
    add_test(NAME integration.f32_witness
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_f32_witness.py"
            --numeric "${SIANT_F32_NUMERIC}" --native "${SIANT_FEEDBACK_RUNS}/d5-native-512/comparison.json"
            --double "${SIANT_DOUBLE_REPORT}" --sequential "${SIANT_SEQUENTIAL_REPORT}" --ordered "${SIANT_ORDERED_DIR}")
    set_tests_properties(integration.f32_witness PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 90)
endif()

# The lightweight checks use only the interpreter's standard library.
foreach(case IN ITEMS decoder_compact decoder_history)
    add_test(NAME integration.${case}_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_${case}.py")
    set_tests_properties(integration.${case}_guards PROPERTIES LABELS "p5;p6;integration;offline" TIMEOUT 60)
endforeach()
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    add_test(NAME integration.qwen_staging
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_qwen_context_staged.py")
    set_tests_properties(integration.qwen_staging PROPERTIES LABELS "p6;integration;offline" TIMEOUT 60)
    # The scalar diagnostics deliberately use the same system expf as the ordered CPU.
    execute_process(COMMAND "${Python3_EXECUTABLE}" -IBS -c "import ctypes; ctypes.CDLL('libm.so.6').expf"
        RESULT_VARIABLE has_math_library ERROR_QUIET)
    if(has_math_library EQUAL 0)
        add_test(NAME integration.quant_projection_guards
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_quantized_projection.py")
        set_tests_properties(integration.quant_projection_guards PROPERTIES LABELS "p5;integration;offline" TIMEOUT 45)
        if(SIANT_MODEL_DIR)
            add_test(NAME integration.quant_projection
                COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_quantized_projection.py"
                    --models "${SIANT_MODEL_DIR}" --probe "$<TARGET_FILE:siant-quant-probe>")
            set_tests_properties(integration.quant_projection PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 180)
        endif()
        add_test(NAME integration.quant_attention_guards
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_quantized_attention.py")
        set_tests_properties(integration.quant_attention_guards PROPERTIES LABELS "p5;integration;offline" TIMEOUT 60)
        if(SIANT_MODEL_DIR AND SIANT_STREAM_TIMING_DIR)
            add_test(NAME integration.quant_attention
                COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_quantized_attention.py"
                    --models "${SIANT_MODEL_DIR}" --timing "${SIANT_STREAM_TIMING_DIR}"
                    --probe "$<TARGET_FILE:siant-attention-probe>")
            set_tests_properties(integration.quant_attention PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 300)
        endif()
        add_test(NAME integration.quant_attention_all_guards
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_quantized_attention_all.py")
        set_tests_properties(integration.quant_attention_all_guards PROPERTIES LABELS "p5;integration;offline" TIMEOUT 60)
        if(SIANT_MODEL_DIR AND SIANT_STREAM_TIMING_DIR)
            add_test(NAME integration.quant_attention_all
                COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_quantized_attention_all.py"
                    --models "${SIANT_MODEL_DIR}" --timing "${SIANT_STREAM_TIMING_DIR}"
                    --probe "$<TARGET_FILE:siant-attention-all-probe>")
            set_tests_properties(integration.quant_attention_all PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 1200)
        endif()
        if(SIANT_REFERENCE_PYTHON)
            add_test(NAME integration.quant_layer0_guards
                COMMAND "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/test_quantized_layer0.py")
            set_tests_properties(integration.quant_layer0_guards PROPERTIES
                LABELS "p5;integration;reference" TIMEOUT 60
                ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
            if(SIANT_MODEL_DIR AND SIANT_STREAM_TIMING_DIR)
                add_test(NAME integration.quant_layer0
                    COMMAND "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/check_quantized_layer0.py"
                        --models "${SIANT_MODEL_DIR}" --timing "${SIANT_STREAM_TIMING_DIR}"
                        --probe "$<TARGET_FILE:siant-layer0-probe>")
                set_tests_properties(integration.quant_layer0 PROPERTIES
                    LABELS "p5;integration;reference;model-assets" TIMEOUT 600
                    ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
            endif()
            add_test(NAME integration.ordered_f32_guards
                COMMAND "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/test_ordered_f32_512.py")
            set_tests_properties(integration.ordered_f32_guards PROPERTIES
                LABELS "p5;integration;reference" TIMEOUT 75
                ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
            add_test(NAME integration.ordered_greedy_guards
                COMMAND "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/test_ordered_greedy_512.py")
            set_tests_properties(integration.ordered_greedy_guards PROPERTIES
                LABELS "p5;integration;reference" TIMEOUT 75
                ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
            if(SIANT_MODEL_DIR AND SIANT_FEEDBACK_RUNS)
                add_test(NAME integration.ordered_greedy_f32
                    COMMAND "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/check_ordered_f32_512.py"
                        --models "${SIANT_MODEL_DIR}" --runs "${SIANT_FEEDBACK_RUNS}")
                set_tests_properties(integration.ordered_greedy_f32 PROPERTIES
                    LABELS "p5;integration;reference;model-assets" TIMEOUT 1500
                    ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
                foreach(precision IN ITEMS w8a8 w4a8)
                    add_test(NAME integration.ordered_greedy_${precision}
                        COMMAND "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/check_ordered_greedy_512.py"
                            --models "${SIANT_MODEL_DIR}" --runs "${SIANT_FEEDBACK_RUNS}" --precision "${precision}")
                    set_tests_properties(integration.ordered_greedy_${precision} PROPERTIES
                        LABELS "p5;integration;reference;model-assets" TIMEOUT 1200
                        ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
                endforeach()
            endif()
        endif()
    endif()
endif()

set(SIANT_DECODER_DIGEST_DIR "" CACHE PATH "Optional compact decoder archive from 04fc1c4")
if(SIANT_DECODER_DIGEST_DIR)
    if(NOT SIANT_FEEDBACK_RUNS)
        message(FATAL_ERROR "SIANT_DECODER_DIGEST_DIR needs SIANT_FEEDBACK_RUNS for the original ledgers")
    endif()
    add_test(NAME integration.decoder_digest_archive
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_decoder_history.py"
            --reports "${SIANT_DECODER_DIGEST_DIR}" --history "${SIANT_FEEDBACK_RUNS}/d4273f8"
            --archive-sha256 "511756bc38bf5c7fa9575a371b5641701961ee257ab485ccd8ed5df61664069a" --revision 04fc1c4b79c1 --ledgers)
    set_tests_properties(integration.decoder_digest_archive PROPERTIES LABELS "p5;p6;integration;model-assets"
        TIMEOUT 300 RUN_SERIAL TRUE)
    if(SIANT_REFERENCE_PYTHON AND SIANT_QUALITY_MODELS)
        add_test(NAME integration.decoder_digest_replay
            COMMAND "${SIANT_REFERENCE_PYTHON}" -IBS "${suite}/check_decoder_history.py"
                --history "${SIANT_FEEDBACK_RUNS}/d4273f8" --models "${SIANT_QUALITY_MODELS}"
                --simulator "${simulator}" --revision "${SIANT_REVISION}")
        set_tests_properties(integration.decoder_digest_replay PROPERTIES LABELS "p5;p6;integration;model-assets"
            ENVIRONMENT "OMP_NUM_THREADS=1;MKL_NUM_THREADS=1;OPENBLAS_NUM_THREADS=1;TOKENIZERS_PARALLELISM=false"
            TIMEOUT 2400 RUN_SERIAL TRUE)
    endif()
endif()

if(SIANT_REFERENCE_PYTHON)
    set(sampling "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/test_smollm2_run.py")
    set(sampling_env "OMP_NUM_THREADS=1;MKL_NUM_THREADS=1;OPENBLAS_NUM_THREADS=1;TOKENIZERS_PARALLELISM=false")
    add_test(NAME integration.sampling_guards COMMAND ${sampling})
    set_tests_properties(integration.sampling_guards PROPERTIES LABELS "p5;integration;reference"
        ENVIRONMENT "${sampling_env}" TIMEOUT 60)
    if(SIANT_MODEL_DIR)
        add_test(NAME integration.sampling_runs
            COMMAND ${sampling} --images "${SIANT_MODEL_DIR}" --simulator "${simulator}")
        set_tests_properties(integration.sampling_runs PROPERTIES LABELS "p5;integration;model-assets"
            ENVIRONMENT "${sampling_env}" TIMEOUT 600)
    endif()
    if(SIANT_FEEDBACK_RUNS AND SIANT_QUALITY_MODELS)
        add_test(NAME integration.sampling_history
            COMMAND ${sampling} --historical "${SIANT_FEEDBACK_RUNS}/d4273f8" --models "${SIANT_QUALITY_MODELS}")
        set_tests_properties(integration.sampling_history PROPERTIES LABELS "p5;integration;model-assets"
            ENVIRONMENT "${sampling_env}" TIMEOUT 600)
    endif()
endif()
if(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND NOT CMAKE_CROSSCOMPILING)
    if(SIANT_HOST_ARCHIVE_DIR)
        # This group is opt-in. The standalone simulator needs no archive or browser.
        if(NOT SIANT_FEEDBACK_RUNS OR NOT SIANT_H723_SUITE OR NOT SIANT_STEADY_RUNTIME OR
           NOT SIANT_RESUME_RUNTIME OR NOT SIANT_TEST_WEBUI OR NOT SIANT_RELEASE_REVISION OR
           NOT SIANT_LAB_ASSETS OR NOT SIANT_LAB_INPUTS)
            message(FATAL_ERROR "For the complete archive suite use tools/acceptance.py --preset cross --assets <lab>")
        endif()
        set(review_dir "${PROJECT_SOURCE_DIR}/tools/review")
        file(READ "${review_dir}/official.json" official)
        string(JSON generation_sha GET "${official}" generation)
        add_test(NAME integration.generation_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/generation_evidence.py"
                --verify "${SIANT_FEEDBACK_RUNS}/d9387a0" --suite "${SIANT_H723_SUITE}"
                --runs "${SIANT_FEEDBACK_RUNS}" --index-sha256 "${generation_sha}")
        add_test(NAME integration.kv_cross_512
            COMMAND "${Python3_EXECUTABLE}" -IBS "${PROJECT_SOURCE_DIR}/tests/simulator/kv_cross.py"
                --runs "${SIANT_FEEDBACK_RUNS}" --runtime "${SIANT_STEADY_RUNTIME}" --through 511
                --w8-review-sha256 15e69e20d986709d0ed2b07d60d48df8d1733e507fb4d191a81c41d942ba88e6
                --check "${SIANT_FEEDBACK_RUNS}/9fb092e/kv-through-511.json")
        add_test(NAME integration.raw_inputs
            COMMAND "${Python3_EXECUTABLE}" -IBS "${review_dir}/raw_inputs.py"
                --assets "${SIANT_LAB_ASSETS}" --inputs "${SIANT_LAB_INPUTS}")
        add_test(NAME integration.lab_review
            COMMAND "${Python3_EXECUTABLE}" -IBS "${review_dir}/lab_review.py"
                --runs "${SIANT_FEEDBACK_RUNS}" --suite "${SIANT_H723_SUITE}"
                --host "${SIANT_HOST_ARCHIVE_DIR}" --steady "${SIANT_STEADY_RUNTIME}"
                --revision "${SIANT_RELEASE_REVISION}")
        set_tests_properties(integration.generation_archive integration.kv_cross_512 integration.raw_inputs
            PROPERTIES LABELS "p7;integration;model-assets;fw-replay" TIMEOUT 300)
        set_tests_properties(integration.lab_review PROPERTIES LABELS "p7;integration;webui;model-assets"
            TIMEOUT 900 RUN_SERIAL TRUE)
    endif()

    add_test(NAME integration.qwen_replay_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_replay_qwen_greedy_512.py")
    add_test(NAME integration.qwen_resource_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${PROJECT_SOURCE_DIR}/tests/simulator/test_qwen_resources.py")
    set_tests_properties(integration.qwen_replay_guards integration.qwen_resource_guards PROPERTIES
        LABELS "p6;integration;offline;qwen-experiment" TIMEOUT 60)
    if(SIANT_QWEN_GREEDY_DIR)
        set(qwen_env "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1;MKL_NUM_THREADS=1;NUMEXPR_NUM_THREADS=1")
        if(SIANT_REFERENCE_PYTHON)
            add_test(NAME integration.qwen_greedy_guards
                COMMAND "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/test_qwen_greedy_512.py")
            set_tests_properties(integration.qwen_greedy_guards PROPERTIES
                LABELS "p6;integration;reference;qwen-experiment" ENVIRONMENT "${qwen_env}" TIMEOUT 90)
        endif()
        set(qwen_pins "${PROJECT_SOURCE_DIR}/tools/review/qwen.sha256")
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${qwen_pins}")
        foreach(lane IN ITEMS w8a8 w4a8)
            file(STRINGS "${qwen_pins}" reference_line
                REGEX "^[0-9a-f]+  7fe1345/qwen-greedy-512/${lane}/reference[.]json$")
            string(REGEX REPLACE "  .*" "" reference_pin "${reference_line}")
            list(LENGTH reference_line nlines)
            string(LENGTH "${reference_pin}" npin)
            if(NOT nlines EQUAL 1 OR NOT npin EQUAL 64)
                message(FATAL_ERROR "Missing or duplicate Qwen digest for ${lane}")
            endif()
            set(qwen_archive "${SIANT_QWEN_GREEDY_DIR}/${lane}")
            add_test(NAME integration.qwen_greedy_${lane}
                COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_qwen_greedy_512.py"
                    --precision "${lane}" --check "${qwen_archive}" --sha256 "${reference_pin}")
            add_test(NAME integration.qwen_resources_${lane}
                COMMAND "${Python3_EXECUTABLE}" -IBS "${PROJECT_SOURCE_DIR}/tests/simulator/qwen_resources.py"
                    --run "${qwen_archive}")
            set_tests_properties(integration.qwen_greedy_${lane} integration.qwen_resources_${lane} PROPERTIES
                LABELS "p6;integration;qwen-experiment;model-assets" TIMEOUT 60)
            string(TOUPPER "${lane}" precision)
            set(stack "SIANT_QWEN_${precision}_DIR")
            if(SIANT_REFERENCE_PYTHON AND SIANT_QWEN_SOURCE AND ${stack} AND TARGET siant-qwen-generate)
                add_test(NAME integration.qwen_greedy_replay_${lane}
                    COMMAND "${SIANT_REFERENCE_PYTHON}" -IBO "${suite}/replay_qwen_greedy_512.py"
                        --source "${SIANT_QWEN_SOURCE}" --stack "${${stack}}" --precision "${lane}"
                        --generator "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/siant-qwen-generate"
                        --archive "${qwen_archive}" --sha256 "${reference_pin}")
                set_tests_properties(integration.qwen_greedy_replay_${lane} PROPERTIES
                    LABELS "p6;integration;reference;qwen-experiment;model-assets"
                    ENVIRONMENT "${qwen_env}" TIMEOUT 4800 RUN_SERIAL TRUE)
            endif()
        endforeach()
    endif()

    add_test(NAME integration.qwen_delivery_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_qwen_delivery.py")
    set_tests_properties(integration.qwen_delivery_guards PROPERTIES LABELS "p6;integration;offline" TIMEOUT 30)
    add_test(NAME integration.raw_input_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_raw_inputs.py")
    set_tests_properties(integration.raw_input_guards PROPERTIES LABELS "integration;offline" TIMEOUT 30)

    add_test(NAME integration.delivery_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_lab_review.py")
    set_tests_properties(integration.delivery_guards PROPERTIES LABELS "integration;offline" TIMEOUT 30)
    add_test(NAME integration.rebuild_cleanup
        COMMAND "${Python3_EXECUTABLE}" -IB "${PROJECT_SOURCE_DIR}/tests/webui/rebuild-cleanup.py")
    set_tests_properties(integration.rebuild_cleanup PROPERTIES LABELS "integration;offline;ui-jobs" TIMEOUT 60)
    if(SIANT_NATIVE_ORACLE_PYTHON)
        set(layer24_env "OMP_NUM_THREADS=1;MKL_NUM_THREADS=1;OPENBLAS_NUM_THREADS=1;TOKENIZERS_PARALLELISM=false;HF_HUB_OFFLINE=1;TRANSFORMERS_OFFLINE=1")
        add_test(NAME integration.layer24_guards
            COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${suite}/test_layer24_intervention.py")
        set_tests_properties(integration.layer24_guards PROPERTIES LABELS "p5;integration;reference"
            ENVIRONMENT "${layer24_env}" TIMEOUT 120)
        if(SIANT_NATIVE_MODEL_SOURCE AND SIANT_FEEDBACK_RUNS AND SIANT_MODEL_DIR)
            add_test(NAME integration.layer24_replay
                COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${suite}/layer24_intervention.py"
                    --images "${SIANT_MODEL_DIR}" --source "${SIANT_NATIVE_MODEL_SOURCE}" --runs "${SIANT_FEEDBACK_RUNS}")
            set_tests_properties(integration.layer24_replay PROPERTIES LABELS "p5;integration;reference;model-assets"
                ENVIRONMENT "${layer24_env}" TIMEOUT 600)
        endif()
    endif()
    add_test(NAME integration.generation_replay_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_replay_smollm2_generation.py")
    add_test(NAME integration.native_phase_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_native_phases.py")
    set_tests_properties(integration.generation_replay_guards integration.native_phase_guards
        PROPERTIES LABELS "p5;integration;offline" TIMEOUT 60)
    if(SIANT_FEEDBACK_RUNS AND SIANT_ORDERED_DIR AND SIANT_DOUBLE_REPORT AND SIANT_SEQUENTIAL_REPORT)
        add_test(NAME integration.native_phase_inputs
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_native_phases.py" --runs "${SIANT_FEEDBACK_RUNS}")
        add_test(NAME integration.native_phases
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_native_phases.py" --runs "${SIANT_FEEDBACK_RUNS}")
        set_tests_properties(integration.native_phase_inputs integration.native_phases
            PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 90)
    endif()
    # The original generation manifest fixes the build type and toolchain.
    if(SIANT_REFERENCE_PYTHON AND SIANT_FEEDBACK_RUNS AND SIANT_MODEL_DIR AND CMAKE_BUILD_TYPE STREQUAL "Release")
        add_test(NAME integration.generation_replay
            COMMAND "${SIANT_REFERENCE_PYTHON}" -IB "${suite}/replay_smollm2_generation.py"
                --runs "${SIANT_FEEDBACK_RUNS}" --images "${SIANT_MODEL_DIR}" --simulator "${simulator}")
        set_tests_properties(integration.generation_replay PROPERTIES LABELS "p5;integration;reference;model-assets"
            ENVIRONMENT "${sampling_env}" TIMEOUT 600)
    endif()
endif()
if(SIANT_NATIVE_ORACLE_PYTHON AND SIANT_NATIVE_MODEL_SOURCE AND SIANT_FEEDBACK_RUNS AND SIANT_CONTEXT_GREEDY_DIR)
    # Passing these checks reproduces the historical deviations. It does
    # not make the native Transformers tolerance check pass.
    set(d5_digest "3ea52ccb0fc43b5c40b4d56837d64df7e9cede892c8136ed5e14da63debdcf85")
    set(d5_report "${SIANT_FEEDBACK_RUNS}/d5-native-512/comparison.json")
    add_test(NAME integration.native_report
        COMMAND "${Python3_EXECUTABLE}" -IBS "${PROJECT_SOURCE_DIR}/tests/simulator/native_long.py"
            --report "${d5_report}" --sha256 "${d5_digest}" --negative)
    set_tests_properties(integration.native_report PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 90)
    add_test(NAME integration.native_witness
        COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${PROJECT_SOURCE_DIR}/tests/simulator/native_long_numbers.py"
            --source "${SIANT_NATIVE_MODEL_SOURCE}" --runs "${SIANT_FEEDBACK_RUNS}")
    add_test(NAME integration.native_capture
        COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${suite}/test_native_capture.py"
            --source "${SIANT_NATIVE_MODEL_SOURCE}" --runs "${SIANT_FEEDBACK_RUNS}"
            --greedy "${SIANT_CONTEXT_GREEDY_DIR}" --sha256 "${d5_digest}")
    if(SIANT_ORDERED_DIR)
        if(NOT ORDERED_HOST_CC)
            message(FATAL_ERROR "The ordered arithmetic study requires native Linux and cc")
        endif()
        set(order_args --archive "${SIANT_ORDERED_DIR}"
            --uncached-sha256 640c4fc7dea2ac61b9c2c95082cc393c2422c21eb54d4b9b6d60b83ef50c8722
            --cached-sha256 055f0ecaaabf6e442d70b8eba4787d9f27ffd57e7519c6a8c55feda81898febd)
        add_test(NAME integration.ordered_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_ordered_capture.py" ${order_args}
                --original "${d5_report}" --negative)
        set_tests_properties(integration.ordered_archive PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 90)
        add_test(NAME integration.ordered_hooks
            COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${suite}/test_ordered_capture.py")
        add_test(NAME integration.ordered_replay
            COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${suite}/replay_ordered_capture.py" ${order_args}
                --source "${SIANT_NATIVE_MODEL_SOURCE}" --runs "${SIANT_FEEDBACK_RUNS}"
                --greedy "${SIANT_CONTEXT_GREEDY_DIR}")
        set_tests_properties(integration.ordered_hooks integration.ordered_replay PROPERTIES
            LABELS "p5;integration;model-assets;reference" RUN_SERIAL TRUE
            ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1;MKL_NUM_THREADS=1;HF_HUB_OFFLINE=1;TRANSFORMERS_OFFLINE=1")
        set_tests_properties(integration.ordered_hooks PROPERTIES TIMEOUT 120)
        set_tests_properties(integration.ordered_replay PROPERTIES TIMEOUT 3600)
    endif()
    if(SIANT_MODEL_DIR AND SIANT_DOUBLE_REPORT)
        set(double_sha "95d8d02c0994d8a6a0d2bceac1c853415a787a17ea44643a07e53783a8649447")
        add_test(NAME integration.double_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_native_double.py"
                --check "${SIANT_DOUBLE_REPORT}" --sha256 "${double_sha}" --native "${d5_report}")
        set_tests_properties(integration.double_archive PROPERTIES LABELS "p5;integration;model-assets" TIMEOUT 90)
        add_test(NAME integration.double_replay
            COMMAND "${SIANT_NATIVE_ORACLE_PYTHON}" -IB "${suite}/test_native_double.py"
                --source "${SIANT_NATIVE_MODEL_SOURCE}" --runs "${SIANT_FEEDBACK_RUNS}"
                --greedy "${SIANT_CONTEXT_GREEDY_DIR}" --manifest "${SIANT_MODEL_DIR}/f32/manifest.json"
                --expected "${SIANT_DOUBLE_REPORT}" --sha256 "${double_sha}")
        set_tests_properties(integration.double_replay PROPERTIES
            LABELS "p5;integration;model-assets;reference" RUN_SERIAL TRUE TIMEOUT 900
            ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1;MKL_NUM_THREADS=1;HF_HUB_OFFLINE=1;TRANSFORMERS_OFFLINE=1")
    endif()
    set_tests_properties(integration.native_capture integration.native_witness PROPERTIES
        LABELS "p5;integration;model-assets;reference" RUN_SERIAL TRUE TIMEOUT 900
        ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1;HF_HUB_OFFLINE=1;TRANSFORMERS_OFFLINE=1")
endif()
if(SIANT_FEEDBACK_RUNS)
    if(NOT SIANT_H723_SUITE)
        message(FATAL_ERROR "Archived feedback checks require the matching SIANT_H723_SUITE")
    endif()
    set(hal_archive "${SIANT_FEEDBACK_RUNS}/ca7983f/hal-feedback")
    add_test(NAME integration.feedback_routes_archive
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/feedback_routes.py"
            --native "${SIANT_FEEDBACK_RUNS}/b5ea543/feedback" --hal "${hal_archive}"
            --suite "${SIANT_H723_SUITE}" --expect "${hal_archive}/routes.json" --negative-checks)
    set_tests_properties(integration.feedback_routes_archive PROPERTIES
        LABELS "p7;integration;fw-replay;model-assets" TIMEOUT 120)
endif()
set(SIANT_IRQ19_DIR "" CACHE PATH "Optional H723 offline IRQ evidence bundle")
if(SIANT_IRQ19_DIR)
    if(NOT SIANT_TEST_FIRMWARE OR NOT SIANT_FW_BUILD_TESTS OR NOT SIANT_H723_SUITE
       OR NOT SIANT_FW_ST_ROOT OR NOT SIANT_FW_UNICORN_WHEEL OR NOT SIANT_FW_QEMU_ROOT)
        message(FATAL_ERROR "IRQ replay needs the full offline H723, QEMU and Unicorn lab")
    endif()
    add_test(NAME integration.irq19
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/replay_irq19.py"
            --bundle "${SIANT_IRQ19_DIR}" --sha256 "e0285d1adb351ca08e53981386872dc039c8a16ddac6cb01c5c2e0aafb31086c"
            --st-root "${SIANT_FW_ST_ROOT}" --suite "${SIANT_H723_SUITE}"
            --wheel "${SIANT_FW_UNICORN_WHEEL}" --qemu-root "${SIANT_FW_QEMU_ROOT}")
    set_tests_properties(integration.irq19 PROPERTIES
        LABELS "p7;fw-boot;integration;fw-replay" TIMEOUT 720 RUN_SERIAL TRUE)
endif()
if(SIANT_TEST_FIRMWARE AND SIANT_FW_BUILD_TESTS AND SIANT_H723_SUITE)
    if(NOT SIANT_FW_ST_ROOT OR NOT SIANT_FW_UNICORN_WHEEL)
        message(FATAL_ERROR "SIANT_H723_SUITE requires SIANT_FW_ST_ROOT and SIANT_FW_UNICORN_WHEEL")
    endif()
    if(TARGET siant-fw-replay AND TARGET siant-feedback-engine)
        foreach(rx IN ITEMS 0 2)
            add_test(NAME integration.feedback_hal_rx${rx} COMMAND "${Python3_EXECUTABLE}" -B
                "${suite}/check_hal_feedback.py" --engine "$<TARGET_FILE:siant-feedback-engine>"
                --driver "$<TARGET_FILE:siant-fw-replay>" --exporter "${CMAKE_BINARY_DIR}/bin/siant-export-replay"
                --model tiny-dense --precision w4a8 --schedule paired --negative-checks --rx "${rx}"
                --st-root "${SIANT_FW_ST_ROOT}" --wheel "${SIANT_FW_UNICORN_WHEEL}" --suite "${SIANT_H723_SUITE}")
            set_tests_properties(integration.feedback_hal_rx${rx} PROPERTIES
                LABELS "p6;p7;fw-replay;fw-boot;fw-ospi;integration" TIMEOUT 720 RUN_SERIAL TRUE)
        endforeach()
    endif()
    add_test(NAME integration.pin_review_suite
        COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/boards/pin_review.py"
                --suite "${SIANT_H723_SUITE}")
    set_tests_properties(integration.pin_review_suite PROPERTIES LABELS "fw-config;integration" TIMEOUT 30)
    add_test(NAME integration.board_suite
        COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/boards/board_suite.py" verify
                --st-root "${SIANT_FW_ST_ROOT}" --wheel "${SIANT_FW_UNICORN_WHEEL}" --suite "${SIANT_H723_SUITE}")
    set_tests_properties(integration.board_suite PROPERTIES LABELS "fw-config;fw-build;fw-boot;integration"
        TIMEOUT 600 RUN_SERIAL TRUE)
endif()

set(SIANT_OSPI_BOARDS_DIR "" CACHE PATH "Optional directory with two verified ospi-rx{0,2} CubeMX runs")
if(SIANT_TEST_FIRMWARE AND SIANT_FW_BUILD_TESTS AND SIANT_OSPI_BOARDS_DIR)
    if(NOT SIANT_FW_ST_ROOT)
        message(FATAL_ERROR "SIANT_OSPI_BOARDS_DIR needs SIANT_FW_ST_ROOT")
    endif()
    set(ospi_script "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/boards/cubemx_ospi.py")
    set(ospi_args --projects "${SIANT_OSPI_BOARDS_DIR}" --st-root "${SIANT_FW_ST_ROOT}")
    add_test(NAME integration.cubemx_ospi COMMAND ${ospi_script} inspect ${ospi_args})
    set_tests_properties(integration.cubemx_ospi PROPERTIES LABELS "fw-config;integration" TIMEOUT 90)
    if(SIANT_FW_UNICORN_WHEEL)
        add_test(NAME integration.cubemx_bind COMMAND ${ospi_script} probe ${ospi_args}
                 --wheel "${SIANT_FW_UNICORN_WHEEL}")
        set_tests_properties(integration.cubemx_bind PROPERTIES
            LABELS "fw-build;fw-boot;integration" TIMEOUT 240)
    endif()
endif()

add_test(NAME integration.isa
    COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_endpoints.py" ${endpoint_drivers})
set_tests_properties(integration.isa PROPERTIES LABELS "p1;integration" TIMEOUT 90)

if(SIANT_TEST_WEBUI)
    find_program(SIANT_NODE NAMES node REQUIRED)
    find_program(SIANT_NPM NAMES npm REQUIRED)
    add_test(NAME integration.report
        COMMAND "${SIANT_NODE}" "${suite}/check_report.mjs" ${endpoint_drivers})
    set_tests_properties(integration.report PROPERTIES LABELS "ui-state;integration" TIMEOUT 45)
    add_test(NAME integration.simulation_view
        COMMAND "${SIANT_NODE}" "${suite}/check_simulation.mjs" "${simulator}")
    set_tests_properties(integration.simulation_view PROPERTIES
        LABELS "integration;ui-simulation" TIMEOUT 150)
    if(SIANT_TEST_FIRMWARE)
        add_test(NAME integration.flash_range
            COMMAND "${Python3_EXECUTABLE}" -I -B -S "${suite}/check_flash_range.py" "${SIANT_NODE}")
        set_tests_properties(integration.flash_range PROPERTIES
            LABELS "integration;ui-jobs;fw-mock" TIMEOUT 30)
        add_test(NAME integration.recovery
            COMMAND "${SIANT_NODE}" "${suite}/check_recovery.mjs")
        set_tests_properties(integration.recovery PROPERTIES
            LABELS "integration;ui-jobs;fw-mock" TIMEOUT 60)
        if(SIANT_FW_BUILD_TESTS)
            add_test(NAME integration.panel
                COMMAND "${Python3_EXECUTABLE}" -B "${suite}/check_panel.py" "${SIANT_NODE}" "${simulator}")
            set_tests_properties(integration.panel PROPERTIES
                LABELS "integration;ui-config;fw-build;p1" TIMEOUT 120)
        endif()
    endif()
    if(SIANT_MODEL_DIR)
        add_test(NAME integration.startup_ui
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/startup_ui.py"
                --node "${SIANT_NODE}" --simulator "${simulator}" --images "${SIANT_MODEL_DIR}")
        set_tests_properties(integration.startup_ui PROPERTIES
            LABELS "integration;ui-simulation;model-assets" TIMEOUT 180)
    endif()
    add_test(NAME webui.offline
        COMMAND "${SIANT_NPM}" test --prefix "${PROJECT_SOURCE_DIR}/apps/manager")
    if(SIANT_QWEN_GREEDY_DIR)
        set_property(TEST webui.offline APPEND PROPERTY ENVIRONMENT
            "SIANT_WEBUI_QWEN_GREEDY=${SIANT_QWEN_GREEDY_DIR}")
    endif()
    set_tests_properties(webui.offline PROPERTIES
        WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}"
        LABELS "ui-state;ui-session;ui-jobs;offline" TIMEOUT 180)
endif()

# The fixed 512-position firmware experiment is opt-in. Normal Linux tests check
# controller boundaries without an image, CubeMX, a driver, or a target device.
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    add_test(NAME integration.resume_reference
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/test_resume_reference.py")
    set_tests_properties(integration.resume_reference PROPERTIES LABELS "p7;fw-replay;integration" TIMEOUT 30)
    add_test(NAME integration.stream_comparison
        COMMAND "${Python3_EXECUTABLE}" -I -B -S "${suite}/test_stream_comparison.py")
    set_tests_properties(integration.stream_comparison PROPERTIES LABELS "p6;p7;fw-replay;integration" TIMEOUT 30)
    if(SIANT_STREAM_TIMING_DIR AND SIANT_FEEDBACK_RUNS)
        add_test(NAME integration.stream_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/review_stream_timing.py"
                --verify "${SIANT_FEEDBACK_RUNS}/f5277be" --runs "${SIANT_FEEDBACK_RUNS}"
                --timing "${SIANT_STREAM_TIMING_DIR}"
                --view-sha256 "4bb19551c3552e601a6f1d90fb9b2e3c1e4c6b79e9ed950592a55e9b1727493a")
        set_tests_properties(integration.stream_archive PROPERTIES
            LABELS "p6;p7;fw-replay;model-assets;integration" TIMEOUT 240)
    endif()
    add_test(NAME integration.packed_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_packed_host.py")
    set_tests_properties(integration.packed_guards PROPERTIES LABELS "p6;p7;fw-replay;integration" TIMEOUT 30)
    set(SIANT_PACKED_DIR "" CACHE PATH "Optional W4A8 paired packed load experiment")
    if(SIANT_PACKED_DIR)
        if(NOT SIANT_FEEDBACK_RUNS)
            message(FATAL_ERROR "The packed archive requires SIANT_FEEDBACK_RUNS for the reference clock and C runs")
        endif()
        set(pack_args --runs "${SIANT_FEEDBACK_RUNS}" --bundle "${SIANT_PACKED_DIR}"
            --sha256 "0d6397d1424b0190ee9a921fa608ec44c7addab1f8d256b4a7dedf0942e3947f")
        set(pack_image "")
        if(SIANT_MODEL_DIR)
            set(pack_image --weights "${SIANT_MODEL_DIR}/w4a8/weights.bin")
        endif()
        add_test(NAME integration.packed_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_packed_bundle.py"
                    ${pack_args} ${pack_image} --negative)
        set_tests_properties(integration.packed_archive PROPERTIES
            LABELS "p6;p7;fw-replay;model-assets;integration" TIMEOUT 240)
        if(SIANT_MODEL_DIR AND TARGET siant-packed-check AND TARGET siant-fw-replay)
            add_test(NAME integration.packed_replay
                COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/replay_packed_bundle.py" ${pack_args}
                        --build "${CMAKE_BINARY_DIR}" --manifest "${SIANT_MODEL_DIR}/w4a8/manifest.json")
            set_tests_properties(integration.packed_replay PROPERTIES
                LABELS "p6;p7;fw-replay;model-assets;integration" TIMEOUT 900 RUN_SERIAL TRUE)
        endif()
    endif()
    add_test(NAME integration.norm_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_norm_host.py" -v)
    set_tests_properties(integration.norm_guards PROPERTIES LABELS "p6;p7;fw-replay;integration" TIMEOUT 30)
    add_test(NAME integration.wave_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_wave_bundle.py")
    set_tests_properties(integration.wave_guards PROPERTIES LABELS "p6;p7;fw-replay;integration" TIMEOUT 30)
    set(SIANT_WAVE_DIR "" CACHE PATH "Optional dual-rate paired overlap archive")
    if(SIANT_WAVE_DIR)
        if(NOT SIANT_FEEDBACK_RUNS)
            message(FATAL_ERROR "SIANT_WAVE_DIR requires SIANT_FEEDBACK_RUNS")
        endif()
        set(wave_args --runs "${SIANT_FEEDBACK_RUNS}" --bundle "${SIANT_WAVE_DIR}"
            --sha256 "cf9e00e630e608daa90beeed181d2bd03673c4d4d640722a6f0e09f317e03e4a")
        add_test(NAME integration.wave_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_wave_bundle.py" ${wave_args} --negative)
        set_tests_properties(integration.wave_archive PROPERTIES
            LABELS "p6;p7;fw-replay;model-assets;integration" TIMEOUT 240)
        if(SIANT_MODEL_DIR AND TARGET siant-wave-check AND TARGET siant-wave-feedback
           AND TARGET siant-packed-check AND TARGET siant-norm-check AND TARGET siant-fw-replay)
            add_test(NAME integration.wave_replay
                COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_wave_bundle.py" ${wave_args}
                    --build "${CMAKE_BINARY_DIR}" --models "${SIANT_MODEL_DIR}")
            set_tests_properties(integration.wave_replay PROPERTIES
                LABELS "p6;p7;fw-replay;model-assets;integration" TIMEOUT 1800 RUN_SERIAL TRUE)
        endif()
    endif()
    set(SIANT_NORM_DIR "" CACHE PATH "Optional W8A8 residual reuse archive")
    if(SIANT_NORM_DIR)
        if(NOT SIANT_FEEDBACK_RUNS OR NOT SIANT_MODEL_DIR)
            message(FATAL_ERROR "Set SIANT_FEEDBACK_RUNS and SIANT_MODEL_DIR to check the W8A8 archive")
        endif()
        set(norm_args --runs "${SIANT_FEEDBACK_RUNS}" --bundle "${SIANT_NORM_DIR}"
            --weights "${SIANT_MODEL_DIR}/w8a8/weights.bin"
            --sha256 "9e61d357d0ff7bc4e233b09f6823f929768e356962619953c0bb311b1c8a295c")
        add_test(NAME integration.norm_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_norm_bundle.py" ${norm_args} --negative)
        set_tests_properties(integration.norm_archive PROPERTIES
            LABELS "p6;p7;fw-replay;model-assets;integration" TIMEOUT 240)
        if(TARGET siant-norm-check AND TARGET siant-fw-replay)
            add_test(NAME integration.norm_replay
                COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_norm_bundle.py" ${norm_args}
                        --build "${CMAKE_BINARY_DIR}")
            set_tests_properties(integration.norm_replay PROPERTIES
                LABELS "p6;p7;fw-replay;model-assets;integration" TIMEOUT 900 RUN_SERIAL TRUE)
        endif()
    endif()
    add_test(NAME integration.wave_gap_guards
        COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/test_wave_gap.py")
    set_tests_properties(integration.wave_gap_guards PROPERTIES LABELS "p6;integration;offline" TIMEOUT 30)
    set(SIANT_WAVE_GAP_DIR "" CACHE PATH "Optional 16- and 512-position synthetic post-ACK studies")
    if(SIANT_WAVE_GAP_DIR)
        if(NOT SIANT_FEEDBACK_RUNS OR NOT SIANT_WAVE_DIR OR NOT SIANT_NORM_DIR OR NOT TARGET siant-wave-gap)
            message(FATAL_ERROR "Post-ACK studies require the Full sources and siant-wave-gap")
        endif()
        # Only the asset-enabled test build opts into this additional timing worker.
        add_custom_target(siant-test-wave-gap ALL DEPENDS siant-wave-gap)
        set(gap_args --bundle "${SIANT_WAVE_GAP_DIR}" --wave "${SIANT_WAVE_DIR}"
            --packed "${SIANT_FEEDBACK_RUNS}/c00bb81/packed-input" --norm "${SIANT_NORM_DIR}/full")
        add_test(NAME p6.wave_gap_controls
            COMMAND "${Python3_EXECUTABLE}" -BS "${PROJECT_SOURCE_DIR}/tests/simulator/wave_gap.py"
                --engine "$<TARGET_FILE:siant-wave-gap>" --self-test)
        set_tests_properties(p6.wave_gap_controls PROPERTIES LABELS "p6;integration;offline" TIMEOUT 60)
        add_test(NAME integration.wave_gap_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_wave_gap.py" ${gap_args})
        set_tests_properties(integration.wave_gap_archive PROPERTIES LABELS "p6;integration;model-assets" TIMEOUT 120)
        add_test(NAME integration.wave_gap_replay
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_wave_gap.py" ${gap_args}
                --engine "$<TARGET_FILE:siant-wave-gap>" --replay 16)
        set_tests_properties(integration.wave_gap_replay PROPERTIES
            LABELS "p6;integration;model-assets" TIMEOUT 900 RUN_SERIAL TRUE)
    endif()
    set(SIANT_SERVICE_DIR "" CACHE PATH "Optional generated service and retained-SRAM evidence")
    if(SIANT_SERVICE_DIR)
        if(NOT SIANT_FEEDBACK_RUNS)
            message(FATAL_ERROR "Set SIANT_FEEDBACK_RUNS to cross-check service evidence")
        endif()
        set(service_image "")
        if(SIANT_MODEL_DIR)
            set(service_image --weights "${SIANT_MODEL_DIR}/w4a8/weights.bin")
        endif()
        add_test(NAME integration.service_archive
            COMMAND "${Python3_EXECUTABLE}" -IBS "${suite}/check_service_archive.py"
                    --runs "${SIANT_FEEDBACK_RUNS}" --bundle "${SIANT_SERVICE_DIR}" ${service_image}
                    --sha256 "571ac494ed8c008923d8a1e1c1a2df765464771933ad33515c4ecf66ba47462c" --negative)
        set_tests_properties(integration.service_archive PROPERTIES
            LABELS "p7;fw-replay;model-assets;integration" TIMEOUT 240)
    endif()
    add_test(NAME integration.generation_review
        COMMAND "${Python3_EXECUTABLE}" -I -B -S "${suite}/test_review_generation.py")
    set_tests_properties(integration.generation_review PROPERTIES LABELS "p7;fw-replay;integration" TIMEOUT 30)
    add_test(NAME integration.resume_accounting
        COMMAND "${Python3_EXECUTABLE}" -I -B -S "${suite}/test_check_resume.py")
    set_tests_properties(integration.resume_accounting PROPERTIES LABELS "p7;fw-replay;integration" TIMEOUT 30)
    if(SIANT_FEEDBACK_RUNS AND SIANT_CONTEXT_GREEDY_DIR AND SIANT_MODEL_DIR
       AND TARGET siant-fw-resume-plan AND TARGET siant-fw-steady-plan AND TARGET siant-fw-replay)
        add_test(NAME integration.resume_c
            COMMAND "${Python3_EXECUTABLE}" -I -B -S "${suite}/test_check_resume.py"
                --build "${CMAKE_BINARY_DIR}" --driver "$<TARGET_FILE:siant-fw-replay>"
                --manifest "${SIANT_MODEL_DIR}/w4a8/manifest.json"
                --greedy "${SIANT_CONTEXT_GREEDY_DIR}" --runs "${SIANT_FEEDBACK_RUNS}")
        set_tests_properties(integration.resume_c PROPERTIES
            LABELS "p7;fw-replay;model-assets;integration" TIMEOUT 600 RUN_SERIAL TRUE)
    endif()
    add_test(NAME integration.feedback_512_guards
        COMMAND "${Python3_EXECUTABLE}" -B "${suite}/test_firmware_512.py" --source "${PROJECT_SOURCE_DIR}")
    set_tests_properties(integration.feedback_512_guards PROPERTIES
        LABELS "p7;fw-replay;integration" TIMEOUT 30)
    if(SIANT_TEST_FIRMWARE AND TARGET siant-fw-replay AND TARGET siant-export-replay
       AND SIANT_REFERENCE_PYTHON AND SIANT_MODEL_DIR)
        add_test(NAME integration.feedback_512_prefix
            COMMAND "${SIANT_REFERENCE_PYTHON}" -B "${suite}/check_feedback_512.py"
                --build "${CMAKE_BINARY_DIR}" --manifest "${SIANT_MODEL_DIR}/w4a8/manifest.json")
        set_tests_properties(integration.feedback_512_prefix PROPERTIES
            LABELS "p7;fw-replay;model-assets;integration" TIMEOUT 900 RUN_SERIAL TRUE
            ENVIRONMENT "OPENBLAS_NUM_THREADS=1;OMP_NUM_THREADS=1")
    endif()
endif()
