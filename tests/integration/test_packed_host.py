"""Small synthetic controls for the packed-frame recorder and final KV sweep."""
import hashlib
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from packed_host import Traffic, Recorder, reread, run
from check_packed_host import check_row

K = 1 << 22
V = 1 << 25
OFFSETS = {"Kcache": K, "Vcache": V}


class Memory:
    def __init__(self, dirty=False, truncate=False):
        self.reads = []
        self.dirty = dirty
        self.truncate = truncate

    def observe(self, address, size):
        self.reads.append((address,size))
        result = struct.pack("<I",address)*(size//4)
        if self.dirty and address == K and self.reads.count((K,256)) > 1:
            return result[:-1]+b"\x01"
        return result[1:] if self.truncate else result

    def frame(self, data):
        return reply(data[5])

    def idle(self):
        return True


def request(node, count=1):
    return b"SA\0\1\1"+struct.pack("<BH",node,count)+bytes(12+32*count)


def reply(node):
    return b"SA\0\1\x81"+bytes([node])+bytes(46)


class Observer(unittest.TestCase):
    def test_endpoint_and_accounting(self):
        monitor = Traffic()
        with self.assertRaises(ValueError):
            monitor.digest()
        for e in (2,130):
            monitor.add(request(e,16 if e == 2 else 1),reply(e))
        row = monitor.digest()
        self.assertEqual((row["frames"],row["mcu_frames"],row["peak"],row["records"]),(2,1,16,17))
        self.assertEqual((row["request_bytes"],row["reply_bytes"],row["mcu_request_bytes"]),(584,104,532))
        for a,b in ((request(2),reply(3)),(request(4),reply(4)),(request(1,0),reply(1)),
                    (request(0,17),reply(0)),(request(3)[:-1],reply(3)),(request(1),reply(1)[1:])):
            with self.assertRaises(ValueError):
                monitor.add(a,b)
        self.assertEqual(row,monitor.digest())

    def test_kv_edges(self):
        mem = Memory()
        reread(mem, OFFSETS, 512)
        self.assertEqual(len(mem.reads),512*180)
        self.assertEqual(len(set(mem.reads)),512*180)
        self.assertEqual(mem.reads[0],(K,256))
        self.assertEqual(mem.reads[1],(V,256))
        self.assertEqual(mem.reads[2],(K+131072,256))
        self.assertEqual(mem.reads[180],(K+256,256))
        self.assertEqual(mem.reads[-1],(V+90*131072-256,256))
        for bad in (0,513):
            with self.assertRaises(ValueError):
                reread(mem,OFFSETS,bad)
        with self.assertRaises(ValueError):
            reread(Memory(truncate=True),OFFSETS,1)

    def test_live_sweep(self):
        def drive(corrupt):
            result = {}
            rec = Recorder(Memory(dirty=corrupt), OFFSETS, 2, result)
            for i in range(16):
                rec.frame(request(i%4))
            for p in range(2):
                rec.frame(request(129))
                rec.frame(request(1,3))
                for j in range(90):
                    for at in (K,V):
                        rec.observe(at+131072*j+256*p,256)
                for _ in range(run.READS-180):
                    rec.observe(32,4)
            return result,rec
        result,rec = drive(False)
        self.assertEqual(result["work"]["frames"],4)
        h = hashlib.sha256(2*(request(129)+request(1,3))).hexdigest()
        self.assertEqual(result["work"]["requests_sha256"],h)
        self.assertEqual(result["kv_bytes"],92160)
        with self.assertRaises(ValueError):
            rec.frame(request(1))
        with self.assertRaisesRegex(ValueError,"old KV row changed"):
            drive(True)

    def test_independent_join(self):
        tx = dict(position=0, frames=8386, mcu_frames=2577, records=19532, peak=16,
                  by_endpoint={"0":910, "1":606, "2":606, "3":455, "128":2006, "129":1398,
                               "130":1398, "131":1007},
                  reply_bytes=436072, request_bytes=792744, mcu_request_bytes=490676,
                  kv_sha256="kv", requests_sha256="req", replies_sha256="rsp")
        old = dict(position=0, input_id=504, sha256="x", logits_sha256="y", top1=3427, batches=9586)
        current = dict(old, batches=8386)
        sim = dict(current, request_sha256="req", reply_sha256="rsp", record_peak=16,
                   request_bytes=792744, reply_bytes=436072, kv_sha256="kv", frames=8386,
                   mcu_frames=2577, uart_bytes=624680, mcu_records=13723)
        check_row(current,tx,old,sim,0)
        for change in (dict(reply_sha256="other"),dict(uart_bytes=624681),dict(mcu_records=13722),
                       dict(mcu_frames=2576),dict(logits_sha256="other"),dict(top1=993)):
            with self.assertRaises(ValueError):
                check_row(current,tx,old,dict(sim,**change),0)


if __name__ == "__main__":
    unittest.main()
