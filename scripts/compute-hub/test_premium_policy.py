import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from compute_hub import Denied, Ledger, Policy, Usage, SmokeExecutor, RunOutcome, verify_gpu_output, load_owner_policy, ConfiguredWorker, mcp_reply
class PremiumTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.root.chmod(0o700)
        self.now=1800000000
        self.account="a"*64
        self.ledger=Ledger(self.root/"ledger.sqlite")
        self.transport=Mock()
        self.transport.preflight.return_value=(self.account,Usage(500000,0,0))
        self.transport.cleanup.return_value=True
    def receipt(self,name):
        raw=json.dumps({"gpu":name,"cuda":True,"count":1024,"sum_squares":357389824.0},sort_keys=True)
        return "AC_GPU_RECEIPT="+raw+"\nAC_GPU_SHA256="+hashlib.sha256(raw.encode()).hexdigest()
    def test_legacy_cannot_dispatch_premium(self):
        p=Policy(self.account,"2026-11",10000,1,True,self.now)
        with self.assertRaises(Denied): SmokeExecutor(self.ledger,self.transport,self.root).submit(p,"job","H100",self.now)
        self.transport.run.assert_not_called()
    def test_premium_requires_exact_owner_reserve_and_receipt(self):
        p=Policy(self.account,"2026-11",10000,1,True,self.now,(("H100",4000),("G4",3000)))
        self.transport.run.return_value=RunOutcome(0,self.receipt("NVIDIA H100 80GB HBM3"))
        r=SmokeExecutor(self.ledger,self.transport,self.root).submit(p,"job","H100",self.now)
        self.assertTrue(r["result_verified"])
        self.assertTrue(r["cleanup_verified"])
        self.assertEqual(self.ledger.get("job")["amount_mcu"],4000)
        self.transport.run.assert_called_once()
    def test_g4_exact_match_and_wrong_sku(self):
        raw=self.receipt("NVIDIA RTX PRO 6000 Blackwell Server Edition")
        self.assertTrue(verify_gpu_output(raw,"G4")["cuda"])
        with self.assertRaises(Denied): verify_gpu_output(raw,"H100")
        with self.assertRaises(Denied): verify_gpu_output(self.receipt("NVIDIA B200"),"G4")
    def test_premium_catalog_matches_owner_scope(self):
        p=Policy(self.account,"2026-11",10000,1,True,self.now,(("H100",4000),("G4",3000)))
        w=ConfiguredWorker(p,self.now+120,self.ledger,self.transport,self.root,clock=lambda:self.now)
        reply=mcp_reply({"jsonrpc":"2.0","id":1,"method":"tools/list"},worker=w)
        self.assertEqual(reply["result"]["tools"][1]["inputSchema"]["properties"]["gpu"]["enum"],["H100","G4"])
        with self.assertRaises(Denied): self.ledger.reserve(p,"x","gpu-smoke","H100",1000,self.now)
    def test_policy_v2_rejects_unbounded_reserve(self):
        base={"version":2,"billing_mode":"existing_cu_only","account_sha256":self.account,
              "window":"2026-11","cap_mcu":10000,"expires_at":self.now+120,
              "cli_sha256":"b"*64,"recipe_sha256":"c"*64,"artifact_root":str(self.root)}
        path=self.root/"policy.json"
        for reserves in ({"H100":0},{"G4":10001},{"B200":1000},{}, {"H100":True}):
            path.write_text(json.dumps({**base,"gpu_reserves_mcu":reserves}));path.chmod(0o600)
            with self.assertRaises(Denied): load_owner_policy(path,self.now)
        path.write_text(json.dumps({**base,"gpu_reserves_mcu":{"H100":4000}}));path.chmod(0o600)
        self.assertEqual(load_owner_policy(path,self.now)["gpu_reserves_mcu"],{"H100":4000})
    def test_reserve_insufficient_blocks_before_allocation(self):
        p=Policy(self.account,"2026-11",10000,1,True,self.now,(("G4",5000),))
        self.transport.preflight.return_value=(self.account,Usage(14999,0,0))
        with self.assertRaises(Denied): SmokeExecutor(self.ledger,self.transport,self.root).submit(p,"job","G4",self.now)
        self.transport.run.assert_not_called()
if __name__=="__main__": unittest.main()
