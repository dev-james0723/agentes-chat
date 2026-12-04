import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock
from cloud_router import observe, read_snapshot, write_snapshot
class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.root.chmod(0o700)
    def test_missing_cached_auth_never_attempts_scheduled_probe(self):
        probe=Mock()
        snap=observe(self.root,refresh_provider=True,scheduled=True,probe=probe)
        probe.assert_not_called()
        self.assertIn("provider_status_unavailable",snap["alerts"])
    def test_manual_probe_and_15_minute_provider_cadence(self):
        import time
        probe=Mock(return_value={"state":"balance_verified","observed_at":int(time.time()),"balance_mcu":1514190,"rate_mcu":0,"active_assignments":0,"secret":"not stored"})
        a=observe(self.root,refresh_provider=True,probe=probe)
        b=observe(self.root,refresh_provider=True,scheduled=True,probe=probe)
        self.assertEqual(probe.call_count,1)
        self.assertEqual(b["provider"]["balance_mcu"],1514190)
        self.assertNotIn("secret",read_snapshot(self.root)["provider"])
        self.assertFalse(a["provider"]["dispatch_enabled"])
        self.assertFalse(b["provider"]["subscription_only_verified"])
    def test_fresh_probe_finished_after_start_is_not_stale(self):
        from unittest.mock import patch
        clock=[1800000000]
        def probe():
            clock[0]+=2
            return {"state":"balance_verified","observed_at":clock[0],"balance_mcu":1514190,"rate_mcu":0,"active_assignments":0}
        with patch("cloud_router.time.time",side_effect=lambda:clock[0]):
            r=observe(self.root,refresh_provider=True,probe=probe)
        self.assertFalse(r["provider_stale"])
        self.assertGreaterEqual(r["observed_at"],r["provider"]["observed_at"])
    def test_low_balance_and_active_assignment_alerts(self):
        import time
        probe=lambda:{"state":"balance_verified","observed_at":int(time.time()),"balance_mcu":9999,"rate_mcu":2000,"active_assignments":1}
        r=observe(self.root,refresh_provider=True,probe=probe)
        self.assertIn("cu_balance_below_100",r["alerts"])
        self.assertIn("active_provider_assignment",r["alerts"])
    def test_verified_owner_policy_snapshot_and_expiry_are_distinct(self):
        import time
        now=int(time.time())
        probe=lambda:{"state":"balance_verified","observed_at":now,"balance_mcu":1514190,
                      "rate_mcu":0,"active_assignments":0,"existing_cu_policy_verified":True,
                      "policy_expires_at":now+120,"dispatch_enabled":True,"admission_ready":True,
                      "subscription_only_verified":False,"allowed_gpus":["G4"],"reserved_mcu":0,"unknown_jobs":0}
        snap=observe(self.root,refresh_provider=True,probe=probe)
        self.assertTrue(snap["provider"]["existing_cu_policy_verified"])
        self.assertFalse(snap["provider"]["subscription_only_verified"])
        self.assertTrue(snap["provider"]["dispatch_enabled"])
        expired=lambda:{**probe(),"policy_expires_at":now-1}
        snap=observe(self.root,refresh_provider=True,probe=expired)
        self.assertFalse(snap["provider"]["dispatch_enabled"])
    def test_snapshot_private_and_no_symlink_overwrite(self):
        p=write_snapshot({"schema":1,"value":4},self.root)
        self.assertEqual(p.stat().st_mode & 0o077,0)
        self.assertEqual(read_snapshot(self.root)["value"],4)
        p.unlink()
        foreign=self.root/"foreign"
        foreign.write_text("untouched")
        p.symlink_to(foreign)
        self.assertEqual(read_snapshot(self.root),{})
        with self.assertRaises(ValueError): write_snapshot({"schema":1},self.root)
        self.assertEqual(foreign.read_text(),"untouched")
if __name__=="__main__": unittest.main()
