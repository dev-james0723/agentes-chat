import hashlib,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock
from compute_hub import (Denied,Ledger,Policy,Usage,RunOutcome,SmokeExecutor,
                         ConfiguredWorker,ColabTransport,load_owner_policy,mcp_reply,load_reviewed_recipe,
                         stage_reviewed_recipe,verify_recipe_output)
def sha(x): return hashlib.sha256(x).hexdigest()
def manifest_bytes(d): return json.dumps(d,sort_keys=True,separators=(",",":")).encode()
class ReviewedRecipes(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name).resolve();self.root.chmod(0o700)
        self.catalog=self.root/"recipes";self.catalog.mkdir(mode=0o700)
        self.now=1800000000;self.account="a"*64
        self.code=b'print("public synthetic job")\n';self.data=b"synthetic"
        self.manifest={"version":1,"data_class":"public","consent_ref":None,
                       "script":{"bytes":len(self.code),"sha256":sha(self.code)},
                       "inputs":[{"name":"data.bin","bytes":len(self.data),"sha256":sha(self.data)}],
                       "outputs":[{"name":"result.bin","max_bytes":1024}],"gpus":["H100","G4"],"wall_seconds":120}
        self.recipe,self.path=self.make_recipe(self.manifest)
    def make_recipe(self,m):
        raw=manifest_bytes(m);rid="recipe-"+sha(raw)
        p=self.catalog/rid;p.mkdir(mode=0o700)
        (p/"manifest.json").write_bytes(raw);(p/"job.py").write_bytes(self.code)
        (p/"inputs").mkdir(mode=0o700);(p/"inputs"/"data.bin").write_bytes(self.data)
        return rid,p
    def policy(self, recipes=None):
        return Policy(self.account,"2026-11",30000,1,True,self.now,(("H100",5000),("G4",5000)),tuple(recipes or [self.recipe]),True)
    def test_manifest_exact_identity_and_staging(self):
        m=load_reviewed_recipe(self.catalog,self.recipe)
        stage=self.root/"stage";stage.mkdir(mode=0o700)
        stage_reviewed_recipe(self.catalog,self.recipe,m,stage)
        self.assertEqual((stage/"job.py").read_bytes(),self.code)
        self.assertEqual((stage/"inputs"/"data.bin").read_bytes(),self.data)
        (self.path/"job.py").write_bytes(b"changed")
        other=self.root/"other";other.mkdir(mode=0o700)
        with self.assertRaises(Denied):stage_reviewed_recipe(self.catalog,self.recipe,m,other)
    def test_manifest_rejects_traversal_unapproved_and_tamper(self):
        for bad in ({**self.manifest,"inputs":[{"name":"../secret","bytes":len(self.data),"sha256":sha(self.data)}]},
                    {**self.manifest,"data_class":"private"},
                    {**self.manifest,"data_class":"approved","consent_ref":None},
                    {**self.manifest,"gpus":["B200"]}):
            rid,_=self.make_recipe(bad)
            with self.assertRaises(Denied):load_reviewed_recipe(self.catalog,rid)
        (self.path/"manifest.json").write_text("{}")
        with self.assertRaises(Denied):load_reviewed_recipe(self.catalog,self.recipe)
    def test_exact_policy_and_mcp_recipe_dispatch(self):
        ledger=Ledger(self.root/"ledger.sqlite")
        transport=Mock();transport.preflight.return_value=(self.account,Usage(1514190,0,0))
        transport.cleanup.return_value=True
        transport.recipe_catalog=self.catalog
        raw=manifest_bytes({"gpu":"NVIDIA H100 80GB HBM3","recipe":self.recipe,"outputs":[{"name":"result.bin","bytes":4,"sha256":sha(b"done")}]})
        transport.run_recipe.return_value=RunOutcome(0,"JCC_RESULT="+raw.decode()+"\nJCC_SHA256="+sha(raw))
        p=self.policy()
        worker=ConfiguredWorker(p,self.now+120,ledger,transport,self.root,clock=lambda:self.now)
        r=worker.submit("a"*64,"H100","org",recipe=self.recipe)
        self.assertTrue(r["result_verified"]);self.assertTrue(r["cleanup_verified"])
        self.assertEqual(ledger.get("a"*64)["recipe"],self.recipe)
        worker.submit("a"*64,"H100","org",recipe=self.recipe)
        transport.run_recipe.assert_called_once()
        with self.assertRaises(Denied):worker.submit("a"*64,"H100","org",recipe="gpu-smoke")
        with self.assertRaises(Denied):worker.submit("b"*64,"H100","org",recipe="recipe-"+"b"*64)
        reply=mcp_reply({"jsonrpc":"2.0","id":1,"method":"tools/list"},worker=worker)
        self.assertEqual(reply["result"]["tools"][1]["inputSchema"]["properties"]["recipe"]["enum"],["gpu-smoke",self.recipe])
    def test_output_receipt_binding(self):
        raw=manifest_bytes({"gpu":"NVIDIA H100 80GB HBM3","recipe":self.recipe,"outputs":[{"name":"result.bin","bytes":4,"sha256":sha(b"done")}]})
        text="JCC_RESULT="+raw.decode()+"\nJCC_SHA256="+sha(raw)
        self.assertEqual(verify_recipe_output(text,"H100",self.recipe,self.manifest)["outputs"][0]["bytes"],4)
        with self.assertRaises(Denied):verify_recipe_output(text,"G4",self.recipe,self.manifest)
        with self.assertRaises(Denied):verify_recipe_output(text,"H100","recipe-"+"f"*64,self.manifest)
        with self.assertRaises(Denied):verify_recipe_output(text.replace("4,","5,"),"H100",self.recipe,self.manifest)
    def transport_fixture(self, wrong_gpu=False, corrupt=False):
        from subprocess import CompletedProcess
        t=object.__new__(ColabTransport)
        t.root=self.root
        t.recipe_catalog=self.catalog
        t.config={"version":3,"gpu_reserves_mcu":{"H100":5000},"account_sha256":self.account}
        t.preflight=Mock(return_value=(self.account,Usage(1514190,0,0)))
        t.identity=Mock(return_value=self.account)
        t._session_file=Mock(return_value=self.root/"session.json")
        out=b"done"
        raw=manifest_bytes({"gpu":"NVIDIA H100 80GB HBM3","recipe":self.recipe,"outputs":[{"name":"result.bin","bytes":len(out),"sha256":sha(out)}]})
        calls=[]
        def call(args,timeout=8):
            calls.append(args)
            cmd=args[2]
            result=""
            if cmd=="exec":
                f=Path(args[args.index("-f")+1])
                if f.name=="bootstrap.py":
                    result="JCC_GPU="+("NVIDIA L4" if wrong_gpu else "NVIDIA H100 80GB HBM3")
                else:
                    self.assertEqual(f.name,"runner.py")
                    result="JCC_RESULT="+raw.decode()+"\nJCC_SHA256="+sha(raw)
            elif cmd=="upload":
                self.assertTrue(Path(args[-2]).is_file())
            elif cmd=="download":
                Path(args[-1]).write_bytes(b"oops" if corrupt else out)
            return CompletedProcess(args,0,result,"")
        t._call=Mock(side_effect=call)
        return t,calls
    def test_transfer_pins_hardware_and_artifact(self):
        t,calls=self.transport_fixture()
        r=t.run_recipe("ac-smoke-"+"a"*24,"H100",self.recipe,"job",self.manifest,self.root)
        self.assertEqual(r.exit_code,0)
        self.assertEqual((self.root/"job-outputs"/"result.bin").read_bytes(),b"done")
        self.assertEqual([x[2] for x in calls],["new","exec","upload","upload","exec","download"])
        self.assertTrue(all(x[0]=="--config" for x in calls))
    def test_wrong_hardware_never_transfers_input(self):
        t,calls=self.transport_fixture(wrong_gpu=True)
        with self.assertRaises(Denied):
            t.run_recipe("ac-smoke-"+"a"*24,"H100",self.recipe,"job",self.manifest,self.root)
        self.assertEqual([x[2] for x in calls],["new","exec"])
    def test_corrupt_download_never_promoted(self):
        t,calls=self.transport_fixture(corrupt=True)
        with self.assertRaises(Denied):
            t.run_recipe("ac-smoke-"+"a"*24,"H100",self.recipe,"job",self.manifest,self.root)
        self.assertFalse((self.root/"job-outputs").exists())
    def test_local_canary_scope_is_exact_and_separate(self):
        ledger=Ledger(self.root/"ledger.sqlite")
        t=Mock();t.preflight.return_value=(self.account,Usage(1514190,0,0));t.cleanup.return_value=True;t.recipe_catalog=self.catalog
        raw=manifest_bytes({"gpu":"NVIDIA H100 80GB HBM3","recipe":self.recipe,"outputs":[{"name":"result.bin","bytes":4,"sha256":sha(b"done")}]})
        t.run_recipe.return_value=RunOutcome(0,"JCC_RESULT="+raw.decode()+"\nJCC_SHA256="+sha(raw))
        worker=ConfiguredWorker(self.policy(),self.now+120,ledger,t,self.root,clock=lambda:self.now,
                                local_dispatch="canary",local_jobs=(("a"*64,"H100",self.recipe),))
        for jid,gpu,recipe in (("b"*64,"H100",self.recipe),("a"*64,"G4",self.recipe),("a"*64,"H100","gpu-smoke")):
            with self.assertRaises(Denied):worker.submit_local(jid,gpu,recipe)
        t.run_recipe.assert_not_called()
        r=worker.submit_local("a"*64,"H100",self.recipe)
        self.assertTrue(r["result_verified"])
        self.assertEqual(ledger.get("a"*64)["org_id"],"owner-local")
    def test_replayed_failed_job_does_not_become_success(self):
        ledger=Ledger(self.root/"ledger.sqlite")
        t=Mock();t.preflight.return_value=(self.account,Usage(1514190,0,0));t.cleanup.return_value=True;t.recipe_catalog=self.catalog
        t.run_recipe.return_value=RunOutcome(1,"")
        w=ConfiguredWorker(self.policy(),self.now+120,ledger,t,self.root,clock=lambda:self.now)
        first=w.submit("a"*64,"H100","org",recipe=self.recipe)
        self.assertFalse(first["result_verified"])
        second=w.submit("a"*64,"H100","org",recipe=self.recipe)
        self.assertFalse(second["result_verified"])
        self.assertTrue(second["cleanup_verified"])
        t.run_recipe.assert_called_once()
    def test_local_dispatch_off_and_native_scope(self):
        w=ConfiguredWorker(self.policy(),self.now+120,Ledger(self.root/"ledger.sqlite"),Mock(),self.root,clock=lambda:self.now)
        with self.assertRaises(Denied):w.submit_local("a"*64,"H100",self.recipe)
    def test_owner_policy_v3_explicit_consent_and_plan_evidence(self):
        p=self.root/"policy.json"
        d={"version":3,"billing_mode":"existing_cu_only","account_sha256":self.account,
           "window":"2026-11","cap_mcu":30000,"expires_at":self.now+120,
           "cli_sha256":"c"*64,"recipe_sha256":"d"*64,"artifact_root":str(self.root),
           "gpu_reserves_mcu":{"H100":5000,"G4":5000},"recipe_ids":[self.recipe],"local_dispatch":"canary",
           "local_jobs":[{"id":"a"*64,"recipe":self.recipe,"gpu":"H100"}],
           "account_evidence":{"kind":"paid_plan_receipt","plan":"Google AI Ultra (20 TB)","observed_at":self.now,"no_new_purchases":True}}
        p.write_text(json.dumps(d));p.chmod(0o600)
        self.assertEqual(load_owner_policy(p,self.now)["local_dispatch"],"canary")
        for change in ({"local_dispatch":"yes"},{"local_jobs":[]},{"recipe_ids":["../bad"]},{"account_evidence":{**d["account_evidence"],"no_new_purchases":False}}):
            p.write_text(json.dumps({**d,**change}))
            with self.assertRaises(Denied):load_owner_policy(p,self.now)
if __name__=="__main__":unittest.main()
