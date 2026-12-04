"""Public, synthetic, comparable CUDA GEMM workload; no external APIs."""
import hashlib,json,math,os
from pathlib import Path
import torch
seed_bytes=(Path(os.environ["JCC_INPUT_DIR"])/"seed.bin").read_bytes()
assert len(seed_bytes)==8
torch.manual_seed(int.from_bytes(seed_bytes,"big"))
assert torch.cuda.is_available()
n=2048
iterations=12
a=torch.randn((n,n),device="cuda",dtype=torch.float16)
b=torch.randn((n,n),device="cuda",dtype=torch.float16)
for _ in range(3): c=a@b
torch.cuda.synchronize()
start=torch.cuda.Event(enable_timing=True)
end=torch.cuda.Event(enable_timing=True)
start.record()
for _ in range(iterations): c=a@b
end.record()
torch.cuda.synchronize()
ms=start.elapsed_time(end)/iterations
checksum=float(c[0,:].float().sum().item())
assert math.isfinite(ms) and ms>0 and math.isfinite(checksum)
d={"schema":1,"gpu":torch.cuda.get_device_name(0),
   "vram_bytes":int(torch.cuda.get_device_properties(0).total_memory),
   "cuda_version":str(torch.version.cuda),"dtype":"float16","n":n,
   "iterations":iterations,"mean_ms":ms,
   "tflops":2*n**3/(ms/1000)/1e12,"checksum":checksum,
   "seed_sha256":hashlib.sha256(seed_bytes).hexdigest()}
(Path(os.environ["JCC_OUTPUT_DIR"])/"benchmark.json").write_text(json.dumps(d,sort_keys=True,allow_nan=False)+"\n")
