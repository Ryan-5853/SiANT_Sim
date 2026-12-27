#!/usr/bin/env python3
"""Isolate arithmetic order in a live 512-position Llama graph.

All substitutions are temporary. Native eager runs before and after the
intervention still use the original F32 threshold. The arithmetic library
gets only contiguous layer inputs, weights and newly allocated output.
"""
from argparse import ArgumentParser
from collections import Counter
import ctypes as ct
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np
from safetensors.torch import load_file
import torch

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import native_capture as trace
from native_capture import HIDDEN, WIDTH, POSITIONS, LAYERS, llama, need

REPORT = "3ea52ccb0fc43b5c40b4d56837d64df7e9cede892c8136ed5e14da63debdcf85"
ARITH = ("linear","rms","silu","table","attention")
FLAGS = ("-std=c11","-fPIC","-shared","-O3","-ffp-contract=off","-fno-fast-math",
         "-Wall","-Wextra","-Werror")


def compile_ops(work):
    out = work/"ordered.so"
    subprocess.run(["cc",*FLAGS,HERE/"ordered_ops.c","-o",out,"-lm"],check=True)
    lib = ct.CDLL(str(out.resolve()))
    lib.rounding_ok.argtypes = []
    lib.rounding_ok.restype = ct.c_int
    need(lib.rounding_ok()==1,"expected nearest binary32, preserving subnormals")
    size, ptr = ct.c_size_t, ct.c_void_p
    for name, types in (("linear",[size]*3+[ptr]*3),("rms",[size,size,ct.c_float]+[ptr]*3),
                        ("heads",[size,size]+[ptr]*4),("silu",[size,ptr,ptr])):
        f = getattr(lib,name+"_f32")
        f.argtypes = types
        f.restype = ct.c_int
    return lib


def invoke(fn, shape, *tensors):
    args = [x.contiguous() for x in tensors]
    need(all(x.dtype==torch.float32 and x.device.type=="cpu" and x.numel() > 0 for x in args), "float inputs")
    need(args[-1] is tensors[-1], "contiguous destination")
    status = fn(*shape,*(x.data_ptr() for x in args))
    need(status==0, "invalid dimension, arithmetic or float environment")
    return args[-1]


class Hooks:
    def __init__(self, lib):
        self.lib = lib
        self.counts = Counter()
        self.history = [0]*LAYERS
        self.cache = torch.empty((2,LAYERS,POSITIONS,192),dtype=torch.float32)
        self.qk = self.val = None
        self.rotary = llama.apply_rotary_pos_emb
        self.used, self.next_position = False, 0
        self.rotary_span = None

    def linear(self, layer, inputs, output):
        self.counts["linear"] += 1
        x, w = inputs[0],layer.weight
        m,k = w.shape
        need(x.ndim==3 and x.shape[0]==1 and x.shape[2]==k and 0<k<=2048 and layer.bias is None
             and output.shape==(1,x.shape[1],m), "dense layout")
        return invoke(self.lib.linear_f32, (x.shape[1],k,m), x,w,torch.empty(output.shape))

    def rms(self, layer, inputs, output):
        self.counts["rms"] += 1
        x = inputs[0]
        need(x.shape==output.shape==(1,x.shape[1],576) and layer.weight.shape==(576,), "rms layout")
        return invoke(self.lib.rms_f32, (x.shape[1],576,layer.variance_epsilon),
                      x,layer.weight,torch.empty(output.shape))

    def silu(self, _, inputs, output):
        self.counts["silu"] += 1
        x = inputs[0]
        need(output.shape==x.shape, "SiLU layout")
        return invoke(self.lib.silu_f32,(x.numel(),),x,torch.empty(output.shape))

    def table(self, _, inputs, output):
        self.counts["table"] += 1
        indices = inputs[1].tolist()
        need(len(indices)==1 and 0<len(indices[0])<=POSITIONS-self.next_position and
             indices[0]==list(range(self.next_position,self.next_position+len(indices[0]))), "rotary indices")
        self.rotary_span = (self.next_position, len(indices[0]))
        self.next_position += len(indices[0])
        angles = [[p*math.pow(100000,-j/32) for j in range(32)] for p in indices[0]]
        values = tuple(torch.tensor([[[fn(x) for x in row]*2 for row in angles]],dtype=torch.float32)
                       for fn in (math.cos,math.sin))
        need(all(x.shape==y.shape for x,y in zip(values,output,strict=True)), "rotary shape")
        return values

    def remember(self, _, __, output):
        need(self.val is None, "dangling value")
        self.val = output

    def rotate(self,*args,**kwargs):
        need(self.qk is None, "dangling rotary result")
        self.qk = self.rotary(*args,**kwargs)
        return self.qk

    def heads(self, layer, inputs, index):
        self.counts["attention"] += 1
        start = self.history[index]
        _,n,_ = inputs[0].shape
        end = start+n
        if self.rotary_span is not None:
            need((start,n)==self.rotary_span, "layer history versus position ids")
        q,k = (a.transpose(1,2).contiguous() for a in self.qk)
        v = self.val
        self.qk = self.val = None
        need(inputs[0].shape==(1,n,576) and n>0 and end<=POSITIONS and q.shape==(1,n,9,64)
             and k.shape==(1,n,3,64) and v.shape==(1,n,192), "GQA layout")
        ks,vs = self.cache[:,index]
        ks[start:end].copy_(k.view(n,192))
        vs[start:end].copy_(v[0])
        self.history[index] = end
        return (invoke(self.lib.heads_f32,(start,n),q,ks[:end],vs[:end],torch.empty(inputs[0].shape)),)

    def run(self, model, active, cached, tokens):
        need(not self.used, "one session per hook set")
        self.used = True
        hooks = []
        need(len(active)==len(set(active)) and set(active)<=set(ARITH), "unknown operator")

        def add(key,module):
            if key in active:
                hooks.append(module.register_forward_hook(getattr(self,key)))

        try:
            if "attention" in active:
                llama.apply_rotary_pos_emb = self.rotate
            add("table",model.model.rotary_emb)
            add("rms",model.model.norm)
            add("linear",model.lm_head)
            for i,block in enumerate(model.model.layers):
                add("rms",block.input_layernorm)
                add("rms",block.post_attention_layernorm)
                add("silu",block.mlp.act_fn)
                for key in ("q_proj","k_proj","v_proj","o_proj"):
                    add("linear",getattr(block.self_attn,key))
                for key in ("up_proj","gate_proj","down_proj"):
                    add("linear",getattr(block.mlp,key))
                if "attention" in active:
                    hooks.append(block.self_attn.v_proj.register_forward_hook(self.remember))
                    hooks.append(block.self_attn.o_proj.register_forward_pre_hook(
                        lambda layer,inputs,i=i:self.heads(layer,inputs,i)))
            data,calls = trace.capture(model,cached,tokens)
        finally:
            for handle in reversed(hooks):
                handle.remove()
            llama.apply_rotary_pos_emb = self.rotary
        count = 508 if cached else 1
        expect = dict(linear=211,rms=61,attention=30,table=1,silu=30)
        need(self.next_position==(POSITIONS if "table" in active else 0), "position ids")
        need(calls==count*LAYERS and dict(self.counts)=={k:count*expect[k] for k in active}
             and self.history==[POSITIONS if "attention" in active else 0]*LAYERS
             and self.val is self.qk is None, "incomplete hooks")
        return data


def prepare(source, reference, report):
    need(trace.sha(report)==REPORT and trace.sha(reference)==trace.RAW and
         trace.sha(source/"config.json")==trace.CONFIG and
         trace.sha(source/"model.safetensors")==trace.WEIGHTS, "expected pinned inputs")
    meta = json.loads(report.read_bytes())
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    need(sys.byteorder=="little" and np.__version__==meta["numpy"] and torch.__version__==meta["torch"]
         and trace.transformers.__version__==meta["transformers"] and meta["numeric_valid"] is False
         and meta["input_ids"]==trace.PROMPT+meta["generated_ids"][:-1], "scope")
    cfg = llama.LlamaConfig.from_json_file(str(source/"config.json"))
    cfg._attn_implementation = "eager"
    model = llama.LlamaForCausalLM(cfg).eval().float()
    weights = load_file(str(source/"model.safetensors"),device="cpu")
    weights["lm_head.weight"] = weights["model.embed_tokens.weight"]
    model.load_state_dict(weights,strict=True)
    ref = np.memmap(reference,mode="r",shape=(POSITIONS,WIDTH),dtype="<f4")
    return model,ref,meta


def stats(data, ref, cached):
    keys = (*trace.layers(ref[:1]), "logits")
    outside = dict.fromkeys(keys,0)
    unequal = dict.fromkeys(keys,0)
    hist, bits = [], []
    evidence, target = sha256(),sha256()
    worst, first = None,None
    matches = [0,0]
    width = 0
    for i in range(POSITIONS):
        n = HIDDEN if cached and i<4 else WIDTH
        a,b = data[i,:n],ref[i,:n]
        need(np.isfinite(a).all() and np.isfinite(b).all() and np.isnan(data[i,n:]).all(), "nonfinite")
        evidence.update(a)
        target.update(b)
        diff = a.view("<u4")!=b.view("<u4")
        gap = np.abs(a.astype(np.float64)-b)
        tol = 1+10*np.abs(b.astype(np.float64))
        bad = 10000*gap > tol
        j = int(gap.argmax())
        if worst is None or gap[j]>worst["absolute"]:
            worst = dict(position=i,index=j,observed=float(a[j]),reference=float(b[j]),absolute=float(gap[j]))
        hist.append(int(bad.sum()))
        bits.append(int(diff.sum()))
        width += n
        if hist[-1] and first is None:
            j = int(bad.argmax())
            first = dict(position=i,index=j,observed=float(a[j]),reference=float(b[j]))
        for dst,mask in ((outside,bad),(unequal,diff)):
            for name,array in trace.layers(mask).items():
                dst[name] += int(array.sum())
            dst["logits"] += int(mask[HIDDEN:].sum())
        if i>=4:
            old,new = b[HIDDEN:].copy(),a[HIDDEN:].copy()
            for rank in (0,1):
                m,k = int(old.argmax()),int(new.argmax())
                matches[rank] += int(m==k)
                old[m] = new[k] = -np.inf
    need(sum(bits)==sum(unequal.values()) and sum(hist)==sum(outside.values()), "partition")
    return dict(elements=width,observed_sha256=evidence.hexdigest(),reference_sha256=target.hexdigest(),
                differing=sum(bits),outside=sum(hist),outside_by_field=outside,bitwise_by_field=unequal,
                outside_by_position=hist,differing_by_position=bits,
                witness_h199=float(trace.layers(data)["h"][37,28,199]),
                first_outside=first,largest_difference=worst,matching_ids=matches)


def scenarios():
    # One intervention from the native path and its complement from the
    # ordered path bracket the contributions. Neither group is additive.
    yield "native",()
    yield "ordered",ARITH
    for name in ARITH:
        yield "only_"+name,(name,)
        yield "except_"+name,tuple(k for k in ARITH if k!=name)
    yield "restored",()


def investigate(model, ref, meta, lib, cached):
    records = {}
    label = "cached" if cached else "uncached"
    original = llama.apply_rotary_pos_emb
    for tag,active in scenarios():
        if cached and tag not in ("native","ordered","restored"):
            continue
        hooks = Hooks(lib)
        values = hooks.run(model,active,cached,meta["input_ids"])
        need(llama.apply_rotary_pos_emb is original, "rotary observer leaked")
        info = stats(values,ref,cached)
        if not active:
            points,_ = trace.compare(values,ref,meta[label],4 if cached else 0)
            need(info["outside"]==len(points)>0, "historical native errors changed")
        if tag=="ordered":
            need(info["differing"]==info["outside"]==0 and info["matching_ids"]==[508,508] and
                 info["observed_sha256"]==info["reference_sha256"], "ordered execution differs")
        records[tag] = dict(info, ordered=list(active), calls=dict(hooks.counts))
        print(label,tag,info["differing"],info["outside"],info["matching_ids"],flush=True)
        del values,hooks
    need(records["native"]==records["restored"],"original operator results did not return")
    return records


def experiment(source, reference, report, cached):
    model,ref,meta = prepare(source,reference,report)
    with TemporaryDirectory(prefix="arithmetic-") as temp:
        lib = compile_ops(Path(temp))
        runs = investigate(model,ref,meta,lib,cached)
    return dict(schema="siant-ordered-interventions-v1",diagnostic_only=True,hardware_verified=False,
                original_numeric_valid=False,original_sha256=REPORT,raw_sha256=trace.RAW,
                mode="cached_greedy" if cached else "uncached_fixed",cpu_threads=1,
                weights=trace.WEIGHTS,config=trace.CONFIG,atol=1e-4,rtol=1e-3,
                runtime={k:meta[k] for k in ("torch","numpy","transformers")},
                sources={name:trace.sha(HERE/name) for name in ("ordered_ops.c","ordered_capture.py","native_capture.py")},
                positions=512,selections=508,runs=runs)


def main():
    cli = ArgumentParser(description=__doc__,allow_abbrev=False)
    for key in ("source","reference","report","output"):
        cli.add_argument("--"+key,type=Path,required=True)
    cli.add_argument("--mode",choices=("cached","uncached"),required=True)
    opt = cli.parse_args()
    need(not opt.output.exists(), "output already exists")
    report = experiment(opt.source,opt.reference,opt.report,opt.mode=="cached")
    encoded = (json.dumps(report,separators=(",",":"),sort_keys=True,allow_nan=False)+"\n").encode()
    with opt.output.open("xb") as out:
        out.write(encoded)
    print(sha256(encoded).hexdigest())


if __name__ == "__main__":
    main()
