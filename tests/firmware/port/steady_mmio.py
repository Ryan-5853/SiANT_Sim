"""Optional narrow MMIO backend for the HAL19 CPU test. No ARM code substitution."""
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import struct

from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MEM_WRITE
from resume_wire import require


# The exact set mapped by Board, Cube and Generated. RAM and code stay in
# the original Unicorn address spaces under the original access permissions.
PAGES = frozenset((0x40004000, 0x40020000, 0x52000000, 0x52002000, 0x52004000,
                   0x52005000, 0x5200a000, 0x5200b000, 0x58000000, 0x58020000,
                   0x58021000, 0x58024000, 0x5c001000, 0xe000e000))
BLOCK = 4096
MEM = UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE
WORD = struct.Struct("<I")
TRACE = struct.Struct("<IBBI")


class PeripheralBus:
    """Delegate all CPU work to the same M7. Dispatch peripheral callbacks in registration order."""
    def __init__(self, cpu, use_pages):
        self.cpu = cpu
        self.use_pages = use_pages
        self.pages = {}
        self.callbacks = {}
        self.readers = {}
        self.writers = {}
        self.guest, self.counts = sha256(), Counter()
        self.started = False
        self.failure = None

    def __getattr__(self, name):
        return getattr(self.cpu, name)

    def mem_map(self, address, size, *protection):
        if address < 0x40000000:
            return self.cpu.mem_map(address, size, *protection)
        require(address in PAGES and address not in self.pages and size == BLOCK and not protection,
                f"unexpected peripheral page {address:#x} size {size}")
        if not self.use_pages:
            self.pages[address] = None
            return self.cpu.mem_map(address, size)
        self.pages[address] = bytearray(BLOCK)
        self.cpu.mmio_map(address, size, self.read, address, self.write, address)

    def hook_add(self, kind, callback, user_data=None, begin=1, end=0):
        if not kind & MEM or not self.use_pages:
            return self.cpu.hook_add(kind, callback, user_data, begin, end)
        require(kind & ~MEM == 0 and begin <= end and (begin & -BLOCK) in self.pages
                and begin & -BLOCK == end & -BLOCK, "unsupported peripheral hook")
        handle = object()
        # Only the addressed registers should pay for callback dispatch.
        # Keep overlapping registrations in order and honor removal.
        registrations = self.callbacks[handle] = []
        for bit, table in ((UC_HOOK_MEM_READ, self.readers), (UC_HOOK_MEM_WRITE, self.writers)):
            if kind & bit:
                for address in range(begin, end+1):
                    table.setdefault(address, {})[handle] = callback, user_data
                    registrations.append((table, address))
        return handle

    def hook_del(self, handle):
        if handle in self.callbacks:
            for table, address in self.callbacks.pop(handle):
                del table[address][handle]
                if not table[address]:
                    del table[address]
        else:
            self.cpu.hook_del(handle)

    def locate(self, address, size):
        page = self.pages[address & -BLOCK]
        index = address & (BLOCK-1)
        require(0 < size <= BLOCK-index, "peripheral access crosses a page")
        return page, index

    # Host reads and writes of the model's readiness flags, IRQ state and
    # DMA status bypass guest hooks, just like uc_mem_read and uc_mem_write.
    def mem_read(self, address, size):
        if self.use_pages and address & -BLOCK in self.pages:
            page, index = self.locate(address, size)
            return page[index:index+size]
        return self.cpu.mem_read(address, size)

    def mem_write(self, address, data):
        if self.use_pages and address & -BLOCK in self.pages:
            page, index = self.locate(address, len(data))
            page[index:index+len(data)] = data
            return
        self.cpu.mem_write(address, data)

    def trace(self, access, address, size, value):
        require(size in (1, 2, 4) and address % size == 0 and address & -BLOCK in self.pages,
                f"invalid MMIO {address:#x} size {size}")
        self.counts[(access, size)] += 1
        self.guest.update(TRACE.pack(address, access, size, value & ((1 << (size*8))-1)))

    def reference(self, cpu, access, address, size, value, _):
        if access == UC_MEM_READ:
            value = int.from_bytes(cpu.mem_read(address, size), "little")
        self.trace(access, address, size, value)

    def dispatch(self, access, address, size, value):
        callbacks = (self.readers if access == UC_MEM_READ else self.writers).get(address)
        if callbacks:
            for callback, user in callbacks.values():
                callback(self, access, address, size, value, user)
        if access == UC_MEM_READ:
            value = int.from_bytes(self.mem_read(address, size), "little")
        else:
            self.mem_write(address, value.to_bytes(size, "little"))
        self.trace(access, address, size, value)
        return value

    def read(self, cpu, offset, size, base):
        try:
            address = base+offset
            if size == 4 and not offset & 3 and address not in self.readers:
                value, = WORD.unpack_from(self.pages[base], offset)
                self.counts[(UC_MEM_READ, 4)] += 1
                self.guest.update(TRACE.pack(address, UC_MEM_READ, 4, value))
                return value
            return self.dispatch(UC_MEM_READ, address, size, 0)
        except BaseException as exc:
            self.failure = exc
            cpu.emu_stop()
            return 0

    def write(self, cpu, offset, size, value, base):
        try:
            address = base+offset
            if size == 4 and not offset & 3 and address not in self.writers:
                WORD.pack_into(self.pages[base], offset, value)
                self.counts[(UC_MEM_WRITE, 4)] += 1
                self.guest.update(TRACE.pack(address, UC_MEM_WRITE, 4, value))
                return
            self.dispatch(UC_MEM_WRITE, address, size, value)
        except BaseException as exc:
            self.failure = exc
            cpu.emu_stop()

    def emu_start(self, *args, **kwargs):
        if not self.started:
            if not self.use_pages:
                # Register after the original read hooks, so the recorded value
                # includes the existing ready-bit callback's changes.
                self.cpu.hook_add(MEM, self.reference, begin=0x40000000, end=0xe000ffff)
            self.started = True
        self.cpu.emu_start(*args, **kwargs)
        if self.failure is not None:
            raise self.failure

    def evidence(self):
        require(self.started and self.pages.keys() == PAGES and self.failure is None, "partial MMIO observation")
        state = sha256()
        for base in sorted(PAGES):
            state.update(self.mem_read(base, BLOCK))
        widths = {("r" if access == UC_MEM_READ else "w")+str(size): n
                  for (access, size), n in self.counts.items()}
        return dict(counts=widths, page_state_sha256=state.hexdigest(),
                    accesses=sum(self.counts.values()), guest_trace_sha256=self.guest.hexdigest())


@contextmanager
def observed(mode):
    # The original Generated class obtains its M7 from this module-level
    # factory. Scope the adapter strictly to construction in this single
    # isolated process. CPU setup and all callbacks remain vendor-test paths.
    import hal19_model
    original = hal19_model.make_m7
    require(mode in ("audit", "pages"), "unknown MMIO mode")
    hal19_model.make_m7 = lambda: PeripheralBus(original(), mode == "pages")
    try:
        yield
    finally:
        hal19_model.make_m7 = original
