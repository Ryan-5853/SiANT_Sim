.section .fixture, "a", %progbits
.global fixture, fixture_end
fixture:
.incbin "trace.bin"
fixture_end:
