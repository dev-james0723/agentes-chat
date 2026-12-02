import json, subprocess, hashlib
import torch
assert torch.cuda.is_available()
x=torch.arange(1024, device="cuda", dtype=torch.float32)
y=(x*x).sum()
torch.cuda.synchronize()
assert abs(float(y)-357389824)<128
name=torch.cuda.get_device_name(0)
payload=json.dumps({"gpu":name,"cuda":True,"count":1024,"sum_squares":float(y)},sort_keys=True)
print("AC_GPU_RECEIPT="+payload, flush=True)
print("AC_GPU_SHA256="+hashlib.sha256(payload.encode()).hexdigest(),flush=True)
