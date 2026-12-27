"""Rebuild the archive from original BF16 weights, one CPU thread per run."""
from argparse import ArgumentParser
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

DIR = Path(__file__).resolve().parent
sys.path.insert(0,str(DIR))
import check_ordered_capture as check
import resume_reference as ref


def main():
    cli = ArgumentParser(allow_abbrev=False)
    for key in ("source","greedy","runs","archive"):
        cli.add_argument("--"+key,type=Path,required=True)
    for label in check.LABELS:
        cli.add_argument("--"+label+"-sha256",required=True)
    args = cli.parse_args()
    old = args.runs/"d5-native-512/comparison.json"
    pins = dict(cached=args.cached_sha256,uncached=args.uncached_sha256)
    check.review(args.archive,old,pins,negative=False)
    case = "canonical-f32"
    index = ref.index(args.runs/"dc076eb/long/full512.json",case)
    with TemporaryDirectory(prefix="llama-intervention-") as temp:
        reference = Path(temp)/"reference.bin"
        ref.materialize(args.greedy/case/"full/validation.json",index,reference)
        out = Path(temp)/"proof"
        out.mkdir()
        for label in check.LABELS:
            destination = out/(label+".json")
            subprocess.run([sys.executable,"-IB",DIR/"ordered_capture.py","--mode",label,
                            "--source",args.source,"--reference",reference,"--report",old,
                            "--output",destination],check=True)
            check.need(destination.read_bytes()==(args.archive/destination.name).read_bytes(),
                       "not reproducible "+label)
        check.review(out,old,pins,negative=False)


if __name__=="__main__":
    main()
