"""Reviewed local quantized E5 adapter, bounded microbatches, no downloads."""
import hashlib
import os
from pathlib import Path
import stat

MODEL_SHA="dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88"
TOKENIZER_SHA="0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"
MODEL_REF="e5-small-int8-"+MODEL_SHA[:16]
MICROBATCH=8
MAX_TOKENS=64
DIM=384


def verified(path,digest,cap):
    p=Path(path)
    st=p.lstat()
    if not stat.S_ISREG(st.st_mode) or not 0<st.st_size<=cap:
        raise ValueError("Model artifact")
    with p.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=digest:
            raise ValueError("Artifact digest")
    return str(p)


class LocalOnnxE5:
    model_ref=MODEL_REF

    def __init__(self,directory):
        p=Path(directory)
        if not p.is_absolute() or not p.is_dir():
            raise ValueError("Private reviewed local model directory required")
        model=verified(p/"model.onnx",MODEL_SHA,125000000)
        tokenizer=verified(p/"tokenizer.json",TOKENIZER_SHA,20000000)
        os.environ["TOKENIZERS_PARALLELISM"]="false"
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.cache_namespace="e5-int8-v1-"+hashlib.sha256(
            ("|".join([MODEL_SHA,TOKENIZER_SHA,str(MAX_TOKENS),str(MICROBATCH),ort.__version__,np.__version__,
                       __import__("tokenizers").__version__,"masked-mean-l2-f32"])).encode()).hexdigest()
        self.np=np
        opts=ort.SessionOptions()
        opts.intra_op_num_threads=1
        opts.inter_op_num_threads=1
        opts.execution_mode=ort.ExecutionMode.ORT_SEQUENTIAL
        opts.enable_cpu_mem_arena=False
        opts.enable_mem_pattern=False
        self.session=ort.InferenceSession(model,sess_options=opts,providers=["CPUExecutionProvider"])
        self.inputs={x.name for x in self.session.get_inputs()}
        if not {"input_ids","attention_mask"}<=self.inputs or not self.inputs<={"input_ids","attention_mask","token_type_ids"}:
            raise ValueError("Unexpected model input")
        self.tokenizer=Tokenizer.from_file(tokenizer)
        self.tokenizer.enable_truncation(max_length=MAX_TOKENS)
        self.tokenizer.enable_padding(pad_id=1,pad_token="<pad>")

    def encode(self,texts):
        if not isinstance(texts,list) or len(texts)>32 or any(not isinstance(t,str) or not 0<len(t)<=1024 or not t.startswith(("query: ","passage: ")) for t in texts):
            raise ValueError("Embedding batch")
        np=self.np
        out=[]
        for start in range(0,len(texts),MICROBATCH):
            batch=texts[start:start+MICROBATCH]
            e=self.tokenizer.encode_batch(batch)
            vals={"input_ids":np.array([x.ids for x in e],dtype=np.int64),
                  "attention_mask":np.array([x.attention_mask for x in e],dtype=np.int64),
                  "token_type_ids":np.array([x.type_ids for x in e],dtype=np.int64)}
            y=self.session.run(None,{k:vals[k] for k in self.inputs})[0]
            mask=vals["attention_mask"][:,:,None]
            if y.shape!=(len(batch),mask.shape[1],DIM) or not np.isfinite(y).all() or (mask.sum(1)==0).any():
                raise ValueError("Invalid model output")
            v=(y*mask).sum(1)/mask.sum(1)
            norm=np.linalg.norm(v,axis=1,keepdims=True)
            if not np.isfinite(norm).all() or (norm<1e-12).any():
                raise ValueError("Invalid norm")
            out.extend((v/norm).tolist())
        return out
