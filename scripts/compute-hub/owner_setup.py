"""Prepare reviewable policies and activate only their exact reviewed scope.

Never purchase CU or grant a standing local or native AC permission.
Activation requires the exact reviewed draft digest and current owner scope.
"""
import argparse,fcntl,hashlib,json,os,secrets,stat,time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from compute_hub import (ColabTransport,Denied,private_dir,load_owner_policy,
                         load_reviewed_recipe,read_bounded_file,valid_digest, RUNTIMES, Ledger)

ROOT=Path.home().resolve()/".local/state/ac-compute-hub"
SOURCE=Path(__file__).resolve().parent
RESERVES={"CPU":1000,"G4":8000,"H100":8000,"A100":5000,"L4":3000,"T4":2000}
CAP=30000
def sha(raw):return hashlib.sha256(raw).hexdigest()
def raw_json(value):return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
def put(path,raw):
    if os.path.lexists(path):
        if read_bounded_file(path,len(raw))!=raw: raise Denied("existing owner artifact differs")
        return
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(raw);f.flush();os.fsync(f.fileno())
def mkdir(path):
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    private_dir(path)
def receipt(path,digest):
    d=load_owner_policy(path,int(time.time()))
    if sha(read_bounded_file(path,8192))!=digest:raise Denied("policy draft identity changed")
    return d

@contextmanager
def owner_lock():
    """Share ConfiguredWorker.exclusive's lock; never publish during dispatch."""
    private_dir(ROOT)
    fd=os.open(ROOT/"compute-worker.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
            raise Denied("unsafe worker lock")
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise Denied("another worker owns the account")
        yield
    finally:os.close(fd)

def replacement_policy(expected,account,window=None):
    """Inspect the exact old policy, without reviving its dispatch permission."""
    active=ROOT/"owner-policy.json"
    if expected is None:
        if os.path.lexists(active):raise Denied("active policy exists; exact replacement digest required")
        return None,None
    if not valid_digest(expected):raise Denied("exact old policy digest required")
    raw=read_bounded_file(active,8192)
    if sha(raw)!=expected:raise Denied("active policy does not match replacement digest")
    old=load_owner_policy(active,int(time.time()),recovery_only=True)
    if read_bounded_file(active,8192)!=raw:raise Denied("active policy changed during replacement review")
    if old["account_sha256"]!=account or (window is not None and old["window"]!=window):
        raise Denied("replacement must preserve the account and ledger window")
    return old,raw

def existing_ledger(required=False):
    path=ROOT/"ledger.sqlite"
    if os.path.lexists(path):return Ledger(path,existing_only=True)
    if required:raise Denied("replacement requires the existing owner ledger")
    return None

def retained_budget(ledger,policy):
    """Mirror reservation accounting, including unresolved older-window CU."""
    used=0
    if ledger is not None:
        with ledger._connect() as c:
            active,used=c.execute("""SELECT
                COALESCE(SUM(CASE WHEN state IN ('held','running','unknown') THEN 1 ELSE 0 END),0),
                COALESCE(SUM(CASE WHEN account=? THEN CASE
                    WHEN window=? AND state IN ('held','running','unknown','settlement_pending') THEN amount
                    WHEN window=? AND state='settled' THEN actual
                    WHEN window<>? AND state='settlement_pending' THEN amount
                    ELSE 0 END ELSE 0 END),0) FROM jobs""",
                (policy["account_sha256"],policy["window"],policy["window"],policy["window"])).fetchone()
        if active:raise Denied("held, running or unknown jobs require reconciliation before policy replacement")
    reserves=policy["gpu_reserves_mcu"]
    needed=(sum(reserves[j["gpu"]] for j in policy["local_jobs"])
            if policy["local_dispatch"]=="canary" else max(reserves.values()))
    if used>policy["cap_mcu"]:raise Denied("new cap is below retained consumption or reservations")
    if used+needed>policy["cap_mcu"]:raise Denied("new cap cannot fit retained CU and the reviewed job reservations")
    return used

def sync_root():
    fd=os.open(ROOT,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)

def publish_policy(raw,digest,old_digest,account,window):
    """Called under the worker lock; archive first, then compare and replace."""
    active=ROOT/"owner-policy.json"
    old,old_raw=replacement_policy(old_digest,account,window)
    if old is not None:
        if digest==old_digest:raise Denied("replacement must identify a new reviewed policy")
        archive=ROOT/("owner-policy-retired-"+old_digest+".json")
        put(archive,old_raw)
        load_owner_policy(archive,int(time.time()),recovery_only=True)
        if read_bounded_file(archive,8192)!=old_raw:raise Denied("retired policy archive identity changed")
        archive.chmod(0o400)
        fd=os.open(archive,os.O_RDONLY|os.O_NOFOLLOW)
        try:os.fsync(fd)
        finally:os.close(fd)
        sync_root()
    staged=ROOT/("owner-policy-switch-"+secrets.token_hex(16)+".json")
    try:
        # Isolate the active bytes from the review draft's inode.
        put(staged,raw);receipt(staged,digest)
        replacement_policy(old_digest,account,window)
        if old is None:
            os.link(staged,active,follow_symlinks=False)
            staged.unlink()
        else:
            os.replace(staged,active)
        sync_root()
        receipt(active,digest)
    finally:
        if os.path.lexists(staged):staged.unlink()
def account_evidence(path, account, now):
    """Reuse recorded account evidence without refreshing or inventing its date."""
    try:
        value=json.loads(read_bounded_file(Path(path),8192))
        evidence=value["account_evidence"]
        if (value.get("account_sha256")!=account or not isinstance(evidence,dict)
                or set(evidence)!={"kind","plan","observed_at","no_new_purchases"}
                or evidence["kind"]!="paid_plan_receipt"
                or evidence["plan"] not in ("Google AI Ultra","Google AI Ultra (20 TB)")
                or type(evidence["observed_at"]) is not int
                or not 0<=now-evidence["observed_at"]<=30*86400
                or evidence["no_new_purchases"] is not True):
            raise Denied("recorded account evidence is missing, stale or mismatched")
        return dict(evidence)
    except (KeyError,TypeError,ValueError) as exc:
        if isinstance(exc,Denied):raise
        raise Denied("recorded account evidence required") from exc

def prepare(account, evidence_file=None):
    if not valid_digest(account):raise Denied("expected reviewed account digest required")
    if evidence_file is None:raise Denied("account evidence file required; no plan receipt is synthesized")
    evidence=account_evidence(evidence_file,account,int(time.time()))
    mkdir(ROOT);mkdir(ROOT/"recipes");mkdir(ROOT/"artifacts")
    if os.path.lexists(ROOT/"owner-policy.json"):raise Denied("existing active policy requires reconciliation")
    cli=(Path.home()/".local/bin/colab").resolve(strict=True)
    smoke=SOURCE/"gpu_smoke.py"
    code=(SOURCE/"benchmark_recipe.py").read_bytes();data=(20261129).to_bytes(8,"big")
    manifest={"version":1,"data_class":"public","consent_ref":None,
              "script":{"bytes":len(code),"sha256":sha(code)},
              "inputs":[{"name":"seed.bin","bytes":len(data),"sha256":sha(data)}],
              "outputs":[{"name":"benchmark.json","max_bytes":4096}],
              "gpus":[g for g in RESERVES if g!="CPU"],"wall_seconds":150}
    raw=raw_json(manifest);recipe="recipe-"+sha(raw)
    path=ROOT/"recipes"/recipe;mkdir(path);mkdir(path/"inputs")
    put(path/"manifest.json",raw);put(path/"job.py",code);put(path/"inputs"/"seed.bin",data)
    load_reviewed_recipe(ROOT/"recipes",recipe)
    now=int(time.time());nonce=secrets.token_hex(16)
    reserves={g:n for g,n in RESERVES.items() if g!="CPU"}
    jobs=[{"id":sha((nonce+":"+recipe+":"+gpu).encode()),"gpu":gpu,"recipe":recipe} for gpu in reserves]
    d={"version":3,"billing_mode":"existing_cu_only","account_sha256":account,
       "window":datetime.now().strftime("%Y-%m"),"cap_mcu":CAP,"expires_at":now+7200,
       "cli_sha256":sha(cli.read_bytes()),"recipe_sha256":sha(smoke.read_bytes()),
       "artifact_root":str(ROOT/"artifacts"),"gpu_reserves_mcu":reserves,
       "recipe_ids":[recipe],"local_dispatch":"canary","local_jobs":jobs,
       "account_evidence":evidence}
    tr=ColabTransport(d,ROOT,smoke);actual,usage=tr.preflight()
    if actual!=account or usage.active_assignments or usage.rate_mcu or usage.balance_mcu<CAP+10000:
        raise Denied("current account, balance or idle state did not pass")
    raw=raw_json(d);digest=sha(raw);p=ROOT/("owner-policy-draft-"+digest+".json")
    put(p,raw);receipt(p,digest)
    return {"state":"draft_only","policy_sha256":digest,"recipe":recipe,"jobs":jobs,
            "expires_at":d["expires_at"],"reserved_ceiling_cu":CAP/1000,"estimated_job_reserves_cu":{g:v/1000 for g,v in reserves.items()},
            "observed_balance_cu":usage.balance_mcu/1000,"standing_permission":False}

def prepare_reviewed(account, recipes, runtimes, cap_mcu, valid_seconds, evidence_file, mode="canary",
                     replace_policy_sha256=None):
    if (not valid_digest(account) or not isinstance(recipes,list) or not 1<=len(recipes)<=64
            or len(set(recipes))!=len(recipes) or not isinstance(runtimes,list) or not runtimes
            or any(g not in RUNTIMES for g in runtimes) or len(set(runtimes))!=len(runtimes)
            or mode not in ("canary","reviewed") or type(cap_mcu) is not int or not 1000<=cap_mcu<=100000
            or type(valid_seconds) is not int or not 60<=valid_seconds<=86400):
        raise Denied("invalid bounded reviewed-policy request")
    old,_=replacement_policy(replace_policy_sha256,account)
    now=int(time.time())
    evidence=account_evidence(evidence_file,account,now)
    manifests={rid:load_reviewed_recipe(ROOT/"recipes",rid) for rid in recipes}
    if any(not set(runtimes).issubset(m["gpus"]) for m in manifests.values()):
        raise Denied("requested runtime not permitted by every exact recipe")
    reserves={g:RESERVES[g] for g in runtimes}
    if any(n>cap_mcu for n in reserves.values()):raise Denied("cap below per-job reservation")
    jobs=[]
    if mode=="canary":
        if len(recipes)*len(runtimes)>64:raise Denied("too many exact reviewed jobs")
        nonce=secrets.token_hex(16)
        jobs=[{"id":sha((nonce+":"+rid+":"+g).encode()),"gpu":g,"recipe":rid}
              for rid in recipes for g in runtimes]
        if sum(reserves[j["gpu"]] for j in jobs)>cap_mcu:
            raise Denied("cap cannot reserve every exact reviewed job")
    mkdir(ROOT);mkdir(ROOT/"artifacts")
    cli=(Path.home()/".local/bin/colab").resolve(strict=True)
    smoke=SOURCE/"gpu_smoke.py"
    policy={"version":3,"billing_mode":"existing_cu_only","account_sha256":account,
            "window":old["window"] if old is not None else datetime.now().strftime("%Y-%m"),
            "cap_mcu":cap_mcu,"expires_at":now+valid_seconds,
            "cli_sha256":sha(cli.read_bytes()),"recipe_sha256":sha(smoke.read_bytes()),
            "artifact_root":str(ROOT/"artifacts"),"gpu_reserves_mcu":reserves,
            "recipe_ids":recipes,"local_dispatch":mode,"local_jobs":jobs,"account_evidence":evidence}
    raw=raw_json(policy);digest=sha(raw)
    path=ROOT/("owner-policy-draft-"+digest+".json")
    with owner_lock():
        replacement_policy(replace_policy_sha256,account,policy["window"])
        ledger=existing_ledger(required=old is not None)
        transport=ColabTransport(policy,ROOT,smoke)
        actual,usage=transport.preflight()
        if actual!=account or usage.active_assignments or usage.rate_mcu or usage.balance_mcu<cap_mcu+10000:
            raise Denied("current account, balance or idle state did not pass")
        used=retained_budget(ledger,policy)
        replacement_policy(replace_policy_sha256,account,policy["window"])
        put(path,raw);receipt(path,digest)
    return {"state":"draft_only","policy_sha256":digest,"recipes":recipes,"jobs":jobs,
            "runtimes":runtimes,"expires_at":policy["expires_at"],"reserved_ceiling_cu":cap_mcu/1000,
            "estimated_job_reserves_cu":{g:n/1000 for g,n in reserves.items()},
            "observed_balance_cu":usage.balance_mcu/1000,"standing_permission":mode=="reviewed",
            "activation_scope":"one-time-reviewed-jobs" if mode=="canary" else "reviewed-recipes",
            "account_evidence_observed_at":evidence["observed_at"],"dispatch_authorized":False,
            "replace_policy_sha256":replace_policy_sha256,"retained_ledger_mcu":used}

def activate(digest,scope,replace_policy_sha256=None):
    scopes={"one-time-public-canary":"canary","one-time-reviewed-jobs":"canary","reviewed-recipes":"reviewed"}
    if not valid_digest(digest) or scope not in scopes:raise Denied("exact bounded scope required")
    p=ROOT/("owner-policy-draft-"+digest+".json");d=receipt(p,digest)
    if d.get("version")!=3 or d["local_dispatch"]!=scopes[scope]:raise Denied("reviewed activation scope does not match policy")
    if scope=="one-time-public-canary" and d["cap_mcu"]>CAP:raise Denied("not a bounded canary policy")
    for rid in d["recipe_ids"]:load_reviewed_recipe(ROOT/"recipes",rid)
    if scope=="one-time-public-canary" and any(load_reviewed_recipe(ROOT/"recipes",rid)["data_class"]!="public" for rid in d["recipe_ids"]):
        raise Denied("public canary scope cannot authorize private inputs")
    with owner_lock():
        old,_=replacement_policy(replace_policy_sha256,d["account_sha256"],d["window"])
        ledger=existing_ledger(required=old is not None)
        tr=ColabTransport(d,ROOT,SOURCE/"gpu_smoke.py");actual,usage=tr.preflight()
        if actual!=d["account_sha256"] or usage.active_assignments or usage.rate_mcu or usage.balance_mcu<d["cap_mcu"]+10000:
            raise Denied("activation account or balance changed")
        used=retained_budget(ledger,d)
        raw=read_bounded_file(p,8192)
        if sha(raw)!=digest or receipt(p,digest)!=d:raise Denied("reviewed policy changed before activation")
        if ledger is None:
            ledger=Ledger(ROOT/"ledger.sqlite")
            ledger.db.chmod(0o600)
        publish_policy(raw,digest,replace_policy_sha256,d["account_sha256"],d["window"])
    state={"one-time-public-canary":"activated_one_time_canary","one-time-reviewed-jobs":"activated_exact_reviewed_jobs","reviewed-recipes":"activated_reviewed_recipes"}[scope]
    return {"state":state,"policy_sha256":digest,"jobs":d["local_jobs"],
            "expires_at":d["expires_at"],"standing_permission":d["local_dispatch"]=="reviewed",
            "replaced_policy_sha256":replace_policy_sha256,"retained_ledger_mcu":used}
def main(argv=None):
    os.umask(0o077)
    p=argparse.ArgumentParser()
    sub=p.add_subparsers(dest="cmd",required=True)
    a=sub.add_parser("prepare");a.add_argument("--account-sha256",required=True);a.add_argument("--account-evidence-file",type=Path,required=True)
    a=sub.add_parser("prepare-reviewed");a.add_argument("--account-sha256",required=True)
    a.add_argument("--recipe",action="append",required=True);a.add_argument("--runtime",action="append",choices=RUNTIMES,required=True)
    a.add_argument("--cap-mcu",type=int,required=True);a.add_argument("--valid-seconds",type=int,default=7200)
    a.add_argument("--account-evidence-file",type=Path,required=True);a.add_argument("--mode",choices=("canary","reviewed"),default="canary")
    a.add_argument("--replace-policy-sha256")
    a=sub.add_parser("activate");a.add_argument("--policy-sha256",required=True);a.add_argument("--scope",required=True)
    a.add_argument("--replace-policy-sha256")
    args=p.parse_args(argv)
    try:
        if args.cmd=="prepare":result=prepare(args.account_sha256,args.account_evidence_file)
        elif args.cmd=="prepare-reviewed":result=prepare_reviewed(args.account_sha256,args.recipe,args.runtime,args.cap_mcu,args.valid_seconds,args.account_evidence_file,args.mode,args.replace_policy_sha256)
        else:result=activate(args.policy_sha256,args.scope,args.replace_policy_sha256)
    except (Denied,OSError,ValueError) as e:
        print(json.dumps({"state":"blocked","reason":str(e)[:180]}));return 2
    print(json.dumps(result,sort_keys=True,indent=2))
    return 0
if __name__=="__main__":raise SystemExit(main())
