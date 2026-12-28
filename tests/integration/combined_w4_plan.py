"""Frozen design for the offline W4A8 channel/row experiment. Standard library only."""
from hashlib import sha256
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import quality_audit_assets as lock
from quality_audit_assets import canonical, need
from check_quality_audit import check_ids, digest, integer, number

GROUPS = {"row": [], "qkv": ["qkv"], "ffn": ["ffn"], "both": ["qkv", "ffn"]}
PARAMS = (1, 16, 3)
ALPHAS = dict(qkv=0.8, ffn=0.6, out=None, down=None)
POWERS = lock.CHANNEL + "/search/w4a8.json"
STEPS = lock.ROW + "/search/steps.f32"
TEACHER = "teacher2"
PLAN = dict(revision=lock.REVISION, powers=lock.TABLES[POWERS], corpora=lock.CORPORA, alphas=ALPHAS,
            candidates=GROUPS, tie_order=list(GROUPS), row_params=list(PARAMS), calibration="calibration",
            row_fit_threads=4, teacher_threads=2, interop=1, scoring="ordered W4A8, sentence reset",
            criterion="minimum selection mean KL(teacher||candidate) across 129 next tokens",
            report="row, both and selected (unique) on samples and holdout", measured_hardware=False)


def sources():
    files = [Path(__file__), HERE / "combined_w4.py", HERE / "check_quality_audit.py"]
    files.extend(lock.ROOT / "tools/models" / name for name in
                 ("channel_convert.py", "row_convert.py", "smollm2.py"))
    return {**lock.sources(), **{p.name: sha256(p.read_bytes()).hexdigest() for p in files}}


def overlap(ids):
    check_ids(ids)
    a, b = ids["selection"], ids["holdout"]
    # A shared ordinary token is possible. Distinguish it from a reused sentence.
    def spans(rows, length):
        return {tuple(row[i:i+length]) for row in rows for i in range(len(row)-length+1)}
    width = 0
    while spans(a, width+1) & spans(b, width+1):
        width += 1
    return dict(sentences=0, equal_inputs=len({tuple(x[:-1]) for x in a} & {tuple(x[:-1]) for x in b}),
                longest_common_token_span=width)


def selected(scores):
    need(set(scores) == set(GROUPS), "incomplete selection")
    for score in scores.values():
        need(score["predictions"] == 129, "selection denominator")
        number(score["mean_kl"], 0, math.inf)
    return min(GROUPS, key=lambda name: scores[name]["mean_kl"])


def reporting(winner):
    need(winner in GROUPS, "unknown choice")
    return list(dict.fromkeys(("row", "both", winner)))


def summarize(rows, sequences, names):
    need(len(rows) == len(sequences) > 0, "missing sentence")
    keys = [TEACHER] + list(names)
    nll, kl, matches = ({k: [] for k in keys}, {k: [] for k in keys}, dict.fromkeys(keys, 0))
    for scores, ids in zip(rows, sequences, strict=True):
        need(set(scores) == set(keys), "unexpected score stream")
        for key in keys:
            record = scores[key]
            digest(record["logits_sha256"])
            need(len(record["steps"]) == len(ids)-1 > 0, "wrong number of predictions")
            for i, step in enumerate(record["steps"]):
                need(integer(step["label"], lock.VOCAB) == ids[i+1], "next-token alignment")
                digest(step["logits_sha256"])
                top1 = integer(step["top1"], lock.VOCAB)
                matches[key] += top1 == scores[TEACHER]["steps"][i]["top1"]
                nll[key].append(number(step["nll"], 0, math.inf))
                if key != TEACHER:
                    kl[key].append(number(step["kl"], 0, math.inf))
                else:
                    need("kl" not in step, "unexpected teacher KL")
    n = len(nll[TEACHER])
    return {k: dict(predictions=n, mean_kl=math.fsum(kl[k])/n, top1_equal=matches[k],
                    perplexity=math.exp(math.fsum(nll[k])/n)) for k in keys}
