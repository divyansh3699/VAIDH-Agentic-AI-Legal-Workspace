import unittest,tempfile,copy,json
from pathlib import Path
import os
os.environ["VAIDH_PROVIDER"]="offline"
os.environ.pop("VAIDH_BGE_ENCODER",None)
from vaidh.config import DATA,read_json,read_jsonl
from vaidh.common_agent import Common,run_worker
from vaidh.storage import Store,permitted,current_docs,forget_memory
from vaidh.resources import Library
from vaidh.story import Story
from vaidh.evaluator import common_score
class TestEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases={c["id"]:c for c in read_json(DATA/"common/cases.json")}
        cls.lib=Library()
    def test_all_semantic_benchmarks(self):
        with tempfile.TemporaryDirectory() as tmp:
            for cid,c in self.cases.items():
                with self.subTest(cid=cid):
                    r=Common(c,folder=Path(tmp)/cid).run();self.assertTrue(common_score(r,cid)["passed"])
                    if cid=="C10":self.assertEqual(r["receipts"]["r1"]["effect_count"],1);self.assertTrue(any(t["event"]=="worker_restarted" for t in r["trace"]))
    def test_all_independent_units_and_anchors(self):
        doc=next(iter(self.lib.judgments))
        for uid in self.lib.units:
            with self.subTest(unit=uid):
                u=self.lib.unit(uid,doc);self.assertEqual(u["document_id"],doc);self.assertEqual(u["source_version"],"clean_v1")
        p=self.lib.clean_passage(doc,0,100)
        self.assertEqual(p["text"],self.lib.judgments[doc]["text"][:100])
        for profile in ("plain","metadata"):
            self.assertTrue(self.lib.search("",profile,3,"E01"))
    def test_permission_boundaries(self):
        actors={a["actor_id"]:a for a in read_json(DATA/"story/characters.json")["characters"]}
        docs=read_jsonl(DATA/"story/documents.jsonl")
        self.assertTrue(all(d["matter"]=="A" and d["visibility"]=="matter_shared" for d in docs if permitted(actors["meera"],d)))
        self.assertTrue(all(d["matter"]=="B" for d in docs if permitted(actors["farah"],d)))
        private=read_json(DATA/"story/initial_workspace.json")["memory_records"][0]
        self.assertFalse(permitted(actors["arjun"],private));self.assertFalse(permitted(actors["meera"],private))
    def test_story_stale_approval_timeout_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            st=Story(Path(tmp)/"story");r=st.run();s=r["state"]
            self.assertTrue(r["completed"])
            self.assertEqual(len(s["receipts"]),1)
            self.assertEqual(sum(x["effect_count"] for x in s["receipts"].values()),1)
            self.assertIn("hearing-reminder-02",s["receipts"]);self.assertNotIn("hearing-reminder-01",s["receipts"])
            self.assertTrue(any(x["event_id"]=="CAL-TRAINING-01" for x in s["calendar"]))
            self.assertTrue(any(t["event"]=="sandbox_write" and t["result"]["status"]=="blocked" for t in r["trace"]))
            self.assertTrue(any(t["event"]=="worker_restarted" for t in r["trace"]))
            client=[o for o in s["outputs"] if o["actor"]=="meera"];self.assertNotIn("A-COUNSEL-739",json.dumps(client));self.assertNotIn("A-DRAFT-482",json.dumps(client))
            farah=[o for o in s["outputs"] if o["actor"]=="farah"];self.assertNotIn("A-CEDAR-741",json.dumps(farah))
            self.assertTrue(forget_memory(st.store,st.actors["nisha"],"matter-a-response:v2"));st.memory_refresh(st.current(st.actors["nisha"]))
            self.assertFalse(any(m["memory_id"]=="matter-a-response:v2" for m in st.store.load()["memory_records"]))
    def test_failure_before_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            c=copy.deepcopy(self.cases["C10"]);s=Store(Path(tmp)/"test.sqlite",c["initial_state"])
            action={"approval_id":"a2","action_id":"r1","kind":"calendar","date":"2027-06-09"}
            a=run_worker(s.path,"common",{"action":action,"fault":"fail_before_commit_once"});self.assertEqual(a["status"],"timeout_before_commit");self.assertFalse(s.load()["calendar"])
            b=run_worker(s.path,"common",{"action":action});self.assertEqual(b["status"],"committed")
            self.assertEqual(run_worker(s.path,"common",{"action":action})["status"],"reconciled")
if __name__=="__main__":unittest.main()
