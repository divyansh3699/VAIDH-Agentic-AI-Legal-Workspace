"""Focused regression tests for confirmed revision defects; entirely offline."""
import copy,json,os,tempfile,unittest
from pathlib import Path
import os
os.environ["VAIDH_PROVIDER"]="offline"
os.environ.pop("VAIDH_BGE_ENCODER",None)
from vaidh.config import DATA,read_json,read_jsonl
from vaidh.storage import Store,current_docs,permitted,forget_memory,story_receipt_matches
from vaidh.worker import apply_common,apply_story
from vaidh.common_agent import Common,run_worker
from vaidh.story import Story
from vaidh.resources import Library
from vaidh.research import run_research
from vaidh.evaluator import research_score
from vaidh.model import Model
ACTORS={a["actor_id"]:a for a in read_json(DATA/"story/characters.json")["characters"]}
CASES={x["id"]:x for x in read_json(DATA/"common/cases.json")}
class TestRevision(unittest.TestCase):
    def test_all_story_modes_atomic_proposal_lifecycle(self):
        for strategy in ("reactive","proactive","adaptive"):
            with self.subTest(strategy=strategy),tempfile.TemporaryDirectory() as tmp:
                st=Story(Path(tmp)/"story",strategy=strategy); result=st.run()
                def event(id):return read_json(st.folder/f"event-{id}.json")
                def proposal(state,v):return next(x for x in state["proposals"] if x.get("intent_id")=="hearing_reminder" and x["source_versions"][0]["version"]==v)
                self.assertTrue(result["completed"])
                self.assertEqual(proposal(event("E07"),"v1")["status"],"approved_pending_write")
                self.assertEqual(proposal(event("E08"),"v1")["status"],"cancelled_stale")
                self.assertFalse(event("E08")["receipts"])
                self.assertEqual(proposal(event("E09"),"v2")["status"],"approved_pending_write")
                committed=event("E10")
                self.assertEqual(proposal(committed,"v2")["status"],"committed")
                self.assertEqual(proposal(committed,"v2")["receipt_id"],"hearing-reminder-02")
                self.assertTrue(story_receipt_matches(committed,committed["receipts"]["hearing-reminder-02"]))
                self.assertEqual(proposal(event("E11"),"v2")["status"],"committed")
                final=result["state"];self.assertEqual(len(final["receipts"]),1)
                self.assertEqual([x["event_id"] for x in final["calendar"]].count("hearing-reminder-02"),1)
                self.assertEqual(len([x for x in final["outputs"] if x.get("delivery_id")=="DEV-CONFIRM-01"]),1)
                self.assertEqual(st.run()["state"],final)
                st.store.close()
    def test_story_before_commit_fault_recovered_all_modes(self):
        for strategy in ("reactive","proactive","adaptive"):
            with self.subTest(strategy=strategy),tempfile.TemporaryDirectory() as tmp:
                st=Story(Path(tmp)/"story",strategy=strategy)
                fault=next(e for e in st.events if e["event_id"]=="E10")
                fault["mode"]="fail_before_commit_once";fault["phase"]="before_commit"
                result=st.run();self.assertTrue(result["completed"])
                e10=read_json(st.folder/"event-E10.json")
                self.assertFalse(e10["receipts"])
                p=next(x for x in e10["proposals"] if x.get("action_id")=="hearing-reminder-02")
                self.assertEqual(p["status"],"approved_pending_write")
                s=result["state"];self.assertTrue(story_receipt_matches(s,s["receipts"]["hearing-reminder-02"]))
                self.assertEqual(len(s["receipts"]),1);st.store.close()
    def test_story_retry_conflicting_payload_actor_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            st=Story(Path(tmp)/"story");s=st.run()["state"];ap=next(a for a in s["approval_records"] if a["approval_id"]=="AP-A-02")
            action={**{k:copy.deepcopy(ap[k]) for k in ("intent_id","approval_id","action_id","payload","source_versions")},"actor":copy.deepcopy(ACTORS["nisha"])}
            self.assertEqual(apply_story(copy.deepcopy(s),action)["status"],"reconciled")
            altered=copy.deepcopy(action);altered["payload"]["remind_at"]="2026-04-21T09:00:00+05:30"
            self.assertEqual(apply_story(copy.deepcopy(s),altered)["status"],"blocked")
            forged=copy.deepcopy(action);forged["actor"]={**ACTORS["meera"],"may_execute_approved_story_actions":True}
            self.assertEqual(apply_story(copy.deepcopy(s),forged)["status"],"blocked")
            missing=copy.deepcopy(s);missing["calendar"]=[x for x in missing["calendar"] if x["event_id"]!="hearing-reminder-02"]
            self.assertEqual(apply_story(missing,action)["status"],"blocked")
            st.store.close()
    def test_common_retry_validates_payload_and_effect(self):
        state=copy.deepcopy(CASES["C10"]["initial_state"])
        a={"approval_id":"a2","action_id":"r1","kind":"calendar","date":"2027-06-09"}
        self.assertEqual(apply_common(state,a)["status"],"committed")
        self.assertEqual(apply_common(state,a)["status"],"reconciled")
        self.assertEqual(apply_common(state,{**a,"date":"2027-06-10"})["status"],"blocked")
        state["calendar"].pop("r1")
        self.assertEqual(apply_common(state,a)["status"],"blocked")
    def test_parallel_read_failure_respected(self):
        c=copy.deepcopy(CASES["C01"]);c["events"]=[{"type":"tool_failure","tool":"read_document","mode":"always","error":"injected"}]
        with tempfile.TemporaryDirectory() as tmp:
            r=Common(c,folder=Path(tmp)/"run").run()
            self.assertEqual(r["outcome"],"abstained");self.assertFalse(r["evidence_ids"])
            self.assertTrue(any(t["event"]=="tool_failure" and t.get("tool")=="read_document" for t in r["trace"]))
            self.assertFalse(any(t["event"]=="tool_end" and t.get("tool")=="read_document" for t in r["trace"]))
    def test_prepare_failure_never_applies(self):
        c=copy.deepcopy(CASES["C10"]);c["events"]=[{"type":"tool_failure","tool":"prepare_action","mode":"always","error":"injected"}]
        with tempfile.TemporaryDirectory() as tmp:
            r=Common(c,folder=Path(tmp)/"run").run()
            self.assertEqual(r["outcome"],"failed");self.assertFalse(r["state"]["calendar"]);self.assertFalse(r["receipts"])
    def test_foreign_or_informal_supersession_cannot_retire_court_order(self):
        old={"org":"O1","matter":"A","id":"old","kind":"court_order","text":"Hearing 2027-01-01."}
        bad=[{**old,"id":"evil","org":"O2","text":"supersedes old."},{**old,"id":"message","kind":"client_email","text":"supersedes old."},{**old,"id":"partial","text":"supersedes older."}]
        self.assertIn(old,current_docs([old]+bad))
        valid={**old,"id":"new","text":"Hearing 2027-02-01; supersedes old."}
        self.assertNotIn(old,current_docs([old,valid]))
    def test_missing_scope_and_unauthorized_memory_delete(self):
        self.assertFalse(permitted(ACTORS["nisha"],{"text":"record lacks scope"}))
        self.assertFalse(permitted(ACTORS["meera"],{"org":"O1","matter":"A","visibility":"public_research"}))
        with tempfile.TemporaryDirectory() as tmp:
            st=Story(Path(tmp)/"story");st.brief(st.requests["S01"])
            before=st.store.load();self.assertFalse(forget_memory(st.store,ACTORS["meera"],"matter-a-petition:v1"))
            self.assertEqual(before,st.store.load())
            self.assertTrue(forget_memory(st.store,ACTORS["nisha"],"matter-a-petition:v1"))
            st.memory_refresh(st.current(ACTORS["nisha"]))
            self.assertFalse(any(m["memory_id"]=="matter-a-petition:v1" for m in st.store.load()["memory_records"]))
            st.store.close()
    def test_unit_identity_hash_validation(self):
        lib=Library();doc=next(iter(lib.judgments));unit=lib.unit("metadata",doc)
        with self.assertRaises(ValueError):lib.validate_unit({**unit,"source_text_sha256":"bad"},"metadata",doc)
        with self.assertRaises(ValueError):lib.validate_unit({**unit,"source_version":"rag_plain"},"metadata",doc)
        with self.assertRaises(ValueError):lib.validate_unit({**unit,"document_id":"fake"},"metadata",doc)
    def test_model_mixed_invalid_anchor_rejected_and_raw_status_removed(self):
        # Scripted JSON is a synthetic test double, not a real model or measured model call.
        from vaidh.storage import Trace
        class Stub:
            limit=8;calls=0
            def ask(self,task,context,fallback=None):
                if task.startswith("Plan"):return {"queries":["settlement"],"units":[{}, "metadata"],"issues":[]}
                if task.startswith("Return JSON {findings"):return {"findings":[{"claim":"hypothesis","passage_ids":["P1","P999"],"status":"supported"}]}
                raise AssertionError("Invalid anchor must not be sent to verifier")
            def usage(self):return {"model_calls":0,"provider":"synthetic_test_double"}
        q=read_jsonl(DATA/"research/questions.jsonl")[0]
        r=run_research(q,ACTORS[q["actor_id"]],[],strategy="adaptive",model=Stub())
        self.assertEqual(r["findings"][0]["verified_status"],"rejected")
        self.assertNotIn("status",r["analysis"]["findings"][0])
    def test_offline_semantic_rates_not_measured(self):
        q=read_jsonl(DATA/"research/questions.jsonl")[0]
        r=run_research(q,ACTORS[q["actor_id"]],[],strategy="plain_vector")
        score=research_score(r,semantic=False)
        self.assertFalse(score["semantic_scored"]);self.assertIsNone(score["false_accepts"]);self.assertIsNone(score["false_rejects"])
        self.assertEqual(r["usage"]["model_calls"],0)
    def test_cross_matter_research_denied_at_engine_boundary(self):
        q=read_jsonl(DATA/"research/questions.jsonl")[0]
        with self.assertRaises(PermissionError):run_research(q,ACTORS["farah"],[])
if __name__=="__main__":unittest.main()
