"""Owner-bound Colab status and bounded, reviewed CPU/GPU recipe worker."""
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import os
from pathlib import Path
import re
import sqlite3

GPUS = ("T4","L4","A100","H100","G4")
# The historical policy/API field is named ``gpu``. CPU is an explicit runtime
# value, never a GPU substitution; existing GPU-only v1/v2 policies stay intact.
RUNTIMES = ("CPU", *GPUS)
LEGACY_RESERVES = (("T4",1000),("L4",1000))
def config_reserves(config):
    return tuple(config["gpu_reserves_mcu"].items()) if config["version"] in (2,3) else LEGACY_RESERVES

class Denied(ValueError):
    """A failed admission or verification gate."""

@dataclass(frozen=True)
class Usage:
    balance_mcu: int
    rate_mcu: int
    active_assignments: int

def parse_usage(text: str) -> Usage:
    # Exact output contract from google-colab-cli 0.8.0 consumption.py.
    pattern = (r"Current balance: ([0-9]+\.[0-9]{2}) compute units\n"
               r"Usage rate: ([0-9]+\.[0-9]{2})/hr\n"
               r"Active assignments: ([0-9]+)")
    m = re.fullmatch(pattern, text.strip())
    if not m:
        raise Denied("unrecognized or incomplete Colab usage response")
    return Usage(int(Decimal(m[1])*1000), int(Decimal(m[2])*1000), int(m[3]))

@dataclass(frozen=True)
class Policy:
    account: str
    window: str
    cap_mcu: int
    concurrency: int
    # Only trusted account-bound provider evidence may set this. CLI balance alone
    # does not establish subscription-only consumption or a hard billing ceiling.
    existing_cu_authorized: bool
    verified_at: int
    gpu_reserves: tuple[tuple[str,int],...] | None = None
    recipe_ids: tuple[str,...] = ()
    account_policy_verified: bool = False

    @property
    def allowed_recipes(self):
        smoke=("gpu-smoke",) if any(g in GPUS for g in self.allowed_gpus) else ()
        return (*smoke, *self.recipe_ids)

    def allows_recipe(self,recipe):
        return isinstance(recipe,str) and recipe in self.allowed_recipes

    @property
    def allowed_gpus(self):
        return tuple(g for g,_ in (self.gpu_reserves if self.gpu_reserves is not None else LEGACY_RESERVES))

    def reserve_for(self,gpu):
        return dict(self.gpu_reserves if self.gpu_reserves is not None else LEGACY_RESERVES).get(gpu)

class Ledger:
    """Atomic, account/window-scoped reservations across local worker processes.

    The policy must be supplied by trusted host code, not tool arguments. No
    production evidence issuer or dispatch transport is registered yet.
    """
    def __init__(self, db: Path, *, existing_only=False):
        self.db = db
        self.existing_only = existing_only
        if existing_only:
            # Inspection/recovery must never manufacture a missing ledger or
            # migrate it before establishing exact prior job ownership.
            import stat
            try:
                fd=os.open(db,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                try:
                    st=os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
                        raise Denied("private existing ledger required for recovery")
                finally: os.close(fd)
                with self._connect() as c:
                    columns={r[1] for r in c.execute("PRAGMA table_info(jobs)")}
                if not {"id","account","window","recipe","gpu","amount","state","actual","org_id","result_receipt"}.issubset(columns):
                    raise Denied("existing recovery ledger schema unavailable")
            except (OSError,sqlite3.Error) as e:
                raise Denied("existing recovery ledger unavailable") from e
            return
        with self._connect() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, account TEXT NOT NULL, window TEXT NOT NULL,
                recipe TEXT NOT NULL, gpu TEXT NOT NULL, amount INTEGER NOT NULL,
                state TEXT NOT NULL, actual INTEGER, org_id TEXT NOT NULL DEFAULT '',
                CHECK(amount > 0), CHECK(state IN ('held','running','unknown','settlement_pending','settled','released'))
            )""")
            c.execute("BEGIN IMMEDIATE")
            columns={r[1] for r in c.execute("PRAGMA table_info(jobs)")}
            if "org_id" not in columns:
                c.execute("ALTER TABLE jobs ADD COLUMN org_id TEXT NOT NULL DEFAULT ''")
            if "result_receipt" not in columns:
                c.execute("ALTER TABLE jobs ADD COLUMN result_receipt TEXT")

    @contextmanager
    def _connect(self):
        c = (sqlite3.connect(self.db.as_uri()+"?mode=rw",uri=True,timeout=10)
             if self.existing_only else sqlite3.connect(self.db, timeout=10))
        try:
            with c:
                yield c
        finally:
            c.close()

    def reserve(self, policy: Policy, job_id: str, recipe: str, gpu: str,
                amount: int, now: int, org_id: str = ""):
        if not policy.existing_cu_authorized or not 0 <= now-policy.verified_at <= 300:
            raise Denied("fresh existing-CU authorization unavailable")
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id)
            or not policy.allows_recipe(recipe) or gpu not in policy.allowed_gpus
            or (policy.gpu_reserves is not None and amount != policy.reserve_for(gpu))
            or type(amount) is not int or amount <= 0
            or type(policy.cap_mcu) is not int or policy.cap_mcu <= 0
            or type(policy.concurrency) is not int or not 1 <= policy.concurrency <= 2):
            raise Denied("request or trusted policy outside smoke-test allowlist")
        identity=(job_id,policy.account,policy.window,recipe,gpu,amount,org_id)
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            old=c.execute("SELECT id,account,window,recipe,gpu,amount,org_id,state FROM jobs WHERE id=?",(job_id,)).fetchone()
            if old:
                if tuple(old[:7]) != identity:
                    raise Denied("job identity changed")
                return {"id":job_id,"state":old[7],"amount_mcu":amount}
            held, active=c.execute("""SELECT COALESCE(SUM(CASE
                WHEN state IN ('held','running','unknown','settlement_pending') THEN amount
                WHEN state='settled' THEN actual ELSE 0 END),0),
                COALESCE(SUM(CASE WHEN state IN ('held','running','unknown') THEN 1 ELSE 0 END),0)
                FROM jobs WHERE account=? AND window=?""",(policy.account,policy.window)).fetchone()
            (all_active,)=c.execute("SELECT COUNT(*) FROM jobs WHERE account=? AND state IN ('held','running','unknown')",(policy.account,)).fetchone()
            unknown=c.execute("SELECT 1 FROM jobs WHERE account=? AND state='unknown' LIMIT 1",(policy.account,)).fetchone()
            (carry,)=c.execute("SELECT COALESCE(SUM(amount),0) FROM jobs WHERE account=? AND window<>? AND state='settlement_pending'",(policy.account,policy.window)).fetchone()
            if unknown or all_active >= policy.concurrency or held+carry+amount > policy.cap_mcu:
                raise Denied("pool exhausted, concurrency limit, or unresolved effect")
            c.execute("INSERT INTO jobs (id,account,window,recipe,gpu,amount,org_id,state,actual) VALUES (?,?,?,?,?,?,?,'held',NULL)",identity)
        return {"id":job_id,"state":"held","amount_mcu":amount}

    def get(self, job_id: str):
        with self._connect() as c:
            row=c.execute("SELECT id,account,window,recipe,gpu,amount,org_id,state,result_receipt FROM jobs WHERE id=?",(job_id,)).fetchone()
        if row is None:
            return None
        data=dict(zip(("id","account","window","recipe","gpu","amount_mcu","org_id","state","result_receipt"),row))
        return data

    def claim(self, job_id: str, policy: Policy, now: int):
        if not policy.existing_cu_authorized or not 0 <= now-policy.verified_at <= 300:
            raise Denied("fresh existing-CU authorization unavailable")
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row=c.execute("SELECT account,window,state,amount,recipe,gpu FROM jobs WHERE id=?",(job_id,)).fetchone()
            if (not row or row[:3] != (policy.account,policy.window,"held") or row[3]>policy.cap_mcu
                    or not policy.allows_recipe(row[4]) or row[5] not in policy.allowed_gpus
                    or (policy.gpu_reserves is not None and row[3]!=policy.reserve_for(row[5]))):
                raise Denied("job already claimed, or policy identity changed")
            (total,)=c.execute("""SELECT COALESCE(SUM(CASE
                WHEN state IN ('held','running','unknown','settlement_pending') THEN amount
                WHEN state='settled' THEN actual ELSE 0 END),0)
                FROM jobs WHERE account=? AND window=?""",(policy.account,policy.window)).fetchone()
            (carry,)=c.execute("SELECT COALESCE(SUM(amount),0) FROM jobs WHERE account=? AND window<>? AND state='settlement_pending'",(policy.account,policy.window)).fetchone()
            if total+carry>policy.cap_mcu:
                raise Denied("updated cap is below existing reservations")
            if c.execute("SELECT 1 FROM jobs WHERE account=? AND state='unknown' LIMIT 1",(policy.account,)).fetchone():
                raise Denied("unresolved provider effect")
            changed=c.execute("UPDATE jobs SET state='running' WHERE id=? AND state='held'",(job_id,)).rowcount
            if changed!=1:
                raise Denied("duplicate claim")
        return {"id":job_id,"state":"running"}

    def finish(self, job_id: str, state: str, actual: int|None=None, receipt=None):
        # Trusted execution/cleanup verifier only. Unknown effects require
        # a separately reviewed reconciliation flow; never release on timeout.
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            old=c.execute("SELECT state,amount FROM jobs WHERE id=?",(job_id,)).fetchone()
            if not old or old[0] not in ("held","running","settlement_pending"):
                raise Denied("job missing or not eligible for automatic settlement")
            if state=="unknown" and old[0] in ("held","running") and actual is None:
                pass
            elif state=="settlement_pending" and old[0]=="running" and actual is None:
                pass
            elif state=="settled" and type(actual) is int and 0 <= actual <= old[1]:
                pass
            elif state=="released" and old[0]=="held" and type(actual) is int and actual==0:
                pass
            else:
                raise Denied("unverified or invalid settlement")
            if receipt is not None:
                import json
                raw=json.dumps(receipt,sort_keys=True,separators=(",",":"),allow_nan=False)
                if len(raw)>16384 or receipt.get("id")!=job_id or receipt.get("state")!=state:
                    raise Denied("invalid execution receipt")
                c.execute("UPDATE jobs SET state=?,actual=?,result_receipt=? WHERE id=?",(state,actual,raw,job_id))
            else:
                c.execute("UPDATE jobs SET state=?,actual=? WHERE id=?",(state,actual,job_id))

    def snapshot(self, account: str, org_id: str | None = None):
        with self._connect() as c:
            counts=dict(c.execute("SELECT state,COUNT(*) FROM jobs WHERE account=? GROUP BY state",(account,)).fetchall())
            (reserved,)=c.execute("SELECT COALESCE(SUM(amount),0) FROM jobs WHERE account=? AND state IN ('held','running','unknown','settlement_pending')",(account,)).fetchone()
            recent=c.execute("SELECT id,gpu,state,amount FROM jobs WHERE account=? AND org_id=? ORDER BY rowid DESC LIMIT 12",(account,org_id)).fetchall() if org_id else []
        return {"reserved_mcu":reserved,"active_jobs":sum(counts.get(x,0) for x in ("held","running","unknown")),
                "settlement_pending_jobs":counts.get("settlement_pending",0),"unknown_jobs":counts.get("unknown",0),
                "jobs":[dict(zip(("id","gpu","state","reserved_mcu"),row)) for row in recent]}

    def reconcile_no_active(self,job_id: str,account: str):
        import json
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row=c.execute("SELECT state,result_receipt FROM jobs WHERE id=? AND account=? AND state IN ('running','unknown')",(job_id,account)).fetchone()
            if row is None:
                raise Denied("exact unresolved job required")
            if row[1] is None:
                receipt={"id":job_id,"result_verified":False,
                         "failure":"result_unverified_before_reconciliation"}
            else:
                try: receipt=json.loads(row[1])
                except (ValueError,TypeError) as e: raise Denied("stored recovery receipt invalid") from e
                if (not isinstance(receipt,dict) or receipt.get("id")!=job_id
                        or receipt.get("state")!=row[0] or type(receipt.get("result_verified")) is not bool):
                    raise Denied("stored recovery receipt identity invalid")
            # Cleanup establishes no computational success and does not settle
            # unmeasured consumption. Preserve the original result and failure.
            receipt.update(state="settlement_pending",cleanup_verified=True)
            raw=json.dumps(receipt,sort_keys=True,separators=(",",":"),allow_nan=False)
            if len(raw)>16384: raise Denied("stored recovery receipt oversized")
            count=c.execute("UPDATE jobs SET state='settlement_pending',result_receipt=? WHERE id=? AND account=? AND state IN ('running','unknown')",(raw,job_id,account)).rowcount
            if count!=1:
                raise Denied("exact unresolved job required")
        return receipt

    def totals(self, account: str, window: str):
        with self._connect() as c:
            (held,)=c.execute("""SELECT COALESCE(SUM(CASE WHEN state IN ('held','running','unknown','settlement_pending') THEN amount
                WHEN state='settled' THEN actual ELSE 0 END),0)
                FROM jobs WHERE account=? AND window=?""",(account,window)).fetchone()
        return {"held_mcu":held}

def owned_stop_targets(owned: set[str], observed: set[str]) -> list[str]:
    """No guessing from session prefixes; use exact persisted ownership."""
    return sorted(n for n in owned & observed if re.fullmatch(r"[A-Za-z0-9_-]{1,100}",n))

def recovery_action(effect: str, previous_retries: int) -> str:
    if effect=="unknown":
        return "reconcile"
    if effect=="allocated":
        return "cleanup"
    if effect=="before_allocation" and previous_retries==0:
        return "retry"
    return "stop"

def artifact_receipt(root: Path, name: str, expected_sha256: str, expected_size: int):
    """Verify a flat, bounded artifact in a private owner-controlled directory."""
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",name)
        or not re.fullmatch(r"[a-f0-9]{64}",expected_sha256)
        or type(expected_size) is not int or not 0 <= expected_size <= 100*1024*1024):
        raise Denied("invalid artifact manifest")
    import stat
    fd=None
    rootfd=None
    try:
        rootfd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=rootfd)
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size!=expected_size:
            raise Denied("artifact not regular or wrong size")
        h=hashlib.sha256()
        size=0
        while chunk:=os.read(fd,65536):
            size+=len(chunk)
            if size>expected_size:
                raise Denied("artifact exceeded declared size")
            h.update(chunk)
        after=os.fstat(fd)
        if (size!=expected_size or h.hexdigest()!=expected_sha256
            or (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino)):
            raise Denied("artifact digest, size or identity mismatch")
        return {"name":name,"sha256":h.hexdigest(),"bytes":size}
    except OSError as e:
        raise Denied("artifact inaccessible or unsafe") from e
    finally:
        if fd is not None: os.close(fd)
        if rootfd is not None: os.close(rootfd)

@dataclass(frozen=True)
class RunOutcome:
    exit_code: int
    stdout: str

GPU_NAMES = {
        "T4":{"Tesla T4","NVIDIA T4"},
        "L4":{"NVIDIA L4","Tesla L4"},
        "A100":{"NVIDIA A100-SXM4-40GB","NVIDIA A100-SXM4-80GB","NVIDIA A100 80GB PCIe","NVIDIA A100-PCIE-40GB","NVIDIA A100-PCIE-80GB"},
        "H100":{"NVIDIA H100 80GB HBM3","NVIDIA H100 PCIe","NVIDIA H100 SXM5 80GB","NVIDIA H100 NVL"},
        "G4":{"NVIDIA RTX PRO 6000 Blackwell Server Edition","NVIDIA RTX PRO 6000 Blackwell"},
}

# Keep the CPU probe independent of torch/CUDA and report observations, rather
# than claiming model acceleration. Both the pre-upload probe and final receipt
# use this fixed code. Device absence is reported separately from CUDA use.
CPU_PROBE_SOURCE = (
    "import json,os,platform,re\nfrom pathlib import Path\n"
    "_gpu_devices=[p.name for p in Path('/dev').glob('nvidia[0-9]*') if re.fullmatch(r'nvidia[0-9]+',p.name)]\n"
    "cpu_runtime={'kind':'CPU','system':platform.system(),'machine':platform.machine(),"
    "'cpu_count':os.cpu_count(),'memory_bytes':os.sysconf('SC_PAGE_SIZE')*os.sysconf('SC_PHYS_PAGES'),"
    "'cuda_used':False,'gpu_device_count':len(_gpu_devices)}\n"
    "assert cpu_runtime['system']=='Linux' and cpu_runtime['gpu_device_count']==0\n"
    "assert type(cpu_runtime['cpu_count']) is int and 0<cpu_runtime['cpu_count']<=65536\n"
    "assert type(cpu_runtime['memory_bytes']) is int and 0<cpu_runtime['memory_bytes']<=2**60\n"
)

def verify_cpu_runtime(value):
    if (not isinstance(value,dict)
            or set(value)!={"kind","system","machine","cpu_count","memory_bytes","cuda_used","gpu_device_count"}
            or value["kind"]!="CPU" or value["system"]!="Linux"
            or not isinstance(value["machine"],str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",value["machine"])
            or type(value["cpu_count"]) is not int or not 0<value["cpu_count"]<=65536
            or type(value["memory_bytes"]) is not int or not 0<value["memory_bytes"]<=2**60
            or value["cuda_used"] is not False
            or type(value["gpu_device_count"]) is not int or value["gpu_device_count"]!=0):
        raise Denied("CPU runtime evidence is missing or inconsistent")
    return value

def verify_gpu_output(text: str, gpu: str):
    import json, math
    if len(text)>65536 or gpu not in GPUS:
        raise Denied("oversized receipt or unsupported hardware")
    payloads=[line[len("AC_GPU_RECEIPT="):] for line in text.splitlines() if line.startswith("AC_GPU_RECEIPT=")]
    hashes=[line[len("AC_GPU_SHA256="):] for line in text.splitlines() if line.startswith("AC_GPU_SHA256=")]
    if len(payloads)!=1 or len(hashes)!=1 or hashlib.sha256(payloads[0].encode()).hexdigest()!=hashes[0]:
        raise Denied("missing, duplicate or tampered GPU receipt")
    try:
        data=json.loads(payloads[0])
    except ValueError as e:
        raise Denied("invalid GPU receipt JSON") from e
    expected=GPU_NAMES[gpu]
    if (not isinstance(data,dict) or set(data)!={"gpu","cuda","count","sum_squares"}
        or not isinstance(data["gpu"],str) or data["gpu"] not in expected
        or data["cuda"] is not True or type(data["count"]) is not int or data["count"]!=1024
        or type(data["sum_squares"]) not in (int,float) or not math.isfinite(data["sum_squares"])
        or abs(data["sum_squares"]-357389824)>=128):
        raise Denied("CUDA result or hardware mismatch")
    return data

class SmokeExecutor:
    """Bounded worker core. Only trusted host callers may construct it.

    Transport owns exactly one immutable session identity; no MCP execution
    tool is exported until the account-policy issuer and native job binding
    are implemented. The 1 CU reserve is conservative, not a provider cap.
    """
    def __init__(self,ledger: Ledger,transport,artifact_root: Path):
        self.ledger=ledger
        self.transport=transport
        self.artifact_root=artifact_root

    def submit(self,policy: Policy,job_id: str,gpu: str,now: int,org_id: str = "",recipe: str = "gpu-smoke"):
        import json
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",job_id) or gpu not in policy.allowed_gpus or not policy.allows_recipe(recipe):
            raise Denied("unsupported job identity or GPU")
        if gpu=="CPU" and recipe=="gpu-smoke":
            raise Denied("CPU execution requires an explicitly reviewed recipe")
        reserve=policy.reserve_for(gpu)
        if type(reserve) is not int or not 0<reserve<=policy.cap_mcu:
            raise Denied("invalid trusted per-GPU reserve")
        if policy.existing_cu_authorized is not True or not 0<=now-policy.verified_at<=300:
            raise Denied("trusted existing-CU authorization unavailable")
        if policy.concurrency!=1:
            raise Denied("smoke execution requires exclusive account access")
        # Never accept agent-chosen budget, file, command, or URL.
        old=self.ledger.get(job_id)
        if old is not None:
            if (old["account"],old["window"],old["gpu"],old["org_id"],old["recipe"])!=(policy.account,policy.window,gpu,org_id,recipe):
                raise Denied("job identity changed")
            receipt={"id":job_id,"state":old["state"],"result_verified":False,
                     "cleanup_verified":old["state"] in ("settlement_pending","settled"),"replayed":True}
            try:
                if old.get("result_receipt"):
                    saved=json.loads(old["result_receipt"])
                    if saved.get("id")==job_id:
                        receipt.update(saved,state=old["state"],replayed=True)
                        if receipt.get("result_verified"):
                            a=receipt["artifact"]
                            if a["name"]!=job_id+".json": raise Denied("stored artifact identity mismatch")
                            artifact_receipt(self.artifact_root,a["name"],a["sha256"],a["bytes"])
                            if recipe!="gpu-smoke":
                                payload=json.loads(read_bounded_file(self.artifact_root/a["name"],a["bytes"]))
                                outdir=self.artifact_root/(job_id+"-outputs");private_dir(outdir)
                                for x in payload["outputs"]:
                                    artifact_receipt(outdir,x["name"],x["sha256"],x["bytes"])
            except Exception:
                receipt["result_verified"]=False
                receipt["failure"]="stored_artifact_verification_failed"
            return receipt
        manifest=None
        if recipe!="gpu-smoke":
            if not policy.account_policy_verified:
                raise Denied("reviewed recipes require account-bound v3 policy")
            manifest=load_reviewed_recipe(self.transport.recipe_catalog,recipe)
            if gpu not in manifest["gpus"]:
                raise Denied("recipe GPU is not approved")
        account,usage=self.transport.preflight()
        if account!=policy.account or usage.active_assignments!=0 or usage.rate_mcu!=0 or usage.balance_mcu<10000+reserve+self.ledger.snapshot(policy.account)["reserved_mcu"]:
            raise Denied("account, idle assignment or CU reserve verification failed")
        self.ledger.reserve(policy,job_id,recipe,gpu,reserve,now,org_id)
        self.ledger.claim(job_id,policy,now)
        session="ac-smoke-"+hashlib.sha256((policy.account+":"+job_id).encode()).hexdigest()[:24]
        # An interrupted worker leaves a durable running claim; it never
        # automatically replays. A later owner reconciliation is mandatory.
        result=None
        cleaned=False
        failure="provider_execution_failed"
        try:
            outcome=(self.transport.run(session,gpu) if manifest is None else
                     self.transport.run_recipe(session,gpu,recipe,job_id,manifest,self.artifact_root))
            if outcome.exit_code==0:
                verified=(verify_gpu_output(outcome.stdout,gpu) if manifest is None else
                          verify_recipe_output(outcome.stdout,gpu,recipe,manifest))
                raw=json.dumps(verified,sort_keys=True,separators=(",",":")).encode()
                rootfd=os.open(self.artifact_root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                try:
                    name=job_id+".json"
                    import uuid
                    pending=".pending-"+uuid.uuid4().hex
                    fd=os.open(pending,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=rootfd)
                    try:
                        with os.fdopen(fd,"wb") as fp:
                            fp.write(raw)
                            fp.flush()
                            os.fsync(fp.fileno())
                        # Publish without replacing an existing artifact. A crash
                        # leaves an explicitly unpromoted temporary file.
                        os.link(pending,name,src_dir_fd=rootfd,dst_dir_fd=rootfd,follow_symlinks=False)
                        os.fsync(rootfd)
                    finally:
                        os.unlink(pending,dir_fd=rootfd)
                finally:
                    os.close(rootfd)
                artifact=artifact_receipt(self.artifact_root,name,hashlib.sha256(raw).hexdigest(),len(raw))
                result=verified
        except Denied as e:
            result=None
            failure=str(e)[:180]
        except Exception:
            result=None
            failure="execution_or_transport_error"
        finally:
            try:
                cleaned=self.transport.cleanup(session) is True
            except Exception:
                cleaned=False
            state="settlement_pending" if cleaned else "unknown"
            receipt={"id":job_id,"state":state,"cleanup_verified":cleaned,"result_verified":result is not None}
            if result is not None:
                receipt["artifact"]=artifact
            else:
                receipt["failure"]=failure
            self.ledger.finish(job_id,state,receipt=receipt)
        return receipt

def private_dir(path: Path):
    import stat
    st=path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or path.resolve()!=path:
        raise Denied("owner-private canonical state directory required")

MAX_TRANSFER_BYTES=100*1024*1024
MAX_CODE_BYTES=512*1024

def valid_recipe_id(value):
    return isinstance(value,str) and re.fullmatch(r"recipe-[a-f0-9]{64}",value) is not None

def valid_flat_name(value):
    return isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}",value) is not None

def valid_digest(value):
    return isinstance(value,str) and re.fullmatch(r"[a-f0-9]{64}",value) is not None

def read_bounded_file(path, limit):
    import stat
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_size>limit:
                raise Denied("unsafe reviewed file")
            raw=f.read(limit+1)
            after=os.fstat(f.fileno())
            if len(raw)>limit or (st.st_size,st.st_ino,st.st_mtime_ns)!=(after.st_size,after.st_ino,after.st_mtime_ns):
                raise Denied("reviewed file changed during read")
            return raw
    except OSError as e:
        raise Denied("reviewed file unavailable") from e

def manifest_file(meta, maximum):
    return (isinstance(meta,dict) and set(meta)=={"bytes","sha256"}
            and type(meta["bytes"]) is int and 0<=meta["bytes"]<=maximum and valid_digest(meta["sha256"]))

def load_reviewed_recipe(catalog,recipe):
    import json
    if not valid_recipe_id(recipe): raise Denied("invalid recipe identity")
    try:
        catalog=Path(catalog);private_dir(catalog)
        root=catalog/recipe;private_dir(root)
        raw=read_bounded_file(root/"manifest.json",16384)
        if hashlib.sha256(raw).hexdigest()!=recipe[7:]: raise Denied("recipe manifest hash mismatch")
        def unique(pairs):
            d={}
            for k,v in pairs:
                if k in d: raise Denied("duplicate manifest key")
                d[k]=v
            return d
        d=json.loads(raw,object_pairs_hook=unique)
        if (not isinstance(d,dict) or set(d)!={"version","data_class","consent_ref","script","inputs","outputs","gpus","wall_seconds"}
                or type(d["version"]) is not int or d["version"]!=1
                or d["data_class"] not in ("public","approved")
                or (d["data_class"]=="public" and d["consent_ref"] is not None)
                or (d["data_class"]=="approved" and not valid_digest(d["consent_ref"]))
                or not manifest_file(d["script"],MAX_CODE_BYTES) or d["script"]["bytes"]==0
                or type(d["wall_seconds"]) is not int or not 30<=d["wall_seconds"]<=600
                or not isinstance(d["gpus"],list) or not d["gpus"]
                or any(g not in RUNTIMES for g in d["gpus"]) or len(set(d["gpus"]))!=len(d["gpus"])):
            raise Denied("invalid reviewed recipe contract")
        for field in ("inputs","outputs"):
            if not isinstance(d[field],list) or len(d[field])>16: raise Denied("invalid file manifest")
        if not d["outputs"]: raise Denied("verified output contract required")
        inputs=d["inputs"];outputs=d["outputs"]
        if any(not isinstance(x,dict) or set(x)!={"name","bytes","sha256"} or not valid_flat_name(x["name"])
               or not manifest_file({"bytes":x["bytes"],"sha256":x["sha256"]},MAX_TRANSFER_BYTES) for x in inputs):
            raise Denied("invalid reviewed input")
        if any(not isinstance(x,dict) or set(x)!={"name","max_bytes"} or not valid_flat_name(x["name"])
               or type(x["max_bytes"]) is not int or not 0<x["max_bytes"]<=MAX_TRANSFER_BYTES for x in outputs):
            raise Denied("invalid reviewed output")
        if (len({x["name"] for x in inputs})!=len(inputs) or len({x["name"] for x in outputs})!=len(outputs)
                or sum(x["bytes"] for x in inputs)>MAX_TRANSFER_BYTES
                or sum(x["max_bytes"] for x in outputs)>MAX_TRANSFER_BYTES):
            raise Denied("duplicate or oversized manifest")
        return d
    except (OSError,TypeError,ValueError) as e:
        if isinstance(e,Denied): raise
        raise Denied("reviewed recipe unavailable") from e

def stage_reviewed_recipe(catalog,recipe,manifest,stage):
    if load_reviewed_recipe(catalog,recipe)!=manifest: raise Denied("recipe changed")
    root=Path(catalog)/recipe;stage=Path(stage);private_dir(stage)
    def pin(source,dest,meta):
        raw=read_bounded_file(source,meta["bytes"])
        if len(raw)!=meta["bytes"] or hashlib.sha256(raw).hexdigest()!=meta["sha256"]:
            raise Denied("reviewed input or code hash mismatch")
        fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"wb") as f: f.write(raw)
    pin(root/"job.py",stage/"job.py",manifest["script"])
    (stage/"inputs").mkdir(mode=0o700)
    if manifest["inputs"]:
        private_dir(root/"inputs")
        for item in manifest["inputs"]:
            pin(root/"inputs"/item["name"],stage/"inputs"/item["name"],item)

def verify_recipe_output(text,gpu,recipe,manifest):
    import json
    if len(text)>65536 or gpu not in RUNTIMES: raise Denied("oversized or invalid receipt")
    rows=[s[11:] for s in text.splitlines() if s.startswith("JCC_RESULT=")]
    hashes=[s[11:] for s in text.splitlines() if s.startswith("JCC_SHA256=")]
    if len(rows)!=1 or len(hashes)!=1 or hashlib.sha256(rows[0].encode()).hexdigest()!=hashes[0]:
        raise Denied("missing or tampered recipe receipt")
    try: d=json.loads(rows[0])
    except ValueError as e: raise Denied("invalid recipe receipt JSON") from e
    expected={x["name"]:x["max_bytes"] for x in manifest["outputs"]}
    keys={"gpu","recipe","outputs"}|({"runtime"} if gpu=="CPU" else set())
    names={"CPU"} if gpu=="CPU" else GPU_NAMES[gpu]
    if (not isinstance(d,dict) or set(d)!=keys or not isinstance(d["gpu"],str) or d["gpu"] not in names
            or d["recipe"]!=recipe or not isinstance(d["outputs"],list) or len(d["outputs"])!=len(expected)):
        raise Denied("recipe receipt identity mismatch")
    if gpu=="CPU": verify_cpu_runtime(d["runtime"])
    names=[]
    for x in d["outputs"]:
        if (not isinstance(x,dict) or set(x)!={"name","bytes","sha256"} or not valid_flat_name(x["name"])
                or x["name"] not in expected or type(x["bytes"]) is not int or not 0<=x["bytes"]<=expected[x["name"]]
                or not valid_digest(x["sha256"])):
            raise Denied("invalid output receipt")
        names.append(x["name"])
    if len(set(names))!=len(names) or set(names)!=set(expected): raise Denied("missing or duplicate output")
    return d

def load_owner_policy(path: Path,now: int, *, recovery_only=False):
    import json,stat
    if type(recovery_only) is not bool: raise Denied("invalid policy inspection mode")
    try:
        private_dir(path.parent)
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as fp:
            st=os.fstat(fp.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_size>8192:
                raise Denied("private owner policy required")
            def unique_pairs(pairs):
                data={}
                for key,value in pairs:
                    if key in data: raise Denied("duplicate policy key")
                    data[key]=value
                return data
            d=json.load(fp,object_pairs_hook=unique_pairs)
        keys={"version","billing_mode","account_sha256","window","cap_mcu","expires_at","cli_sha256","recipe_sha256","artifact_root"}
        if (not isinstance(d,dict) or type(d.get("version")) is not int or d["version"] not in (1,2,3)
                or set(d)!=(keys if d["version"]==1 else keys|{"gpu_reserves_mcu"} if d["version"]==2
                            else keys|{"gpu_reserves_mcu","recipe_ids","local_dispatch","local_jobs","account_evidence"})
                or d["billing_mode"]!="existing_cu_only"):
            raise Denied("invalid policy contract")
        if not all(isinstance(d[x],str) and re.fullmatch(r"[a-f0-9]{64}",d[x]) for x in ("account_sha256","cli_sha256","recipe_sha256")):
            raise Denied("invalid identity pins")
        if not isinstance(d["window"],str) or not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])",d["window"]):
            raise Denied("invalid budget window")
        if type(d["cap_mcu"]) is not int or not 1000<=d["cap_mcu"]<=100000:
            raise Denied("invalid owner CU ceiling")
        if d["version"] in (2,3):
            reserves=d["gpu_reserves_mcu"]
            permitted=RUNTIMES if d["version"]==3 else GPUS
            if (not isinstance(reserves,dict) or not reserves or any(g not in permitted for g in reserves)
                    or any(type(n) is not int or not 1000<=n<=d["cap_mcu"] for n in reserves.values())):
                raise Denied("invalid reviewed per-GPU reserve")
        if d["version"]==3:
            ids=d["recipe_ids"]
            evidence=d["account_evidence"]
            if (not isinstance(ids,list) or len(ids)>64 or any(not valid_recipe_id(x) for x in ids)
                    or len(set(ids))!=len(ids) or d["local_dispatch"] not in ("off","canary","reviewed")
                    or not isinstance(evidence,dict)
                    or set(evidence)!={"kind","plan","observed_at","no_new_purchases"}
                    or evidence["kind"]!="paid_plan_receipt"
                    or evidence["plan"] not in ("Google AI Ultra","Google AI Ultra (20 TB)")
                    or type(evidence["observed_at"]) is not int
                    or not 0<=evidence["observed_at"]<=now
                    or (not recovery_only and now-evidence["observed_at"]>30*86400)
                    or evidence["no_new_purchases"] is not True):
                raise Denied("invalid reviewed account or recipe policy")
            jobs=d["local_jobs"]
            if (not isinstance(jobs,list) or len(jobs)>64
                    or (d["local_dispatch"]=="canary")!=bool(jobs)):
                raise Denied("invalid local execution scope")
            if any(not isinstance(j,dict) or set(j)!={"id","gpu","recipe"}
                   or not valid_digest(j["id"]) or j["gpu"] not in reserves
                   or (j["recipe"]!="gpu-smoke" and j["recipe"] not in ids) for j in jobs):
                raise Denied("invalid exact local job identity")
            if len({j["id"] for j in jobs})!=len(jobs):
                raise Denied("duplicate exact local job identity")
        if (type(d["expires_at"]) is not int or not 0<d["expires_at"]<=now+30*86400
                or (not recovery_only and d["expires_at"]<=now)):
            raise Denied("expired or excessive policy validity")
        if not isinstance(d["artifact_root"],str) or not Path(d["artifact_root"]).is_absolute():
            raise Denied("private artifact root required")
        private_dir(Path(d["artifact_root"]))
        return d
    except (OSError,ValueError,TypeError) as e:
        if isinstance(e,Denied): raise
        raise Denied("owner policy unavailable") from e

class ColabTransport:
    """Fixed CLI operations, with digest-pinned recipe uploads only.

    Never purchases credits, authenticates a new account, mounts Drive, or
    accepts caller-supplied shell commands or transfer paths.
    """
    def __init__(self,config: dict,root: Path,recipe: Path):
        self.config=config
        self.root=root
        private_dir(root)
        self.recipe=recipe.resolve(strict=True)
        self.recipe_catalog=root/"recipes"
        self.cli=(Path.home()/".local/bin/colab").resolve(strict=True)
        self.sessions=root/"sessions"
        self.sessions.mkdir(mode=0o700,exist_ok=True)
        private_dir(self.sessions)

    def _pins(self):
        for p,digest in ((self.cli,self.config["cli_sha256"]),(self.recipe,self.config["recipe_sha256"])):
            if not p.is_file() or p.resolve()!=p or hashlib.sha256(p.read_bytes()).hexdigest()!=digest:
                raise Denied("CLI or fixed public recipe identity changed")

    def _call(self,args,timeout=8):
        import subprocess
        self._pins()
        env={"HOME":str(Path.home()),"PATH":"/usr/bin:/bin:/opt/homebrew/bin","LANG":"C","LC_ALL":"C"}
        for k in ("USER","LOGNAME","TMPDIR"):
            if k in os.environ: env[k]=os.environ[k]
        # Only internal methods construct argv. No user paths, code, flags or env.
        r=subprocess.run([str(self.cli),*args],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                         text=True,timeout=timeout,cwd="/",env=env)
        if len(r.stdout)>65536 or len(r.stderr)>65536:
            raise Denied("oversized provider response")
        return r

    def identity(self):
        r=self._call(["whoami"])
        if r.returncode!=0: raise Denied("Google identity unavailable")
        emails=re.findall(r"^Email:\s+([^\s<>@]+@[^\s<>@]+)\s*$",r.stdout,re.M)
        if len(emails)!=1 or "https://www.googleapis.com/auth/colaboratory" not in r.stdout:
            raise Denied("Google account or Colab scope unavailable")
        return hashlib.sha256(emails[0].strip().lower().encode()).hexdigest()

    def preflight(self):
        if self._call(["version"]).stdout.strip()!="Version: 0.8.0":
            raise Denied("reviewed CLI version changed")
        account=self.identity()
        r=self._call(["usage"])
        if r.returncode!=0: raise Denied("CU balance unavailable")
        return account,parse_usage(r.stdout)

    def _session_file(self,name):
        if not re.fullmatch(r"ac-smoke-[a-f0-9]{24}",name): raise Denied("invalid session identity")
        path=self.sessions/(name+".json")
        if path.is_symlink(): raise Denied("unsafe session state")
        if path.exists():
            import stat
            st=path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
                raise Denied("unsafe session state permissions")
        return path

    def run(self,name,gpu):
        if gpu not in GPUS: raise Denied("fixed GPU smoke requires an approved GPU")
        reserve=dict(config_reserves(self.config)).get(gpu)
        if type(reserve) is not int or reserve<=0: raise Denied("unsupported accelerator")
        account,usage=self.preflight()
        if account!=self.config["account_sha256"] or usage.active_assignments or usage.rate_mcu or usage.balance_mcu<10000+reserve:
            raise Denied("account, balance or idle session changed")
        cfg=self._session_file(name)
        if cfg.exists(): raise Denied("session state already exists; never replay")
        # umask covers the SDK's token-bearing local session state.
        r=self._call(["--config",str(cfg),"run","--gpu",gpu,"-s",name,"--timeout","20",str(self.recipe)],timeout=48)
        return RunOutcome(r.returncode,r.stdout)

    def run_recipe(self,name,gpu,recipe,job_id,manifest,artifact_root):
        """One exact reviewed bundle, one existing account/ledger, no unreviewed paths.

        All inputs are copied from their reviewed digests before allocation.
        No inputs are transferred until the actual allocated runtime is verified.
        The caller owns the durable claim and always performs exact cleanup.
        """
        import tempfile,time,json
        if (not valid_recipe_id(recipe) or gpu not in RUNTIMES or gpu not in manifest["gpus"]
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",job_id)):
            raise Denied("invalid reviewed execution identity")
        reserve=dict(config_reserves(self.config)).get(gpu)
        if type(reserve) is not int or reserve<=0: raise Denied("unsupported accelerator")
        private_dir(Path(artifact_root))
        destination=Path(artifact_root)/(job_id+"-outputs")
        if os.path.lexists(destination): raise Denied("output identity already exists")
        cfg=self._session_file(name)
        if cfg.exists(): raise Denied("session state already exists; never replay")
        with tempfile.TemporaryDirectory(prefix="reviewed-stage-",dir=self.root) as staging, \
             tempfile.TemporaryDirectory(prefix=".reviewed-outputs-",dir=artifact_root) as output_tmp:
            stage=Path(staging);out=Path(output_tmp)
            stage_reviewed_recipe(self.recipe_catalog,recipe,manifest,stage)
            # The reviewed bytes are now isolated locally. Any failed preflight
            # still stays fenced by the caller's original durable claim.
            account,usage=self.preflight()
            if (account!=self.config["account_sha256"] or usage.active_assignments
                    or usage.rate_mcu or usage.balance_mcu<10000+reserve):
                raise Denied("account, balance or idle session changed")
            deadline=time.monotonic()+manifest["wall_seconds"]
            def call(args,limit=None):
                left=deadline-time.monotonic()
                if left<1: raise Denied("reviewed job wall-clock limit exceeded")
                timeout=min(left,limit) if limit is not None else left
                r=self._call(["--config",str(cfg),*args],timeout=timeout)
                if r.returncode!=0:
                    # Never return raw provider output (it can contain URLs or auth details).
                    detail=(r.stdout+" "+r.stderr).lower()
                    if "authorization" in detail or "unauthorized" in detail:
                        raise Denied("provider_authorization_required")
                    if args[0]=="new" and ("quota" in detail or "not available" in detail or "unavailable" in detail or "resource exhausted" in detail):
                        raise Denied("requested_accelerator_unavailable_or_quota")
                    if args[0]=="new": raise Denied("provider_rejected_or_failed_allocation")
                    raise Denied("provider_operation_failed:"+args[0])
                return r
            def check_identity():
                if self.identity()!=self.config["account_sha256"]:
                    raise Denied("account changed during reviewed execution")
            boot=stage/"bootstrap.py"
            runtime_probe=(CPU_PROBE_SOURCE+"print('JCC_CPU='+json.dumps(cpu_runtime,sort_keys=True,separators=(',',':')),flush=True)\n"
                           if gpu=="CPU" else
                           "from pathlib import Path\nimport torch\n"
                           "assert torch.cuda.is_available()\n"
                           "print('JCC_GPU='+torch.cuda.get_device_name(0), flush=True)\n")
            boot.write_text(runtime_probe+
                "Path('/content/jcc_inputs').mkdir(exist_ok=False)\n"
                "Path('/content/jcc_outputs').mkdir(exist_ok=False)\n")
            allocation=["new","-s",name] if gpu=="CPU" else ["new","--gpu",gpu,"-s",name]
            call(allocation,60)
            check_identity()
            result=call(["exec","-s",name,"-f",str(boot),"--timeout","20"],30)
            if gpu=="CPU":
                actual=[x[8:] for x in result.stdout.splitlines() if x.startswith("JCC_CPU=")]
                if len(actual)!=1: raise Denied("missing CPU runtime evidence")
                try: verify_cpu_runtime(json.loads(actual[0]))
                except ValueError as e: raise Denied("allocated CPU runtime differs from reviewed request") from e
            else:
                actual=[x[8:] for x in result.stdout.splitlines() if x.startswith("JCC_GPU=")]
                if len(actual)!=1 or actual[0] not in GPU_NAMES[gpu]:
                    raise Denied("allocated hardware differs from reviewed request")
            call(["upload","-s",name,str(stage/"job.py"),"/content/jcc_job.py"],45)
            for item in manifest["inputs"]:
                call(["upload","-s",name,str(stage/"inputs"/item["name"]),"/content/jcc_inputs/"+item["name"]],45)
            check_identity()
            left=max(1,int(deadline-time.monotonic())-2)
            runner=stage/"runner.py"
            runtime_check=(CPU_PROBE_SOURCE if gpu=="CPU" else
                           "import torch\n"
                           f"expected={sorted(GPU_NAMES[gpu])!r}\n"
                           "assert torch.cuda.is_available() and torch.cuda.get_device_name(0) in expected\n")
            receipt_fields=("{'gpu':'CPU','runtime':cpu_runtime,'recipe':recipe,'outputs':rows}" if gpu=="CPU" else
                            "{'gpu':torch.cuda.get_device_name(0),'recipe':recipe,'outputs':rows}")
            # Only validated manifest values enter this fixed wrapper, as literals.
            remote_code=(
                "import hashlib,json,os,stat,subprocess,sys\n"
                "from pathlib import Path\n"+runtime_check+
                f"inputs={manifest['inputs']!r}\n"
                f"outputs={manifest['outputs']!r}\n"
                f"script={manifest['script']!r}\n"
                f"recipe={recipe!r}\n"
                f"seconds={left!r}\n"
                "base=Path('/content')\n"
                "def checked(path,limit):\n"
                "    st=path.lstat()\n"
                "    assert stat.S_ISREG(st.st_mode) and path.resolve()==path and st.st_size<=limit\n"
                "    h=hashlib.sha256()\n"
                "    with path.open('rb') as f:\n"
                "        while chunk:=f.read(65536): h.update(chunk)\n"
                "    return {'bytes':st.st_size,'sha256':h.hexdigest()}\n"
                "assert checked(base/'jcc_job.py',script['bytes'])==script\n"
                "for x in inputs:\n"
                "    assert checked(base/'jcc_inputs'/x['name'],x['bytes'])=={'bytes':x['bytes'],'sha256':x['sha256']}\n"
                "env={k:v for k,v in os.environ.items() if k in ('PATH','HOME','LANG','LC_ALL','CUDA_VISIBLE_DEVICES','LD_LIBRARY_PATH','PYTHONPATH')}\n"
                "env.update(JCC_INPUT_DIR='/content/jcc_inputs',JCC_OUTPUT_DIR='/content/jcc_outputs')\n"
                "subprocess.run([sys.executable,'/content/jcc_job.py'],cwd='/content',env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=seconds,check=True)\n"
                "rows=[]\n"
                "for x in outputs:\n"
                "    rows.append({'name':x['name'],**checked(base/'jcc_outputs'/x['name'],x['max_bytes'])})\n"
                f"payload=json.dumps({receipt_fields},sort_keys=True,separators=(',',':'))\n"
                "print('JCC_RESULT='+payload,flush=True)\n"
                "print('JCC_SHA256='+hashlib.sha256(payload.encode()).hexdigest(),flush=True)\n"
            )
            runner.write_text(remote_code)
            outcome=call(["exec","-s",name,"-f",str(runner),"--timeout",str(left)])
            verified=verify_recipe_output(outcome.stdout,gpu,recipe,manifest)
            check_identity()
            for item in verified["outputs"]:
                remote="/content/jcc_outputs/"+item["name"]
                local=out/item["name"]
                call(["download","-s",name,remote,str(local)],45)
                artifact_receipt(out,item["name"],item["sha256"],item["bytes"])
                local.chmod(0o600)
            # Publish the entire verified result bundle atomically on the
            # destination filesystem; a partial download is never promoted.
            if os.path.lexists(destination): raise Denied("output identity already exists")
            os.rename(out,destination)
            private_dir(destination)
            for item in verified["outputs"]:
                artifact_receipt(destination,item["name"],item["sha256"],item["bytes"])
            return RunOutcome(0,outcome.stdout)

    def cleanup(self,name):
        if self.identity()!=self.config["account_sha256"]: return False
        cfg=self._session_file(name)
        r=self._call(["--config",str(cfg),"sessions"])
        if r.returncode: return False
        if "[colab] No active sessions found on server."!=r.stdout.strip():
            # Exact name only, never an orphan, unknown or human session.
            if not any(line.startswith("["+name+"] ") for line in r.stdout.splitlines()):
                return False
            self._call(["--config",str(cfg),"stop","-s",name],timeout=12)
            r=self._call(["--config",str(cfg),"sessions"])
        if r.returncode or r.stdout.strip()!="[colab] No active sessions found on server.": return False
        u=self._call(["usage"])
        return u.returncode==0 and parse_usage(u.stdout).active_assignments==0

class ConfiguredWorker:
    """A local owner's immutable authorization; never accepted from MCP arguments."""
    def __init__(self,policy: Policy,expires: int,ledger: Ledger,transport,artifact_root: Path,clock=None,policy_guard=None,local_dispatch="off",local_jobs=(),recovery_only=False,recovery_guard=None):
        import time
        self.policy=policy
        self.expires=expires
        self.ledger=ledger
        self.transport=transport
        self.artifact_root=artifact_root
        self.clock=clock or time.time
        self.policy_guard=policy_guard
        self.local_dispatch=local_dispatch
        self.local_jobs=tuple(local_jobs)
        self.recovery_only=recovery_only
        self.recovery_guard=recovery_guard

    def current(self):
        if self.recovery_only:
            raise Denied("recovery-only worker cannot dispatch or replay jobs")
        now=int(self.clock())
        if self.policy_guard is not None:
            self.policy_guard(now)
        if now>=self.expires or self.policy.existing_cu_authorized is not True:
            raise Denied("owner existing-CU authorization expired or disabled")
        from dataclasses import replace
        return replace(self.policy,verified_at=now),now

    def status(self, org_id: str | None = None):
        result={"state":"unavailable","dispatch_enabled":False,"additional_spending_allowed":False,
                "subscription_only_verified":False,"billing_mode":"existing_cu_only"}
        try:
            account,usage=self.transport.preflight()
            if account!=self.policy.account: return result
            result.update(state="balance_verified",balance_mcu=usage.balance_mcu,rate_mcu=usage.rate_mcu,active_assignments=usage.active_assignments)
            result.update(self.ledger.snapshot(account,org_id))
            result["cap_mcu"]=self.policy.cap_mcu
            result["allowed_recipes"]=list(self.policy.allowed_recipes)
            result["existing_cu_policy_verified"]=False
            result["local_dispatch_enabled"]=False
            result["allowed_gpus"]=list(self.policy.allowed_gpus)
            result["reserve_mcu_by_gpu"]={g:self.policy.reserve_for(g) for g in self.policy.allowed_gpus}
            try:
                self.current()
                result["dispatch_enabled"]=True
                result["existing_cu_policy_verified"]=self.policy.account_policy_verified
                result["policy_expires_at"]=self.expires
                result["local_dispatch_enabled"]=self.local_dispatch in ("canary","reviewed") and self.policy.account_policy_verified
                result["local_dispatch_mode"]=self.local_dispatch
            except (Denied,OSError):
                result["dispatch_enabled"]=False
            result["admission_ready"]=(result["dispatch_enabled"] and not result["active_jobs"] and not usage.active_assignments
                                       and not usage.rate_mcu and any(
                                           usage.balance_mcu>=10000+self.policy.reserve_for(g)+result["reserved_mcu"]
                                           and self.ledger.totals(account,self.policy.window)["held_mcu"]+self.policy.reserve_for(g)<=self.policy.cap_mcu
                                           for g in self.policy.allowed_gpus))
        except Exception:
            pass
        return result

    @contextmanager
    def exclusive(self):
        import fcntl, stat
        lock=self.ledger.db.parent/"compute-worker.lock"
        fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
        try:
            st=os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
                raise Denied("unsafe worker lock")
            try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: raise Denied("another worker owns the account")
            yield
        finally: os.close(fd)

    def submit(self,job_id: str,gpu: str,org_id: str = "",recipe: str = "gpu-smoke"):
        if not re.fullmatch(r"[a-f0-9]{64}",job_id): raise Denied("native job identity required")
        with self.exclusive():
            policy,now=self.current()
            return SmokeExecutor(self.ledger,self.transport,self.artifact_root).submit(policy,job_id,gpu,now,org_id,recipe)

    def submit_local(self,job_id: str,gpu: str,recipe: str):
        # A separate owner-issued same-user policy is required. This never grants
        # a native AC agent or substitutes for its server approval.
        policy,_=self.current()
        if not policy.account_policy_verified or not valid_digest(job_id):
            raise Denied("account-bound local authorization required")
        if self.local_dispatch=="canary":
            if (job_id,gpu,recipe) not in self.local_jobs:
                raise Denied("exact local canary authorization required")
        elif self.local_dispatch=="reviewed":
            # A v3 local reviewed grant covers its exact digest allowlist only.
            # Legacy/native smoke compatibility is not implicit local consent.
            if recipe not in policy.recipe_ids:
                raise Denied("explicit owner-reviewed recipe digest required")
        else:
            raise Denied("local dispatch is not authorized")
        return self.submit(job_id,gpu,"owner-local",recipe)

    def reconcile(self,job_id: str):
        with self.exclusive():
            return self._reconcile(job_id)

    def inspect_job(self,job_id: str):
        """Read one existing owner job without refreshing execution authority."""
        if not valid_digest(job_id): raise Denied("exact job identity required")
        guard=self.recovery_guard or self.policy_guard
        if guard is not None: guard(int(self.clock()))
        self.transport._pins()
        row=self.ledger.get(job_id)
        if not row or row["account"]!=self.policy.account:
            raise Denied("exact owned job required")
        return row

    def _reconcile(self,job_id: str):
        # Local owner-only command, deliberately not offered to agents.
        row=self.inspect_job(job_id)
        if row["state"] not in ("running","unknown"):
            raise Denied("exact owned unresolved job required")
        name="ac-smoke-"+hashlib.sha256((self.policy.account+":"+job_id).encode()).hexdigest()[:24]
        if not self.transport.cleanup(name): raise Denied("cleanup still unverified; no replay")
        return self.ledger.reconcile_no_active(job_id,self.policy.account)

def configured_from_file(policy_file: Path, *, recovery_only=False):
    """Load normal execution, or explicitly inspection/exact-cleanup only.

    Recovery retains structural/account/binary pins and requires the existing
    ledger. Expired evidence is not renewed, and no execution tool is exposed.
    """
    import time
    root=Path.home().resolve()/".local/state/ac-compute-hub"
    private_dir(root)
    if policy_file.parent!=root or policy_file.resolve()!=policy_file:
        raise Denied("policy must be a canonical file in the single owner state root")
    now=int(time.time())
    config=load_owner_policy(policy_file,now,recovery_only=recovery_only)
    # One shared account ledger across all local AC processes/profiles.
    account=config["account_sha256"]
    db=root/"ledger.sqlite"
    if db.is_symlink(): raise Denied("unsafe ledger")
    artifacts=Path(config["artifact_root"])
    private_dir(artifacts)
    transport=ColabTransport(config,root,Path(__file__).resolve().parent/"gpu_smoke.py")
    if recovery_only: transport._pins()
    if not recovery_only and config["version"]==3 and config["recipe_ids"]:
        for rid in config["recipe_ids"]:
            load_reviewed_recipe(transport.recipe_catalog,rid)
    policy=Policy(account,config["window"],config["cap_mcu"],1,not recovery_only,now,
                  config_reserves(config) if config["version"] in (2,3) else None,
                  tuple(config.get("recipe_ids",())),config["version"]==3)
    def policy_guard(at):
        if load_owner_policy(policy_file,at)!=config:
            raise Denied("owner policy changed; reload reviewed profile")
    def recovery_guard(at):
        if load_owner_policy(policy_file,at,recovery_only=True)!=config:
            raise Denied("owner policy changed; reload exact recovery profile")
    return ConfiguredWorker(policy,config["expires_at"],Ledger(db,existing_only=recovery_only),transport,artifacts,policy_guard=policy_guard,local_dispatch=config.get("local_dispatch","off"),
                            local_jobs=tuple((j["id"],j["gpu"],j["recipe"]) for j in config.get("local_jobs",())),
                            recovery_only=recovery_only,recovery_guard=recovery_guard)

def probe_usage(run=None):
    """Read-only balance lookup. Never echo provider stderr, OAuth codes or URLs."""
    import subprocess
    if run is None:
        run = subprocess.run
    result = {"state":"unavailable","dispatch_enabled":False,
              "subscription_only_verified":False,"additional_spending_allowed":False}
    try:
        r=run([str(Path.home()/".local/bin/colab"),"usage"], stdin=subprocess.DEVNULL,
              stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=15,
              cwd="/",env={k:v for k,v in os.environ.items() if k in ("HOME","USER","LOGNAME","PATH","TMPDIR","LANG","LC_ALL")})
        if r.returncode != 0:
            if "authorization code" in (r.stdout+r.stderr).lower():
                result["state"]="authorization_required"
            return result
        usage=parse_usage(r.stdout)
        result.update(state="balance_verified",balance_mcu=usage.balance_mcu,
                      rate_mcu=usage.rate_mcu,active_assignments=usage.active_assignments)
    except (OSError,subprocess.TimeoutExpired,Denied):
        pass
    return result

def mcp_reply(msg, run=None, worker=None):
    """Minimal stdio JSON-RPC MCP adapter, exposing only the read-only provider."""
    import json
    if not isinstance(msg,dict) or msg.get("jsonrpc")!="2.0":
        return {"jsonrpc":"2.0","id":None,"error":{"code":-32600,"message":"Invalid request"}}
    ident=msg.get("id")
    method=msg.get("method")
    if "id" not in msg:
        return None
    response={"jsonrpc":"2.0","id":ident}
    params=msg.get("params",{})
    if not isinstance(params,dict):
        response["error"]={"code":-32602,"message":"Invalid params"}
    elif method=="initialize":
        response["result"]={"protocolVersion":"2025-06-18","capabilities":{"tools":{}},
                            "serverInfo":{"name":"ac-compute-hub","version":"0.1.0"}}
    elif method=="ping":
        response["result"]={}
    elif method=="tools/list":
        response["result"]={"tools":[{"name":"compute_status","description":"Read live Colab CU balance and assignment count; does not authorize GPU allocation or charges.",
            "inputSchema":{"type":"object","properties":{},"additionalProperties":False},
            "annotations":{"readOnlyHint":True,"destructiveHint":False,"openWorldHint":True}}]}
        if worker is not None and not worker.recovery_only:
            response["result"]["tools"].append({"name":"compute_submit","description":"Run only an owner-pinned recipe and exact approved CPU/GPU runtime with existing Colab CU. No caller paths, arbitrary code, purchases or paid fallback. Requires native approval.",
                "inputSchema":{"type":"object","properties":{"gpu":{"enum":list(worker.policy.allowed_gpus)},"recipe":{"enum":list(worker.policy.allowed_recipes)}},"required":["gpu","recipe"],"additionalProperties":False},
                "annotations":{"readOnlyHint":False,"destructiveHint":False,"idempotentHint":True,"openWorldHint":True}})
    elif method=="tools/call" and params.get("name")=="compute_status" and (params.get("arguments",{})=={} or (isinstance(params.get("arguments"),dict) and set(params["arguments"])=={"_org_id"} and isinstance(params["arguments"]["_org_id"],str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}",params["arguments"]["_org_id"]))):
        response["result"]={"content":[{"type":"text","text":json.dumps(worker.status(params.get("arguments",{}).get("_org_id")) if worker is not None else probe_usage(run),sort_keys=True)}]}
    elif method=="tools/call" and params.get("name")=="compute_submit" and worker is not None and not worker.recovery_only:
        args=params.get("arguments")
        if (not isinstance(args,dict) or set(args)!={"gpu","recipe","_job_id","_org_id"} or not isinstance(args.get("_org_id"),str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",args["_org_id"]) or args["gpu"] not in worker.policy.allowed_gpus or not worker.policy.allows_recipe(args["recipe"])
            or not isinstance(args["_job_id"],str) or not re.fullmatch(r"[a-f0-9]{64}",args["_job_id"])):
            response["error"]={"code":-32602,"message":"Fixed public recipe and trusted native job identity required"}
        else:
            try:
                data=worker.submit(args["_job_id"],args["gpu"],args["_org_id"],args["recipe"])
                response["result"]={"content":[{"type":"text","text":json.dumps(data,sort_keys=True)}],
                                    "isError":data.get("state")=="unknown" or data.get("result_verified") is False}
            except Exception:
                response["result"]={"content":[{"type":"text","text":"Compute admission refused or effect unverified; inspect local ledger and do not replay."}],"isError":True}
    else:
        response["error"]={"code":-32602 if method=="tools/call" else -32601,"message":"Unsupported method or tool arguments"}
    return response

def main():
    import sys,json,argparse
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("--policy-file",type=Path)
    parser.add_argument("--reconcile-job")
    args=parser.parse_args()
    worker=None
    if args.policy_file:
        try:
            worker=configured_from_file(args.policy_file,recovery_only=bool(args.reconcile_job))
        except (Denied,OSError):
            if args.reconcile_job: raise SystemExit(2)
            # A malformed/expired policy never enables execution.
    if args.reconcile_job:
        if worker is None: raise SystemExit(2)
        try: print(json.dumps(worker.reconcile(args.reconcile_job),sort_keys=True))
        except (Denied,OSError): raise SystemExit(1)
        return
    for line in sys.stdin:
        try:
            msg=json.loads(line)
            reply=mcp_reply(msg,worker=worker)
        except (ValueError,TypeError):
            reply={"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"Parse error"}}
        if reply is not None:
            print(json.dumps(reply,separators=(",",":")),flush=True)

if __name__=="__main__":
    main()
