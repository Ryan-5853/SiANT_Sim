#!/usr/bin/env python3
"""Check the optional paired W4A8 load experiment without an emulator or board.

The externally supplied bundle digest commits to every child report. The
per-route summaries also pin the source and raw M7 readback bytes. Only the
image-level checks require --weights. Nothing here measures hardware speed.
"""
from argparse import ArgumentParser
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import json
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tests"/"integration"))
import check_packed_host as cpu
import check_packed_m7 as arm
import check_packed_path as path
from check_packed_host import read, require
from check_packed_m7 import digest

REV = {"sim":"046e563688709e1e85d61aa695a2efa277b1cde6",
       "checker":"9a3ebeb4d0634199f2278ba266435dd66a9d44ec",
       "port":"7a88b3183bd3f7096bab8af84d596fe6e1cb823e",
       "legacy":"778ce008d11c00dfc56d901a51e2fa6346edbfe3"}
ENGINE = "3b71fde821567940ac3281630c2eda771be6c1996784595e126a7e2762d71a11"
NINJA = "3df31202992d9ca04ed8d37edd0dd1343038d411645226b4c7860c0197f75055"
PRIOR = "0218247979a3ba5857d687eb9118e61b7ce99196738311d5f6799831d1449271"
MAKE_V1 = "1b59b75ebf55754e1a5d64eed708fb4414c9fb578cba0cc096597ccdd3ce9274"
LIB = "8e43840a66f961d0836137009f8d5fb81c776dd5ac841b406740df521ae94b05"
CLAIMS = dict(full_positions=512,host_positions=512,trace_positions=16,hal_positions=1,hal_generated=0)
TRIPLET = {"summary.json","evidence.json","checkpoints.bin"}


def canonical(obj):
    return digest((json.dumps(obj,sort_keys=True,indent=2,allow_nan=False)+"\n").encode())


def directory(root, names):
    require(root.is_dir() and not root.is_symlink(), "expected a real directory "+str(root))
    entries = list(root.iterdir())
    require({p.name for p in entries} == names and not any(p.is_symlink() for p in entries),
            "directory members "+str(root))


def inputs(root, pin):
    ordinary = {"host.json","legacy-host.json","manifest.json","binding.json","path.json"}
    results = {"index.json","summary.json","52000000.json","64000000.json"}
    directory(root, ordinary | {"bundle.json","full","legacy","m7"})
    directory(root/"full", results)
    names = ordinary | {"full/"+k for k in results}
    for family in ("legacy","m7"):
        directory(root/family, {"rx0","rx2"})
        for rx in ("rx0","rx2"):
            directory(root/family/rx,TRIPLET)
            names.add(f"{family}/{rx}/summary.json")
    pack = read(root/"bundle.json",pin)
    files = pack["files"]
    expect = dict(schema="siant-w4a8-experiment-1",source=REV,experimental=True,hardware_verified=False,
                  scope=CLAIMS,files=files)
    require(cpu.same(pack, expect) and set(files) == names and files["manifest.json"] == arm.MANIFEST,
            "bundle identification")
    return files, {k: read(root/k,files[k]) for k in sorted(names)}


def full_validation(root, files, reports, runs):
    baseline = runs/"f5277be/timing"
    pin = files["full/index.json"]
    index = reports["full/index.json"]
    require(index["positions"] == 512 and index["engine_sha256"] == ENGINE and
            index["result_sha256"] == {str(n):files[f"full/{n}.json"] for n in cpu.LINKS},
            "which Full engine and rates")
    args = SimpleNamespace(verify=root/"full",trust=pin,baseline=baseline,bind=None,summary=None)
    output = StringIO()
    with redirect_stdout(output):
        path.packed_check.verify(args)
    summary = reports["full/summary.json"]
    generated = json.loads(output.getvalue())
    require(cpu.same(summary,dict(generated,binding=summary["binding"])), "Full summary")
    bound = reports["binding.json"]
    binding = bound["binding"]
    require(cpu.same(bound,dict(summary,binding=binding)) and
            set(binding) == {"checker_sha256","cases"} and
            binding["checker_sha256"] == "0e36453074673e1cfe22b07e5f30fcf897fdc7a1ababc377bef08147855b95ab" and
            cpu.same(summary["binding"],dict(binding,
                     checker_sha256="1a8f424f25951e9efd548270b0aa592f513476809ea8afbfb9ec9ac587e60302"))
            and set(binding["cases"]) == {str(n) for n in cpu.LINKS}, "binding scope")
    full = {k:reports[f"full/{k}.json"] for k in cpu.LINKS}
    for k,item in full.items():
        expect = dict(positions=512,frames=sum(x["frames"] for x in item["steps"]),
                      request_sha256=item["request_sha256"],expected_reply_sha256=item["reply_sha256"])
        require(cpu.same(binding["cases"][str(k)],expect) and expect["frames"] == 4500992,
                "reconstructed frames differ")
    _, original = path.packed.references(baseline)
    slowdown = read(runs/"0fbcf98/command.json",path.path.CALIBRATION)
    path_args = reports["path.json"], pin, original, full, slowdown["steps"]
    path.verify(*path_args)
    return full, path_args


def hosts(reports, runs, full, negative):
    old = read(runs/"dc076eb/long/canonical-w4a8-paired.json",cpu.BASELINE)
    control, packed = reports["legacy-host.json"],reports["host.json"]
    for current, exe in ((control,PRIOR),(packed,NINJA)):
        cpu.source_files(current)
        provenance = current["provenance"]
        require(provenance["engine_sha256"] == exe and provenance["library_sha256"] == LIB
                and provenance["manifest_sha256"] == arm.MANIFEST, "C run artifacts")
    previous = cpu.join(control,old,full)
    now = cpu.join(packed,old,full)
    expect = dict(control,provenance=dict(control["provenance"],engine_sha256=NINJA))
    require(previous == now and cpu.same(packed,expect), "C execution drift between plans")
    if negative:
        cpu.controls(packed,old,full)
    return now


def sources(record):
    for name,sha in record["sources"].items():
        p = ROOT/name
        require(not Path(name).is_absolute() and ".." not in Path(name).parts and
                p.is_file() and not p.is_symlink() and digest(p.read_bytes()) == sha, "port source "+name)
    raw = dict(record["files"])
    require(raw.pop("fixtures/siant-packed-feedback") == record["engine_sha256"], "staged engine")
    cfg = raw.pop("fixtures/config.json")
    require(len(bytes.fromhex(cfg)) == 32, "entry profile")
    if "plan_revision" in record:
        require(raw.pop("entry.py") == record["sources"]["tests/firmware/port/packed19_v2_entry.py"],
                "V2 entry")
        raw["entry.py"] = raw.pop("fixtures/packed19_entry.py")
    require(raw["entry.py"] == record["sources"]["tests/firmware/port/packed19_entry.py"],
            "V1 reference")
    return raw


def compare_cpu(previous, current, old_sha, brief, legacy):
    for obj, kind, plan, build, stamp in ((previous,"siant-packed19-cpu","packed_projection_v1","unix_makefiles",MAKE_V1),
                                         (current,"siant-packed19-v2-cpu","packed_projection_v2","ninja",NINJA)):
        require(obj["kind"] == kind and obj["test_plan"] == plan and obj["engine_build"] == build
                and obj["engine_sha256"] == stamp, "M7 plan or build")
        meta = legacy if obj is previous else brief
        require(all(obj[k] == meta[k] for k in meta.keys() & obj.keys() if k != "coverage"),
                "header and report disagree")
    before, after = sources(previous), sources(current)
    require(before == after and current["plan_revision"] == REV["sim"], "changed isolated inputs")
    control = dict(revision=REV["legacy"],evidence_sha256=old_sha,inputs_sha256=canonical(before))
    for k in ("audit","result","coverage"):
        require(cpu.same(previous[k],current[k]),"changed M7 "+k)
        control[k+"_sha256"] = canonical(previous[k])
    require(current["v1_control"] == control == brief["v1_control"], "V1 comparison sources")


def m7(root, files, reports, full, weights, negative):
    step = full[52000000]["steps"][0]
    image = None
    if weights:
        require(weights.is_file() and not weights.is_symlink() and weights.stat().st_size == arm.EXTENT, "image type")
        image = weights.read_bytes()
        require(digest(image) == arm.IMAGE, "weight image")
    n, routes = 0, []
    for rx in (0,2):
        rows = []
        for family,host in (("legacy","legacy-host.json"),("m7","host.json")):
            key = f"{family}/rx{rx}/summary.json"
            folder, meta, pin = (root/key).parent, reports[key], files[key]
            data = read(folder/"evidence.json",meta["evidence_sha256"])
            rows.append((data,meta))
            peers = reports["manifest.json"], image, step, reports[host]
            routes.append(arm.check_route(folder,pin,rx,*peers))
            if negative and family=="m7":
                n += arm.controls(folder,pin,*peers)
        (a,old),(b,cur) = rows
        compare_cpu(a,b,old["evidence_sha256"],cur,old)
    require(all(cpu.same(routes[0],r) for r in routes[1:]),"unequal M7 workloads")
    return n


def verify(runs, root, pin, weights=None, negative=False):
    files, reports = inputs(root,pin)
    full, detail = full_validation(root,files,reports,runs)
    stats = hosts(reports,runs,full,negative)
    failures = m7(root,files,reports,full,weights,negative)
    timing = path.controls(*detail) if negative else 0
    return dict(stats, full_rates=list(cpu.LINKS), path_observations=80, path_positions=16,
                m7_positions=1,m7_selections=0,rx=[0,2],m7_negative=failures,
                path_negative=timing,image_verified=bool(weights),experimental=True)


def main():
    ap = ArgumentParser(description=__doc__,allow_abbrev=False)
    ap.add_argument("--runs",type=Path,required=True)
    ap.add_argument("--bundle",type=Path,required=True)
    ap.add_argument("--sha256",required=True)
    ap.add_argument("--weights",type=Path)
    ap.add_argument("--negative",action="store_true")
    args = ap.parse_args()
    result = verify(args.runs,args.bundle,args.sha256,args.weights,args.negative)
    print(json.dumps(result,sort_keys=True))


if __name__ == "__main__":
    main()
