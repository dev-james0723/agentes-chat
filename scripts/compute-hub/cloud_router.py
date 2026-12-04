"""Workload routing and the existing reviewed Hub entry point; no second executor."""
from dataclasses import dataclass, asdict
import argparse
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

GPUS = ("T4", "L4", "A100", "H100", "G4")
RUNTIMES = ("CPU", *GPUS)
# Conservative full-device planning capacities; the actual runtime must be checked.
VRAM = {"T4": 16, "L4": 24, "A100": 40, "H100": 80, "G4": 96}
KINDS = ("native", "interactive", "general", "build", "test", "cuda", "training", "inference",
         "embedding", "image", "video", "audio", "data", "repair", "experiment")
GPU_KINDS = frozenset(("cuda", "training", "inference", "embedding", "image", "video", "audio"))
ORDER = {
    "cuda": ("H100", "A100", "G4", "L4", "T4"),
    "training": ("H100", "G4", "A100", "L4", "T4"),
    "inference": ("G4", "H100", "A100", "L4", "T4"),
    "embedding": ("L4", "G4", "H100", "A100", "T4"),
    "image": ("G4", "L4", "H100", "A100", "T4"),
    "video": ("G4", "L4", "H100", "A100", "T4"),
    "audio": ("L4", "G4", "H100", "A100", "T4"),
}
MAX_AGE = 300
RESERVE_FLOOR_MCU = 10000

def number(v, low, high):
    return type(v) in (int, float) and math.isfinite(v) and low <= v <= high

@dataclass(frozen=True)
class Task:
    kind: str
    mode: str = "auto"
    sensitivity: str = "public"
    estimate_minutes: float = 1
    minimum_vram_gib: float = 0
    gpu: str | None = None
    allow_fallback: bool = False
    preference: str = "balanced"
    execution: str = "auto"
    requires_macos: bool = False
    def __post_init__(self):
        if (self.kind not in KINDS or self.mode not in ("auto","local","cloud")
                or self.sensitivity not in ("public","approved","private","unknown")
                or not number(self.estimate_minutes,0,1440)
                or not number(self.minimum_vram_gib,0,1024)
                or self.gpu not in (None,*RUNTIMES)
                or self.preference not in ("balanced","performance")
                or self.execution not in ("auto","script","agent")
                or type(self.requires_macos) is not bool
                or type(self.allow_fallback) is not bool
                or (self.mode=="local" and self.gpu is not None)):
            raise ValueError("invalid or contradictory routing task")

@dataclass(frozen=True)
class HostSample:
    observed_at: int
    load_ratio: float | None
    memory_pressure_level: int | None
    @property
    def busy(self):
        return (self.memory_pressure_level in (2,4) or
                (number(self.load_ratio,0,1000) and self.load_ratio >= 0.85))

def decide(task: Task, host: HostSample, provider: dict, now: int) -> dict:
    """Choose an engine independently of admission; planning never runs a model."""
    result = _decide_location(task, host, provider, now)
    agent = task.execution == "agent" or (
        task.execution == "auto" and task.kind in ("repair", "experiment"))
    result["execution_engine"] = "antigravity" if agent else "script"
    result["engine_readiness"] = "not_checked"
    result["prepare_command"] = "agent" if agent else "recipe"
    result["engine_prerequisites"] = (
        ["runtime_agy_capabilities", "runtime_native_auth", "effective_sandbox",
         "verified_task_artifacts"] if agent else ["reviewed_recipe"])
    if agent and task.kind in GPU_KINDS and result["route"] not in ("local", "defer"):
        # The current outer write sandbox deliberately has no GPU device mounts.
        # Preserve the script GPU route; never imply agent GPU access is ready.
        result.update(route="blocked", reason="agent_cloud_runtime_cpu_only")
        result["gates"].append("agent_gpu_device_passthrough_not_reviewed")
    return result

def _decide_location(task: Task, host: HostSample, provider: dict, now: int) -> dict:
    busy = number(host.observed_at,0,now) and now-host.observed_at <= MAX_AGE and host.busy
    explicit = task.mode=="cloud" or task.gpu is not None
    result = {"route":"local","reason":"","candidates":[],"approved_candidates":[],
              "gates":[],"allocated":False,"requires_native_approval":False}
    def finish(route, reason, *gates):
        result.update(route=route, reason=reason, gates=list(gates))
        return result
    if task.mode=="local":
        return finish("local","owner_requested_local")
    if task.requires_macos or task.kind in ("native","interactive"):
        return finish("blocked" if explicit else "local","native_or_foreground_task")
    if task.sensitivity not in ("public","approved"):
        return finish("blocked" if explicit else ("defer" if busy else "local"),
                      "data_not_approved_for_cloud")
    if not (explicit or busy or task.kind in ("cuda","training") or
            task.estimate_minutes>=5 or task.minimum_vram_gib>0):
        return finish("local","light_work_avoids_cloud_overhead")
    cpu=task.kind not in GPU_KINDS
    if cpu and (task.gpu not in (None,"CPU") or task.minimum_vram_gib>0):
        return finish("blocked","cpu_workload_requested_gpu","classify_acceleration_requirement")
    if not cpu and task.gpu=="CPU":
        return finish("blocked","gpu_workload_requested_cpu","classify_as_general_for_cpu_execution")
    order=("CPU",) if cpu else ORDER[task.kind]
    if task.preference=="performance" and task.kind in ("embedding","audio","image","video"):
        order=("G4","H100","A100","L4","T4")
    if task.gpu:
        order=(task.gpu,)+tuple(g for g in order if g!=task.gpu) if task.allow_fallback else (task.gpu,)
    candidates=[g for g in order if g=="CPU" or VRAM[g]>=task.minimum_vram_gib]
    result.update(candidates=candidates,requires_native_approval=True)
    if not candidates:
        return finish("blocked","no_matching_gpu_capacity","actual_vram_must_be_verified")
    gates=[]
    if not isinstance(provider,dict): provider={}
    allowed=provider.get("allowed_gpus")
    if not isinstance(allowed,list) or any(g not in RUNTIMES for g in allowed):
        allowed=[]
    approved=[g for g in candidates if g in allowed]
    result["approved_candidates"]=approved
    observed=provider.get("observed_at")
    if (provider.get("state")!="balance_verified" or not number(observed,0,now)
            or now-observed>MAX_AGE):
        gates.append("provider_status_stale_or_unknown")
    expires=provider.get("policy_expires_at")
    if (provider.get("existing_cu_policy_verified") is not True
            or type(expires) is not int or expires<=now):
        gates.append("existing_cu_policy_unverified_or_expired")
    if provider.get("dispatch_enabled") is not True or provider.get("admission_ready") is not True:
        gates.append("native_admission_not_ready")
    for name in ("rate_mcu","active_assignments","unknown_jobs"):
        if type(provider.get(name)) is not int or provider[name]!=0:
            gates.append("account_not_idle_or_unresolved:"+name)
    balance=provider.get("balance_mcu")
    held=provider.get("reserved_mcu")
    if (type(balance) is not int or type(held) is not int or held<0
            or balance<=RESERVE_FLOOR_MCU+held):
        gates.append("insufficient_or_unknown_cu")
    if not approved:
        gates.append("no_owner_approved_candidate")
    if gates:
        return finish("blocked","cloud_would_help_but_admission_is_unverified",*gates)
    result["runtime_kind"]="CPU" if cpu else "GPU"
    result["local_dispatch_available"]=provider.get("local_dispatch_enabled") is True
    return finish("cloud_candidate","reviewed_recipe_and_exact_runtime_verification_required")

def sample_host(now=None):
    load=None
    pressure=None
    try:
        load=round(os.getloadavg()[0]/max(os.cpu_count() or 1,1),4)
    except OSError:
        pass
    try:
        r=subprocess.run(["/usr/sbin/sysctl","-n","kern.memorystatus_vm_pressure_level"],
                         stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                         text=True,timeout=2,check=False)
        if r.returncode==0 and r.stdout.strip() in ("1","2","4"):
            pressure=int(r.stdout.strip())
    except (OSError,subprocess.TimeoutExpired):
        pass
    return HostSample(int(time.time()) if now is None else now,load,pressure)

def state_root():
    return Path.home()/".local/state/james-cloud-compute-observer"

def private_root(root):
    root=Path(root)
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    st=root.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077
            or root.resolve()!=root):
        raise ValueError("private canonical telemetry directory required")
    return root

def read_snapshot(root=None):
    root=Path(root) if root is not None else state_root()
    try:
        private_root(root)
        p=root/"snapshot.json"
        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_size>32768:
                return {}
            d=json.load(f)
        return d if isinstance(d,dict) and d.get("schema")==1 else {}
    except (OSError,ValueError):
        return {}

def write_snapshot(snapshot, root=None):
    root=private_root(Path(root) if root is not None else state_root())
    dest=root/"snapshot.json"
    if dest.is_symlink(): raise ValueError("unsafe telemetry target")
    fd,tmp=tempfile.mkstemp(prefix=".snapshot-",dir=root)
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(snapshot,f,sort_keys=True,allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,dest)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    return dest

def provider_probe():
    # Use existing official CLI's read-only normalized provider; never print raw OAuth.
    from compute_hub import probe_usage, configured_from_file, Denied
    # Pin reviewed noninteractive v0.8.0 auth behavior and parser.
    try:
        v=subprocess.run([str(Path.home()/".local/bin/colab"),"version"],
                         stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                         timeout=3,text=True,check=False)
        if v.returncode or v.stdout.strip()!="Version: 0.8.0":
            return {"state":"unavailable","observed_at":int(time.time())}
    except (OSError,subprocess.TimeoutExpired):
        return {"state":"unavailable","observed_at":int(time.time())}
    # Read an already active canonical owner policy and initialized ledger only.
    # A draft must never enable dispatch. The observer never activates a policy.
    root=Path.home().resolve()/".local/state/ac-compute-hub"
    policy=root/"owner-policy.json"
    ledger=root/"ledger.sqlite"
    result=None
    policy_state="missing"
    policy_reason="owner_policy_missing"
    if policy.is_file() and not policy.is_symlink() and ledger.is_file() and not ledger.is_symlink():
        try:
            result=configured_from_file(policy).status()
            policy_state="active" if result.get("existing_cu_policy_verified") else "invalid"
            policy_reason=None if policy_state=="active" else "owner_policy_not_verified"
        except (Denied,OSError,ValueError) as exc:
            result=None
            policy_state="invalid"
            policy_reason=str(exc)[:180]
    elif os.path.lexists(policy):
        policy_state="uninitialized" if policy.is_file() and not policy.is_symlink() else "invalid"
        policy_reason="owner_ledger_not_initialized" if policy_state=="uninitialized" else "unsafe_owner_policy"
    if result is None:
        result=probe_usage()
        result.update(existing_cu_policy_verified=False,dispatch_enabled=False)
    result.update(policy_state=policy_state,policy_reason=policy_reason)
    result["observed_at"]=int(time.time())
    return result

def observe(root=None, refresh_provider=False, scheduled=False, probe=provider_probe):
    # Serialize the one observer; a second invocation reads the current snapshot.
    import fcntl
    root=private_root(Path(root) if root is not None else state_root())
    fd=os.open(root/"observer.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
            raise ValueError("unsafe observer lock")
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            # No second provider request; do not synthesize a fresh timestamp.
            snap=read_snapshot(root)
            if not snap: raise RuntimeError("observer busy; no snapshot yet")
            return snap
        return _observe(root,refresh_provider,scheduled,probe)
    finally:
        os.close(fd)

def _observe(root, refresh_provider, scheduled, probe):
    now=int(time.time())
    old=read_snapshot(root)
    provider=old.get("provider",{})
    if not isinstance(provider,dict): provider={}
    # A scheduled observation never starts a new consent flow after an auth failure.
    # Fresh manual read-only status is required to re-arm provider observations.
    last=provider.get("observed_at")
    due=number(last,0,now) and now-last>=900
    if refresh_provider and (not scheduled or (provider.get("state")=="balance_verified" and due)):
        try:
            provider=probe()
        except Exception:
            provider={"state":"unavailable","observed_at":now}
    if not provider:
        provider={"state":"unavailable","observed_at":None}
    # The read-only provider query takes time; compare against completion, not start.
    now=int(time.time())
    # The observer is advisory, not a trusted entitlement or dispatch issuer.
    fields=("state","observed_at","balance_mcu","rate_mcu","active_assignments",
            "policy_expires_at","cap_mcu","reserved_mcu","active_jobs","unknown_jobs",
            "settlement_pending_jobs","allowed_gpus","allowed_recipes","reserve_mcu_by_gpu",
            "local_dispatch_mode","local_dispatch_enabled","existing_cu_policy_verified",
            "dispatch_enabled","admission_ready","policy_state","policy_reason")
    provider={k:provider[k] for k in fields if k in provider}
    expires=provider.get("policy_expires_at")
    verified=(provider.get("state")=="balance_verified"
              and provider.get("existing_cu_policy_verified") is True
              and type(expires) is int and expires>now)
    provider.update(existing_cu_policy_verified=verified,
                    dispatch_enabled=verified and provider.get("dispatch_enabled") is True,
                    admission_ready=verified and provider.get("admission_ready") is True,
                    local_dispatch_enabled=verified and provider.get("local_dispatch_enabled") is True,
                    subscription_only_verified=False,additional_spending_allowed=False)
    stale=(not number(provider.get("observed_at"),0,now) or now-provider["observed_at"]>1800)
    if stale:
        provider.update(dispatch_enabled=False,admission_ready=False,local_dispatch_enabled=False)
    alerts=[]
    if stale: alerts.append("provider_status_stale")
    if provider.get("state")!="balance_verified": alerts.append("provider_status_unavailable")
    if provider.get("state")=="authorization_required": alerts.append("manual_reauthentication_required")
    if not verified: alerts.append("owner_policy_not_active_or_expired")
    if type(provider.get("unknown_jobs")) is int and provider["unknown_jobs"]>0: alerts.append("unresolved_compute_job")
    if type(provider.get("balance_mcu")) is int and provider["balance_mcu"]<100000: alerts.append("cu_balance_below_100")
    if type(provider.get("active_assignments")) is int and provider["active_assignments"]>0: alerts.append("active_provider_assignment")
    host=sample_host(now)
    if host.busy: alerts.append("host_pressure_elevated")
    snap={"schema":1,"observed_at":now,"host":asdict(host),"provider":provider,
          "provider_stale":stale,"alerts":alerts,"observer_only":True}
    write_snapshot(snap,root)
    return snap

def dispatch_command(args):
    from compute_hub import configured_from_file, Denied, valid_digest
    if not valid_digest(args.job_id):raise Denied("exact job digest required")
    worker=configured_from_file(
        Path.home().resolve()/".local/state/ac-compute-hub/owner-policy.json",
        recovery_only=args.cmd!="submit",
    )
    if args.cmd=="submit":
        return worker.submit_local(args.job_id,args.runtime,args.recipe)
    if args.cmd=="reconcile":
        return worker.reconcile(args.job_id)
    row=worker.inspect_job(args.job_id)
    result={k:row[k] for k in ("id","recipe","gpu","state","amount_mcu")}
    result["result_receipt"]=json.loads(row["result_receipt"]) if row.get("result_receipt") else None
    return result

def main(argv=None):
    argv=list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0]=="recipe":
        from recipe_prepare import main as recipe_main
        return recipe_main(argv[1:])
    if argv and argv[0]=="policy":
        from owner_setup import main as policy_main
        return policy_main(argv[1:])
    if argv and argv[0]=="agent":
        from agent_recipe import main as agent_main
        return agent_main(argv[1:])
    p=argparse.ArgumentParser(description="James Cloud Compute v2: plan/status, capabilities, recipe/agent, policy, and reviewed Hub dispatch.")
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("capabilities")
    for name in ("submit","job","reconcile"):
        q=sub.add_parser(name)
        q.add_argument("--job-id",required=True)
        if name=="submit":
            q.add_argument("--runtime",choices=RUNTIMES,required=True)
            q.add_argument("--recipe",required=True)
    for name in ("status","observe"):
        q=sub.add_parser(name)
        q.add_argument("--refresh-provider",action="store_true")
        if name=="observe": q.add_argument("--scheduled",action="store_true")
    q=sub.add_parser("plan")
    q.add_argument("--kind",choices=KINDS,required=True)
    q.add_argument("--mode",choices=("auto","local","cloud"),default="auto")
    q.add_argument("--sensitivity",choices=("public","approved","private","unknown"),default="unknown")
    q.add_argument("--minutes",type=float,default=1)
    q.add_argument("--vram",type=float,default=0)
    q.add_argument("--gpu",choices=RUNTIMES)
    q.add_argument("--allow-fallback",action="store_true")
    q.add_argument("--preference",choices=("balanced","performance"),default="balanced")
    q.add_argument("--execution",choices=("auto","script","agent"),default="auto")
    q.add_argument("--requires-macos",action="store_true")
    q.add_argument("--refresh-provider",action="store_true")
    args=p.parse_args(argv)
    if args.cmd=="capabilities":
        from cloud_capabilities import local_capabilities
        result=local_capabilities()
    elif args.cmd in ("submit","job","reconcile"):
        from compute_hub import Denied
        try:result=dispatch_command(args)
        except (Denied,OSError,ValueError) as exc:
            print(json.dumps({"state":"blocked","reason":str(exc)[:180]},sort_keys=True))
            return 2
        print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
        return 0 if args.cmd!="submit" or (result.get("result_verified") is True and result.get("cleanup_verified") is True) else 2
    elif args.cmd in ("status","observe"):
        result=observe(refresh_provider=args.refresh_provider,scheduled=getattr(args,"scheduled",False))
    else:
        task=Task(args.kind,args.mode,args.sensitivity,args.minutes,args.vram,args.gpu,
                  args.allow_fallback,args.preference,args.execution,args.requires_macos)
        snap=observe(refresh_provider=args.refresh_provider)
        result=decide(task,HostSample(**snap["host"]),snap["provider"],int(time.time()))
        result["observed_status"]=snap
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
    return 0
if __name__=="__main__": raise SystemExit(main())
