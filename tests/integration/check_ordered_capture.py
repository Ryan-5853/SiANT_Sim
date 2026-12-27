#!/usr/bin/env python3
"""Verify pinned diagnostic files, including the two unmodified native passes."""
from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import struct

HERE = Path(__file__).resolve().parent
LABELS = ("uncached","cached")
OPS = ("linear","rms","silu","table","attention")
FIELDS = dict(q=576,q_rope=576,k=192,v=192,heads=576,h=576,x=576)
SOURCE = "3ea52ccb0fc43b5c40b4d56837d64df7e9cede892c8136ed5e14da63debdcf85"
RAW = "8a83ae1a75569148a1673a5834dfe99f9e79f868eecd881ef452026391de68a8"
CONFIG = "1d556eab73b69c7f11f64c557a2f9c6f440bd4c6b89bb2584a6b498c92603843"


def need(ok, why):
    if not ok:
        raise ValueError(why)


def is_sha(value):
    return isinstance(value,str) and bool(re.fullmatch("[0-9a-f]{64}",value))


def load(path, digest):
    need(path.is_file() and not path.is_symlink() and 0<path.stat().st_size<2097152, "report type")
    data = path.read_bytes()
    need(is_sha(digest) and sha256(data).hexdigest()==digest, "report digest")
    return json.loads(data)


def exact(a,b):
    return json.dumps(a,sort_keys=True,allow_nan=False)==json.dumps(b,sort_keys=True,allow_nan=False)


def cutoff(value, ceiling):
    return type(value) is int and 0<=value<=ceiling


def f32(value):
    return type(value) is float and math.isfinite(value) and abs(value)<=3.4028234663852886e38 and \
        struct.unpack("f",struct.pack("f",value))[0]==value


def check_coord(row, widths):
    p,j = row["position"],row["index"]
    need(cutoff(p,511) and cutoff(j,widths[p]-1) and f32(row["observed"]) and f32(row["reference"]),
         "invalid binary32 coordinate")
    return abs(row["observed"]-row["reference"])


def partition(run, key, aggregate, sizes, widths):
    grouped = run[key+"_by_field"]
    array = run[aggregate+"_by_position"]
    total = run[aggregate]
    need(set(grouped)==set(sizes) and all(cutoff(v,sizes[k]) for k,v in grouped.items())
         and len(array)==512 and all(cutoff(x,n) for x,n in zip(array,widths,strict=True))
         and cutoff(total,sum(widths)) and total==sum(array)==sum(grouped.values()), "inconsistent counts")


def check_row(item, active, cached):
    widths = [97920 if cached and i<4 else 147072 for i in range(512)]
    sizes = {k:30*512*v for k,v in FIELDS.items()}
    sizes["logits"] = 49152*(508 if cached else 512)
    call_counts = dict(linear=211,rms=61,silu=30,table=1,attention=30)
    need(item["ordered"]==list(active) and
         exact(item["calls"],{k:call_counts[k]*(508 if cached else 1) for k in active}), "hook coverage")
    need(item["elements"]==sum(widths)==sum(sizes.values()) and
         len(item["matching_ids"])==2 and all(cutoff(v,508) for v in item["matching_ids"]),
         "position coverage")
    partition(item,"outside","outside",sizes,widths)
    partition(item,"bitwise","differing",sizes,widths)
    need(all(item["outside_by_field"][k]<=item["bitwise_by_field"][k] for k in sizes) and
         all(x<=y for x,y in zip(item["outside_by_position"],item["differing_by_position"],strict=True)),
         "mismatching coordinate totals")
    need(is_sha(item["observed_sha256"]) and is_sha(item["reference_sha256"]) and
         (item["observed_sha256"]==item["reference_sha256"])==(item["differing"]==0), "word comparison")
    worst = item["largest_difference"]
    largest = check_coord(worst,widths)
    need(worst["absolute"]==largest and f32(item["witness_h199"]), "max error or witness")
    if not item["differing"]:
        need(largest==0 and item["matching_ids"]==[508,508], "bitwise equality and ranks")
    first = item["first_outside"]
    if item["outside"]:
        err = check_coord(first,widths)
        need(first["position"]==next(i for i,v in enumerate(item["outside_by_position"]) if v) and
             err<=largest and 10000*err>1+10*abs(first["reference"]),"first outside")
    else:
        need(first is None,"reported a nonexistent error")


def check_native(item, ref):
    steps = ref["steps"]
    need(item["outside_by_position"]==[x["outside"] for x in steps] and
         item["differing_by_position"]==[x["differing_binary32"] for x in steps] and
         item["outside"]==ref["outside"]>0 and item["matching_ids"]==[508,508]
         and item["largest_difference"]["absolute"]==max(x["max_abs"]["absolute_error"] for x in steps)
         and item["witness_h199"]==ref["disjoint_witness"]["native"], "native replay")
    need(all(n==sum(x["outside_by_field"].get(k,0) for x in steps)
             for k,n in item["outside_by_field"].items()), "native field totals")
    first = item["first_outside"]
    ref_error = steps[first["position"]]["first"]
    need(first["observed"]==ref_error["native"] and first["reference"]==ref_error["ordered"] and
         ref_error["field"]=="x" and first["index"]==ref_error["layer"]*3264+2688+ref_error["index"],
         "first native coordinate")


def check(report, native, label):
    cached = label=="cached"
    need(label in LABELS and native["numeric_valid"] is False and native["cpu_threads"]==1
         and native["firmware_sha256"]==report["raw_sha256"]==RAW,"native scope")
    runs = report["runs"]
    members = {p:sha256((HERE/p).read_bytes()).hexdigest()
               for p in ("ordered_ops.c","ordered_capture.py","native_capture.py")}
    expect = dict(schema="siant-ordered-interventions-v1",diagnostic_only=True,hardware_verified=False,
                  original_numeric_valid=False,original_sha256=SOURCE,raw_sha256=RAW,
                  mode="cached_greedy" if cached else "uncached_fixed",cpu_threads=1,
                  weights=native["weights_sha256"],config=CONFIG,atol=native["atol"],rtol=native["rtol"],
                  runtime={k:native[k] for k in ("torch","numpy","transformers")},sources=members,
                  positions=512,selections=508,runs=runs)
    need(exact(report,expect) and native["atol"]==1e-4 and native["rtol"]==1e-3,"diagnostic header")
    expected = dict(native=(),ordered=OPS,restored=())
    if not cached:
        for tag in OPS:
            expected["only_"+tag]=(tag,)
            expected["except_"+tag]=tuple(n for n in OPS if n!=tag)
    need(set(runs)==set(expected),"intervention matrix")
    for key,operators in expected.items():
        check_row(runs[key],operators,cached)
    ref = native[label]
    check_native(runs["native"],ref)
    need(exact(runs["native"],runs["restored"]), "temporary hooks not restored")
    need(len({r["reference_sha256"] for r in runs.values()})==1 and
         (cached or runs["ordered"]["reference_sha256"]==RAW) and runs["ordered"]["differing"]==0
         and runs["ordered"]["witness_h199"]==ref["disjoint_witness"]["ordered"], "ordered reference")
    return {k:v["outside"] for k,v in runs.items()}


def controls(doc, native, label):
    n = 0

    def reject(keys, new):
        nonlocal n
        fake = deepcopy(doc)
        it = fake
        for k in keys[:-1]:
            it = it[k]
        last = keys[-1]
        need(it[last]!=new, "ineffective mutation")
        it[last]=new
        try:
            check(fake,native,label)
        except ValueError:
            n += 1
            return
        raise AssertionError("accepted changed evidence "+str(keys))

    for k,v in (("diagnostic_only",False),("original_numeric_valid",True),("hardware_verified",True),
                ("atol",0.0002),("positions",511),("mode","teacher"),("raw_sha256","0"*64)):
        reject([k],v)
    reject(["sources","ordered_ops.c"],"")
    reject(["runs","native","outside"],0)
    reject(["runs","native","differing_by_position",37],0)
    reject(["runs","native","outside_by_field","x"],-1)
    reject(["runs","native","first_outside","position"],1)
    reject(["runs","native","witness_h199"],0.0)
    reject(["runs","restored","observed_sha256"],"f"*64)
    reject(["runs","ordered","observed_sha256"],"e"*64)
    reject(["runs","ordered","calls","linear"],1)
    reject(["runs","ordered","calls","table"],0)
    reject(["runs","ordered","matching_ids",1],507)
    reject(["runs","ordered","elements"],75_300_864 if label=="cached" else 75_104_256)
    reject(["runs","ordered","largest_difference","absolute"],1)
    if label=="uncached":
        reject(["runs","only_linear","ordered"],["rms"])
        reject(["runs","except_attention","calls","rms"],60)
    return n


def review(folder, original, pins, negative):
    need(folder.is_dir() and not folder.is_symlink() and
         {p.name for p in folder.iterdir()}=={"cached.json","uncached.json"},"experiment members")
    native = load(original,SOURCE)
    for label in LABELS:
        doc = load(folder/(label+".json"),pins[label])
        cases = check(doc,native,label)
        n = controls(doc,native,label) if negative else 0
        print(label,"outside",json.dumps(cases,sort_keys=True),"negative",n)


if __name__=="__main__":
    cli = ArgumentParser(description=__doc__,allow_abbrev=False)
    for key in ("archive","original"):
        cli.add_argument("--"+key,type=Path,required=True)
    for label in LABELS:
        cli.add_argument("--"+label+"-sha256",required=True)
    cli.add_argument("--negative",action="store_true")
    options = cli.parse_args()
    review(options.archive,options.original,dict(uncached=options.uncached_sha256,
                                                cached=options.cached_sha256),options.negative)
