"""Offline regressions; provider payloads are synthetic mocks, not actual inference."""
import os,sys,json,copy,tempfile,subprocess,unittest,io
from pathlib import Path
from unittest.mock import patch
from vaidh.config import ROOT,DATA,read_json,read_jsonl
from vaidh.model import Model
from vaidh.resources import Library
from vaidh.research import run_research
from vaidh.worker import apply_story
ACTORS={a["actor_id"]:a for a in read_json(DATA/"story/characters.json")["characters"]}
Q=read_jsonl(DATA/"research/questions.jsonl")[0]
def offline_env(path):
    env={**os.environ,"VAIDH_PROVIDER":"offline","VAIDH_RESULTS":str(path),"LC_ALL":"C","PYTHONUTF8":"0","PYTHONCOERCECLOCALE":"0"}
    for k in ("OPENAI_API_KEY","GEMINI_API_KEY","VAIDH_BGE_ENCODER","PYTHONIOENCODING"):env.pop(k,None)
    return env
class TestHardening(unittest.TestCase):
    def test_external_results_and_non_utf8_cli(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/"separate"/"results"
            env=offline_env(out)
            # Check both prior reproduction failures without network/provider access.
            script="from experiments import Experiment; from pathlib import Path; e=Experiment(); assert Path(e.summary['run_folder']).is_dir()"
            a=subprocess.run([sys.executable,"-c",script],cwd=ROOT,env=env,capture_output=True,timeout=30)
            self.assertEqual(a.returncode,0,a.stderr.decode(errors="replace"))
            for args in (["replay.py","--strategy","adaptive"],["research_cli.py","R01","--strategy","single"]):
                r=subprocess.run([sys.executable,*args],cwd=ROOT,env=env,capture_output=True,timeout=60)
                self.assertEqual(r.returncode,0,r.stderr.decode(errors="replace"))
                j=json.loads(r.stdout)
                self.assertEqual(j["usage"]["model_calls"],0)
                if "completed" in j:self.assertTrue(j["completed"]);self.assertEqual(j["events"],16)
                else:self.assertTrue(Path(j["saved"]).is_file())
    def test_tampered_clean_passages_never_publish(self):
        class CorruptLibrary(Library):
            def relevant_passages(self,*args,**kw):
                return [{**p,"text":"FAKE UNVERIFIED CONTENT"} for p in super().relevant_passages(*args,**kw)]
        lib=CorruptLibrary()
        with patch.dict(os.environ,{"VAIDH_PROVIDER":"offline"}):
            r=run_research(Q,ACTORS[Q["actor_id"]],[],strategy="single",library=lib)
        self.assertFalse(r["passages"]);self.assertFalse(r["findings"])
        self.assertTrue(any(t["event"]=="invalid_source_anchor" for t in r["trace"]))
    def test_irrelevant_lexical_search_abstains(self):
        self.assertEqual(Library().search("zzzaabbxyqnovocabularyzz","plain",5),[])
    def test_worker_stale_commit_history_and_intent(self):
        # Use saved state of the original full replay as reproducible fixture (no rerun necessary).
        path=ROOT/"results/story/adaptive-90ff827a/final.json"
        state=read_json(path)["state"]
        ap=next(a for a in state["approval_records"] if a["approval_id"]=="AP-A-02")
        action={**{k:copy.deepcopy(ap[k]) for k in ("intent_id","approval_id","action_id","payload","source_versions")},"actor":ACTORS["nisha"]}
        self.assertEqual(apply_story(copy.deepcopy(state),{**action,"intent_id":"foreign"})["status"],"blocked")
        s=copy.deepcopy(state);p=next(p for p in s["proposals"] if p.get("action_id")==action["action_id"]);p.pop("receipt_id")
        self.assertEqual(apply_story(s,action)["status"],"reconciled");self.assertEqual(p["receipt_id"],action["action_id"])
        d=next(d for d in s["documents"] if d["document_id"]=="matter-a-court-notice" and d["version"]=="v2")
        s["documents"].append({**d,"version":"v3","supersedes":"v2"})
        p["status"]="committed_source_superseded"
        self.assertEqual(apply_story(s,action)["status"],"blocked");self.assertEqual(p["status"],"committed_source_superseded")
        self.assertEqual(len(s["receipts"]),1)
    def test_offline_never_invokes_transport(self):
        with patch.dict(os.environ,{"VAIDH_PROVIDER":"offline","VAIDH_USD_INPUT_PER_MILLION":"bad","VAIDH_USD_OUTPUT_PER_MILLION":"bad"}),patch("urllib.request.urlopen",side_effect=AssertionError("No provider call allowed")) as call:
            m=Model();self.assertEqual(m.ask("test",{},{"fallback":True}),{"fallback":True});call.assert_not_called()
            self.assertEqual(m.usage()["cost"],0);self.assertEqual(m.calls,0)
    def test_ollama_transport_mock_and_bad_json(self):
        # No keys, network or live model: the HTTP call is intercepted in-process.
        env={"VAIDH_PROVIDER":"ollama","VAIDH_MODEL":"fixture-model","VAIDH_BASE_URL":"http://127.0.0.1:11434/v1","VAIDH_USD_INPUT_PER_MILLION":"bad","VAIDH_USD_OUTPUT_PER_MILLION":"1"}
        with patch.dict(os.environ,env,clear=True):
            payload={"choices":[{"message":{"content":"{\"ready\":true}"}}],"usage":{"prompt_tokens":2,"completion_tokens":1}}
            with patch("urllib.request.urlopen",return_value=io.BytesIO(json.dumps(payload).encode())) as fake:
                m=Model(1);self.assertTrue(m.ask("probe",{})["ready"])
                req=fake.call_args.args[0]
                self.assertEqual(req.full_url,"http://127.0.0.1:11434/v1/chat/completions")
                self.assertFalse(req.has_header("Authorization"));self.assertEqual(m.usage()["input_tokens"],2);self.assertIsNone(m.usage()["cost"])
                self.assertEqual(m.successful_calls,1)
            payload["choices"][0]["message"]["content"]="[]"
            with patch("urllib.request.urlopen",return_value=io.BytesIO(json.dumps(payload).encode())) as fake:
                m=Model(1);self.assertIsNone(m.ask("probe",{}));self.assertEqual(m.errors,1);self.assertEqual(m.successful_calls,0)
if __name__=="__main__":unittest.main()
