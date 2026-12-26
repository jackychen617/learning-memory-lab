import json, os, unittest, tempfile, pathlib, sys, subprocess
from datetime import timedelta
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"app"))
import core

class MemoryLab(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.ctx=patch.dict(os.environ,{"MEMORY_HOME":self.tmp.name})
        self.ctx.start()
        self.rec=json.loads((ROOT/"examples"/"candidate.json").read_text(encoding="utf-8"))
    def tearDown(self):
        self.ctx.stop()
        self.tmp.cleanup()
    def add(self,rec=None):
        a=core.propose(rec or self.rec)
        core.approve([a["approval_id"]],approver="demo")
        result=core.commit()
        self.assertEqual(len(result["applied"]),1)
        return a
    def test_initial(self):
        self.assertEqual(core.stats()["total"],0)
        self.assertEqual(core.list_memories(),[])
    def test_pending(self):
        a=core.propose(self.rec)
        self.assertEqual(a["status"],"pending")
        self.assertEqual(core.commit()["total"],0)
        self.assertEqual(core.list_memories(),[])
    def test_approval_and_commit(self):
        a=core.propose(self.rec)
        core.approve([a["approval_id"]],approver="demo")
        self.assertEqual(core.list_memories(),[])
        r=core.commit()
        self.assertEqual(r["applied"][0]["action"],"ADD")
        self.assertEqual(core.list_memories()[0]["claim"],self.rec["claim"])
        self.assertEqual(core.commit()["applied"],[])
    def test_validation_scope(self):
        with self.assertRaises(core.CoreError):core.propose(dict(self.rec,scope=""))
    def test_validation_source(self):
        with self.assertRaises(core.CoreError):core.propose(dict(self.rec,source={}))
    def test_validation_review_date(self):
        with self.assertRaises(core.CoreError):core.propose(dict(self.rec,review_after="not-a-date"))
    def test_expired_candidate(self):
        a=core.propose(self.rec)
        p=core.read_jsonl(core.path_of("pending.jsonl"))
        p[0]["expires_at"]=core.iso(core.now()-timedelta(hours=1))
        core.write_jsonl(core.path_of("pending.jsonl"),p)
        with self.assertRaises(core.CoreError):core.approve([a["approval_id"]])
        self.assertEqual(core.list_memories(),[])
    def test_claim_tamper(self):
        a=core.propose(self.rec)
        core.approve([a["approval_id"]])
        p=core.read_jsonl(core.path_of("pending.jsonl"))
        p[0]["record"]["claim"]="Different claim"
        core.write_jsonl(core.path_of("pending.jsonl"),p)
        self.assertEqual(len(core.commit()["skipped"]),1)
        self.assertEqual(core.list_memories(),[])
    def test_duplicate(self):
        self.add()
        a=core.propose(self.rec)
        self.assertEqual(a["action"],"NOOP")
        core.approve([a["approval_id"]])
        self.assertEqual(core.commit()["total"],1)
    def test_same_claim_different_subject(self):
        self.add()
        second=dict(self.rec,subject="Another synthetic subject")
        self.add(second)
        self.add()
        rows={m["subject"]:m for m in core.list_memories()}
        self.assertIsNone(rows[second["subject"]]["last_used_at"])
        self.assertIsNotNone(rows[self.rec["subject"]]["last_used_at"])
    def test_supersede(self):
        self.add()
        a=core.propose(dict(self.rec,claim="Revised synthetic statement"))
        self.assertEqual(a["action"],"SUPERSEDE")
        with self.assertRaises(core.CoreError):core.approve([a["approval_id"]])
        core.approve([a["approval_id"]],yes_supersede=True)
        self.assertEqual(core.commit()["total"],2)
        self.assertEqual(len(core.list_memories("active")),1)
        self.assertEqual(len(core.list_memories("superseded")),1)
    def test_due_review_revoke(self):
        self.add()
        mid=core.due()[0]["memory_id"]
        self.assertEqual(core.review(mid,"pass")["interval_days"],3)
        self.assertEqual(core.due(),[])
        self.assertEqual(core.review(mid,"fail")["interval_days"],1)
        self.assertEqual(core.revoke(mid,"synthetic revision")["status"],"revoked")
        self.assertEqual(core.list_memories("active"),[])
    def test_search(self):
        self.add()
        self.assertEqual(len(core.list_memories(q="retrieval")),1)
        self.assertEqual(core.list_memories(q="unrelated"),[])
    def test_tasks(self):
        with self.assertRaises(core.CoreError):core.create_task("Demo",checks=["single"])
        t=core.create_task("Learn a concept",checks=["Explain formula","Check counterexample"])
        i=t["task_id"]
        self.assertEqual(core.transition(i,"S2")["state"],"S2")
        with self.assertRaises(core.CoreError):core.transition(i,"S5")
        core.transition(i,"S3");core.transition(i,"S4")
        with self.assertRaises(core.CoreError):core.transition(i,"S5")
        self.assertTrue(core.transition(i,"S5",human_signed=True)["human_signed"])
        self.assertEqual(core.transition(i,"S6")["state"],"S6")
    def test_signals(self):
        for _ in range(3):core.log_signal("skill_miss","demo","boundary","synthetic")
        core.log_signal("skill_false_alarm","demo","boundary","synthetic")
        d=core.evolve(threshold=3)
        self.assertEqual(d["skill_defects"][0]["count"],3)
        self.assertEqual(d["false_alarms"][0]["count"],1)
        self.assertEqual(core.evolve(threshold=1)["false_alarms"][0]["count"],1)
    def test_cli(self):
        def cli(*args):
            p=subprocess.run([sys.executable,str(ROOT/"scripts"/"memory.py"),*args],capture_output=True,
                             encoding="utf-8",check=True,timeout=10,env={**os.environ,"PYTHONIOENCODING":"utf-8"})
            return p.stdout
        self.assertIn("初始化完成",cli("init"))
        self.assertIn("apr-0001",cli("propose","--json",str(ROOT/"examples"/"candidate.json")))
        self.assertIn("空",cli("list"))
        self.assertIn("已批准",cli("approve","apr-0001","--approver","demo"))
        self.assertIn("mem-0001",cli("commit"))
        self.assertIn("mem-0001",cli("list"))
        self.assertIn("今日到期",cli("stats"))
if __name__=="__main__":unittest.main()
