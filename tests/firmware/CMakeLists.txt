cmake_minimum_required(VERSION 3.22)
project(siant_fw_offline_tests LANGUAGES NONE)

include(CTest)
find_package(Python3 3.10 REQUIRED COMPONENTS Interpreter)
add_test(NAME firmware.check COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/test_check.py" -v)
set_tests_properties(firmware.check PROPERTIES LABELS "firmware;offline" TIMEOUT 90)
