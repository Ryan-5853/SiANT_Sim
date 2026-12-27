"""Offline tests for the bounded 512-position Timing stream."""
from copy import deepcopy
from pathlib import Path
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/experiments"))
import stream_timing as timing

ENGINE, FEEDBACK = (Path(x).resolve() for x in sys.argv[1:3])
del sys.argv[1:3]
PROMPT = [2,5,7,1,9]
REPLAY = [63,2,4]


def frames(data, kind):
    """Independently check packet boundaries and CRC, without a codec import."""
    start = 0
    while start < len(data):
        magic, version, tag, endpoint, count, epoch, seq = struct.unpack_from("<2sHBBHII",data,start)
        timing.require((magic,version,tag,epoch) == (b"SA",256,kind,1), "frame header")
        timing.require((endpoint & 127) < 4 and 1 <= count <= (1 if endpoint >= 128 else 16), "route")
        end = start+20+32*count
        timing.require(struct.unpack_from("<I",data,end-4)[0] == zlib.crc32(data[start:end-4]), "CRC")
        yield endpoint,seq,end-start
        start = end
    timing.require(start == len(data), "length")


def fixture():
    choices = [(i%13)+1 for i in range(508)]
    ids = timing.PROMPT + choices[:-1]
    fake = "a"*64
    host = dict(ok=True,positions=512,precision="w4a8",schedule="paired",
                image_sha256=timing.DIGESTS["w4a8"],hardware_verified=False,input_ids=ids,
                generated_ids=choices,checkpoints_sha256=fake,layout_sha256=fake,
                steps=[dict(position=i,phase="prefill" if i < 5 else "decode",
                            input_id=token,batches=50,top1=(1 if i<4 else choices[i-4]))
                       for i,token in enumerate(ids)])
    plan = dict(image_sha256=host["image_sha256"],checkpoints_sha256=fake,steady=dict(
        past=0,count=512,input_ids_sha256=timing.digest(timing.encoded(ids)),exact_stdout_equal=True,
        layout=dict(layout_sha256=fake),pages=[dict(past=i,count=16,decode=dict(request_sha256=fake))
                                              for i in range(0,512,16)]))
    return host,plan


class StreamTiming(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="stream timing ")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_trajectory(self):
        def verify(host, plan):
            return timing.trajectory(host,"w4a8","paired",plan)
        host,plan = fixture()
        self.assertEqual(verify(host,plan)[0][-1],host["generated_ids"][-2])
        for which, index, value in (("input_ids",5,True), ("input_ids",511,1234), ("generated_ids",0,0),
                                    ("generated_ids",507,49152), ("generated_ids",507,2.0)):
            corrupt = deepcopy(host)
            corrupt[which][index] = value
            with self.assertRaises(ValueError):
                verify(corrupt,plan)
        for k,v in (("schedule","pipeline"),("precision","f32"),("positions",True),
                    ("generated_ids",host["generated_ids"][:-1]),("steps",host["steps"][:-1])):
            with self.assertRaises(ValueError):
                verify(dict(host,**{k:v}),plan)
        for location in (0,127,128,511):
            corrupt=deepcopy(host)
            corrupt["steps"][location]["input_id"] ^= 1
            with self.assertRaises(ValueError):
                verify(corrupt,plan)
        plan["steady"]["pages"][-1]["past"]=495
        with self.assertRaises(ValueError):
            verify(host,plan)

    def test_controls(self):
        cfg = dict(schema=timing.SCHEMA,planner_sha256="c"*64,hardware_sha256=timing.LAB_HASH,
                   positions=512,host_sample_ns=0,mode="timing",revision=timing.REVISION,numeric=False,
                   hardware_verified=False,norms="stream",kv_block=128,tile_rows=128,windows_per_node=2,
                   nodes=4,precisions=["w4a8"],rates=[64000000,52000000],engine_sha256="a"*64,
                   adapter_sha256="b"*64,image_sha256={"w4a8":timing.DIGESTS["w4a8"]})
        timing.match_setup(cfg,cfg["planner_sha256"])
        for k,v in (("nodes",True),("norms","resident"),("positions",511),("positions",513),
                    ("rates",[65000000]),("rates",[64000000,64000000]),("rates",[52000000.0]),
                    ("precisions",[]),("precisions",["f32","f32"]),("hardware_verified",True),
                    ("planner_sha256","bad"),("windows_per_node",1)):
            with self.assertRaises(ValueError):
                timing.match_setup(dict(cfg,**{k:v}),cfg["planner_sha256"])
        with self.assertRaises(ValueError):
            timing.read_json(b'{"rates":[],"rates":[]}')
        tool = ROOT/"tools/experiments/stream_timing.py"
        cmd = [sys.executable,"-B",tool,"--plans-sha256","a"*64]
        for tail in (["--output",self.folder],["--check",self.folder,"--rates","64000000"],
                     ["--output",self.folder,"--positions","513"]):
            r = subprocess.run(cmd+tail,capture_output=True,timeout=10)
            self.assertEqual(r.returncode,2)
        self.assertEqual(list(self.folder.iterdir()),[])

    def test_reject_wire_or_page(self):
        page=dict(past=0,count=16,request_sha256="a"*64,reply_sha256="b"*64)
        step=dict(frames=1,request_bytes=52,dma_commits=1,dma_segments=2,
                  load_bytes=8192,store_bytes=0,nodes=[dict(request_bytes=i) for i in range(4)])
        rows=[dict(step,position=i) for i in range(16)]
        expected=dict(decode=dict(frames=16,request_bytes=832,request_sha256="a"*64),
                      counters=dict(dma_commits=16,dma_segments=32,load_bytes=131072,
                                    store_bytes=0,mcu_bytes=[0,16,32,48]))
        timing.check_page(page,None,rows,expected)
        for part,k,v in (("decode","request_sha256","b"*64),("decode","frames",True),
                         ("counters","dma_segments",31),("counters","mcu_bytes",[48,32,16,0])):
            damaged=deepcopy(expected)
            damaged[part][k]=v
            with self.assertRaises(ValueError):
                timing.check_page(page,None,rows,damaged)

    def test_timing_boundary(self):
        rows=[]
        time=0
        for i in range(512):
            # Deliberately slow prefill. Its first selection must not be
            # counted among the 507 steady intervals or block zero.
            dt=10000 if i<5 else i
            row=dict.fromkeys(timing.COUNTS,0)
            row.update(position=i,start_ns=time,end_ns=time+dt,
                       nodes=[dict.fromkeys(timing.BY_NODE,0) for _ in range(4)])
            rows.append(row)
            time+=dt
        result=timing.analyze(dict(steps=rows,request_sha256="a"*64,reply_sha256="b"*64))
        self.assertEqual((result["ttft_ns"],result["replayed_selections"]),(50000,508))
        self.assertEqual(result["steady"]["positions"],507)
        self.assertEqual(result["steady"]["duration_ns"],sum(range(5,512)))
        self.assertAlmostEqual(result["tokens_per_second"],507e9/sum(range(5,512)))
        self.assertEqual(result["token_interval_median_ns"],258)
        self.assertEqual(result["token_interval_p95_ns"],486)
        self.assertEqual([g["positions"] for g in result["steady_by_128"]],[123,128,128,128])
        self.assertEqual([v["duration_ns"] for v in result["selected_positions"]],
                         [10000,10000,5,127,128,255,256,383,384,510,511])

    def test_reject_engine(self):
        raw=b"2\n5\n7\n1\n9\n63\n"
        cmd=[ENGINE,"tiny-dense","f32","paired","64000000","-","1"]
        for args,stdin in [(cmd,v) for v in (raw[:-1],raw+b"1\n",raw.replace(b"63",b"00"),
                                            raw.replace(b"63",b"64"),raw.replace(b"63",b"0"),
                                            raw.replace(b"2",b"-1"),raw.replace(b"2",b"2\x00"))]+[
                    (cmd[:-1]+["13"],raw),(cmd[:4]+["65000000"]+cmd[5:],raw),
                    (cmd[:3]+["serial"]+cmd[4:],raw),(cmd[:5]+["not-a-model","1"],raw)]:
            r=subprocess.run(args,cwd=self.folder,input=stdin,capture_output=True,timeout=10)
            self.assertEqual((r.returncode,r.stdout),(2,b""))
        self.assertEqual(list(self.folder.iterdir()),[])
        (self.folder/"old").write_bytes(b"protected")
        r=subprocess.run(cmd,cwd=self.folder,input=raw,capture_output=True,timeout=10)
        self.assertEqual((r.returncode,r.stdout),(2,b""))
        self.assertEqual((self.folder/"old").read_bytes(),b"protected")

    def compare(self,precision,schedule):
        work = self.folder/(precision+schedule)
        work.mkdir()
        numeric=work/"actual"
        numeric.mkdir()
        # Supply a deliberately non-greedy history, including the highest valid
        # Tiny ID. The last selected ID must never enter planning or KV.
        inputs=PROMPT+REPLAY[:-1]
        commands="".join(("prefill " if i<5 else "decode ")+str(t)+"\n"
                         for i,t in enumerate(inputs))+"stop\n"
        proc=subprocess.run([FEEDBACK,"tiny-dense",precision,schedule,"stream","-"],cwd=numeric,
                            input=commands.encode(),capture_output=True,check=True,timeout=15)
        raw=[[bytearray(),bytearray()] for _ in inputs]
        for line in proc.stdout.splitlines():
            item=json.loads(line)
            if "label" not in item or " batch=" not in item["label"]:
                continue
            p=int(item["label"].split()[0][2:])
            raw[p][0].extend(bytes.fromhex(item["command"]))
            raw[p][1].extend(bytes.fromhex(item["expected"]))
        durations=[]
        for rate in timing.RATES:
            path=work/str(rate)
            path.mkdir()
            rows=[]
            def compare_packet(i,row,req,reply):
                self.assertEqual([req,reply],raw[i])
                self.assertEqual(row["input_id"],inputs[i])
                self.assertEqual(row["start_ns"],rows[-1]["end_ns"] if rows else 0)
                packets=list(frames(req,1))
                responses=list(frames(reply,129))
                self.assertEqual([p[:2] for p in packets],[p[:2] for p in responses])
                self.assertEqual(len(packets),row["frames"])
                for node,stats in enumerate(row["nodes"]):
                    sizes=[n for ep,_,n in packets+responses if ep==node]
                    self.assertEqual(stats["uart_busy_ns"],sum((n*10000+2)//3 for n in sizes))
                    self.assertEqual(stats["request_bytes"]+stats["reply_bytes"],sum(sizes))
                rows.append(row)
            _,end=timing.execute(ENGINE,"tiny-dense",precision,schedule,rate,"-",PROMPT,REPLAY,path,compare_packet)
            self.assertEqual((path/"layout.json").read_bytes(),(numeric/"layout.json").read_bytes())
            durations.append(end["sim_time_ns"])
            self.assertEqual(end["positions"],len(inputs))
            self.assertEqual(end["ttft_ns"],rows[4]["end_ns"])
            result=timing.summarize(rows[5:])
            self.assertEqual(result["duration_ns"],durations[-1]-end["ttft_ns"])
            self.assertEqual(result["positions"],2)
            for lane in ("cpu","uart","dma"):
                for node in result["nodes"]:
                    self.assertEqual(node[lane+"_idle_ns"]+node[lane+"_busy_ns"],result["duration_ns"])
        self.assertGreater(durations[1],durations[0])

    def test_tiny_traffic(self):
        for precision in timing.PRECISIONS:
            for schedule in timing.SCHEDULES:
                with self.subTest(precision=precision,schedule=schedule):
                    self.compare(precision,schedule)


if __name__=="__main__":
    unittest.main()
