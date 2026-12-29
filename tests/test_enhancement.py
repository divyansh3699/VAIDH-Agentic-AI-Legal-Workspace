"""New offline regressions. Synthetic mock responses only; no real provider calls."""
import os,json,io,unittest,tempfile
from pathlib import Path
from unittest.mock import patch
from vaidh.config import DATA,read_json,read_jsonl
from vaidh.resources import Library
from vaidh.research import run_research
from vaidh.model import Model
from vaidh.storage import Trace
from vaidh.evaluator import research_score
from vaidh.common_agent import Common
ACTORS={a["actor_id"]:a for a in read_json(DATA/"story/characters.json")["characters"]}
QUESTIONS=read_jsonl(DATA/"research/questions.jsonl")
DOCS=read_jsonl(DATA/"story/documents.jsonl")
class TestEnhancement(unittest.TestCase):
    def test_expanded_retrieval_bounded_and_clean(self):
        lib=Library()
        for q in QUESTIONS[:2]:
            with self.subTest(question=q["question_id"]),patch.dict(os.environ,{"VAIDH_PROVIDER":"offline","VAIDH_RESEARCH_CONTEXT_CHARS":"54000"}):
                docs=[d for d in DOCS if d["document_id"]+":"+d["version"] in q["context_versions"]]
                r=run_research(q,ACTORS[q["actor_id"]],docs,library=lib)
                self.assertLessEqual(len(r["passages"]),40)
                self.assertLessEqual(r["selected_passage_chars"],54000)
                self.assertLessEqual(len(set(p["document_id"] for p in r["passages"])),10)
                self.assertTrue(r["selected_passage_ids"])
                for p in r["passages"]:lib.validate_passage(p)
                self.assertTrue(all(f["verified_status"]=="extract_only" for f in r["findings"]))
                sc=research_score(r);self.assertFalse(sc["semantic_scored"])
                self.assertGreaterEqual(sc["evidence_covered"],4)
                self.assertLessEqual(sc["selected_evidence_covered"],sc["evidence_covered"])
    def test_context_budget_and_no_model(self):
        q=QUESTIONS[0]
        with patch.dict(os.environ,{"VAIDH_PROVIDER":"offline","VAIDH_RESEARCH_CONTEXT_CHARS":"4000"}),patch("urllib.request.urlopen",side_effect=AssertionError("provider call forbidden")) as tr:
            r=run_research(q,ACTORS[q["actor_id"]],[])
            self.assertLessEqual(r["selected_passage_chars"],4000)
            self.assertEqual(r["usage"]["model_calls"],0);tr.assert_not_called()
            self.assertEqual(r["analysis"]["analysis_source"],"deterministic_extract_fallback")
    def test_model_contract_rejects_wrong_json(self):
        # Intercept every transport; no endpoint accessed or key required.
        data={"choices":[{"message":{"content":json.dumps({"irrelevant":True})}}],"usage":{"prompt_tokens":4,"completion_tokens":3}}
        trace=Trace()
        with patch.dict(os.environ,{"VAIDH_PROVIDER":"ollama"},clear=True),patch("urllib.request.urlopen",return_value=io.BytesIO(json.dumps(data).encode())):
            m=Model(1,trace=trace)
            self.assertEqual(m.ask("Return {ready:true}",{},{"fallback":True},validator=lambda x:x.get("ready") is True),{"fallback":True})
            self.assertEqual(m.successful_calls,0);self.assertEqual(m.errors,1)
            self.assertTrue(any(t["event"]=="model_contract_error" for t in trace.events))
    def test_complete_common_mock_contract_and_offline_unqualified(self):
        case=read_json(DATA/"common/cases.json")[0]
        def response(value):
            return io.BytesIO(json.dumps({"choices":[{"message":{"content":json.dumps(value)}}],"usage":{"prompt_tokens":4,"completion_tokens":3}}).encode())
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{"VAIDH_PROVIDER":"ollama"},clear=True),patch("urllib.request.urlopen",side_effect=[response({"query":"hearing","tools":["search_documents","read_document"],"rationale":"read current notice"}),response({"answer":"Based on supplied evidence","caveats":[]})]):
            r=Common(case,folder=Path(tmp)/"mock").run();self.assertTrue(r["usage"]["validated_model_plan"]);self.assertTrue(r["usage"]["validated_model_reasoning"])
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{"VAIDH_PROVIDER":"offline"}):
            r=Common(case,folder=Path(tmp)/"offline").run();self.assertFalse(r["usage"]["validated_model_plan"]);self.assertFalse(r["usage"]["validated_model_reasoning"])
if __name__=="__main__":unittest.main()
