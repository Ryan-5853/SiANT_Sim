#!/usr/bin/env python3
"""Bind a fresh plan to the archive, then run a separate seven-position live C check.

The plan pass receives known inputs so it can reconstruct frames. The C
process gets the model and the current token only. Read all archives after
this process has exited.
"""
from argparse import ArgumentParser
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_packed_bundle as review
import packed_host
from check_packed_host import read, require, source_files, join, same


def trial(build, manifest, baseline):
    result = packed_host.live(build,manifest,7)
    result["saved_work_frames"] = packed_host.compare(result,baseline,7)
    source_files(result)
    return result


def verify(build, manifest, runs, root, pin):
    baseline = runs/"dc076eb/long/canonical-w4a8-paired.json"
    fresh = trial(build,manifest,baseline)
    files, data = review.inputs(root,pin)
    full, _ = review.full_validation(root,files,data,runs)
    stats = join(fresh,read(baseline,packed_host.BASELINE),full,count=7)
    archive = data["host.json"]
    for part in ("host","traffic"):
        require(same(fresh[part]["steps"],archive[part]["steps"][:7]),"prefix disagreement "+part)
    checker = build/"bin/siant-packed-check"
    cases = data["binding.json"]["binding"]["cases"]
    for rate, doc in full.items():
        bound = review.path.packed_check.bind(checker,doc,rate)
        require(same(bound,cases[str(rate)]),"newly compiled checker disagreed")
    print(json.dumps(dict(stats,checked_plan_frames=sum(row["frames"] for row in cases.values()),
                          local_provenance=fresh["provenance"]),sort_keys=True))


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__,allow_abbrev=False)
    for key in ("build","manifest","runs","bundle"):
        cli.add_argument("--"+key,type=Path,required=True)
    cli.add_argument("--sha256",required=True)
    args = cli.parse_args()
    verify(args.build,args.manifest,args.runs,args.bundle,args.sha256)
