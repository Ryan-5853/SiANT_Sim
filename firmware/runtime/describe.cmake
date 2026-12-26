# Describe the current archive. The consuming project owns all hardware choices.
file(SHA256 "${archive}" digest)
set(manifest [[{
  "schema_version": 1,
  "isa": "0.1",
  "kind": "compute_static_library",
  "arch": "cortex-m7",
  "hardware_verified": false,
  "deployable": false,
  "startup": false,
  "physical_transport": null,
  "platform_required": [
    "memory_map", "command_transport", "timebase", "cache_and_barriers",
    "window_authority", "exchange_protocol", "dma_and_peripheral_completion"
  ],
  "max_batch": 16,
  "event_slots": 8,
  "query_slots": 16,
  "dma_channels": 1,
  "line_bytes": 32,
  "ops": [
    "NOP", "HALT", "RESET", "REPORT", "WAIT", "SIGNAL",
    "LOAD", "STORE", "COPY", "FILL", "LOAD_ASYNC", "STORE_ASYNC",
    "DOT", "GEMV", "GEMM", "ADD", "MUL", "SCALE", "RMSNORM", "SOFTMAX",
    "SILU", "ROPE", "QUANTIZE", "DEQUANTIZE", "ATT_STEP", "ATT_END", "UNPACK4"
  ],
  "source_sha256": {}
}]])
string(JSON manifest SET "${manifest}" archive_sha256 "\"${digest}\"")
string(JSON manifest SET "${manifest}" compiler "\"${compiler}\"")
list(JOIN flags " " options)
string(JSON manifest SET "${manifest}" target_options "\"${options}\"")
foreach(name IN LISTS inputs)
  file(SHA256 "${CMAKE_CURRENT_LIST_DIR}/${name}" digest)
  string(JSON manifest SET "${manifest}" source_sha256 "${name}" "\"${digest}\"")
endforeach()
file(WRITE "compute.json" "${manifest}\n")
