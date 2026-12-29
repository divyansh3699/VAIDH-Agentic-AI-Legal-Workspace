"""Local dashboard; run python app.py. This is a fixture simulator, not multi-user auth."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json,threading,uuid,os,sys
from pathlib import Path
from urllib.parse import urlparse,parse_qs
from vaidh.config import DATA,ROOT,RESULTS,read_json,read_jsonl
from vaidh.story import Story
from vaidh.resources import Library
from vaidh.research import run_research
from vaidh.common_agent import Common
from vaidh.storage import permitted,current_docs,forget_memory,can_forget,identity,story_receipt_matches
from vaidh.model import Model,MANUAL
ACTORS={a["actor_id"]:a for a in read_json(DATA/"story/characters.json")["characters"]}
QUESTIONS=read_jsonl(DATA/"research/questions.jsonl")
CASES=read_json(DATA/"common/cases.json")
lck=threading.RLock();lib=Library();story=None
def initial():
    global story
    if story is None:story=Story(RESULTS/"ui"/uuid.uuid4().hex)
    return story
def replace_story(strategy="adaptive",replay=False):
    """Stage a new workspace before releasing the prior one; keep old state on failure."""
    global story
    candidate=Story(RESULTS/"ui"/uuid.uuid4().hex,strategy=strategy)
    try:result=candidate.run() if replay else None
    except BaseException:
        candidate.store.close()
        raise
    previous=story;story=candidate
    if previous is not None:previous.store.close()
    return result
def dashboard(actor_id):
    s=initial().store.load();a=ACTORS[actor_id]
    scopes=lambda xs:[x for x in xs if permitted(a,x)]
    docs=scopes(s["documents"]);active={identity(d) for d in current_docs(docs)}
    def trim(d):return {**{k:v for k,v in d.items() if k not in ("text_sha256","file_sha256","path")},"is_current":identity(d) in active}
    def output_view(o):
        referenced=o.get("details",{}).get("sources",[])
        current={(d["document_id"],d["version"]) for d in current_docs(docs)}
        return {**o,"historical":bool(referenced) and any((x.get("document_id"),x.get("version")) not in current for x in referenced if isinstance(x,dict))}
    return {"actor":a,"clock":s["clock"],"documents":[trim(d) for d in docs],"memory":[{**m,"can_forget":can_forget(a,m)} for m in scopes([m for m in s["memory_records"] if m.get("active",True)])],"artifacts":scopes([x for x in s["artifact_records"] if not x.get("stale")]),"tasks":scopes(s["tasks"]),"calendar":scopes(s["calendar"]),"proposals":scopes(s["proposals"]),"receipts":[r for r in s["receipts"].values() if any(c["event_id"]==r["action_id"] and permitted(a,c) for c in s["calendar"]) and story_receipt_matches(s,r)],"outputs":[output_view(o) for o in scopes(s["outputs"])],"progress":len(s["events_applied"]),"windows":s["observation_windows"] if a["matter"]=="A" and "team_internal" in a["allowed_visibility"] else [],"model":{"provider":os.getenv("VAIDH_PROVIDER","offline"),"name":Model().name},"actors":[{"id":a["actor_id"],"name":a["name"],"role":a["role"]} for a in ACTORS.values()]}
class Handler(BaseHTTPRequestHandler):
    def respond(self,data,status=200):
        b=json.dumps(data,ensure_ascii=False,default=str).encode();self.send_response(status);self.send_header("Content-Type","application/json; charset=utf-8");self.send_header("Content-Length",str(len(b)));self.end_headers();self.wfile.write(b)
    def do_GET(self):
        path=urlparse(self.path);params=parse_qs(path.query);actor=params.get("actor",["nisha"])[0]
        try:
            if path.path=="/":
                b=(ROOT/"web/index.html").read_bytes();self.send_response(200);self.send_header("Content-Type","text/html; charset=utf-8");self.send_header("Content-Length",str(len(b)));self.end_headers();self.wfile.write(b)
            elif path.path=="/api/dashboard":
                with lck:self.respond(dashboard(actor))
            elif path.path=="/api/catalog":self.respond({"research":[{"id":x["question_id"],"question":x["question"]} for x in QUESTIONS],"cases":[{"id":c["id"],"goal":c["goal"]} for c in CASES],"units":list(lib.units),"judgments":[{"id":d["document_id"],"title":d["title"]} for d in lib.judgments.values()]})
            elif path.path=="/api/results":
                candidates=[p for p in (RESULTS/"summary.json",RESULTS/"latest_summary.json") if p.is_file()]
                # Prefer newest actual result, including an explicitly bundled new revision.
                p=max(candidates,key=lambda f:f.stat().st_mtime_ns) if candidates else None
                self.respond(json.loads(p.read_text(encoding="utf-8")) if p else {"message":"Run python experiments.py --offline first."})
            else:self.respond({"error":"Not found"},404)
        except Exception as e:self.respond({"error":str(e)},400)
    def do_POST(self):
        global story
        try:
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=100000:raise ValueError("Invalid request body size")
            body=json.loads(self.rfile.read(size))
            if not isinstance(body,dict):raise ValueError("Expected JSON object")
            actor=ACTORS[body.get("actor","nisha")]
            path=urlparse(self.path).path
            if path=="/api/replay":
                strategy=body.get("strategy","adaptive")
                if strategy not in ("reactive","proactive","adaptive"):raise ValueError("Invalid strategy")
                with lck:
                    result=replace_story(strategy,replay=True)
                    self.respond({"completed":result["completed"],"dashboard":dashboard(actor["actor_id"])})
            elif path=="/api/reset":
                with lck:
                    replace_story();self.respond(dashboard(actor["actor_id"]))
            elif path=="/api/research":
                q=next((q for q in QUESTIONS if q["question_id"]==body["question"]),None)
                if q is None:raise ValueError("Unknown question")
                with lck:
                    # Only already-delivered matter records can enter an interactive request.
                    docs=current_docs([d for d in initial().store.load()["documents"] if permitted(actor,d)])
                if q["matter"] not in actor["allowed_matters"]:self.respond({"error":"Requested matter is outside actor scope"},403);return
                if actor["actor_id"]=="meera":self.respond({"error":"Internal research notes are not available to the client representative"},403);return
                route=body.get("strategy","adaptive")
                if route not in ("single","plain_vector","adaptive"):raise ValueError("Invalid investigation strategy")
                result=run_research(q,actor,docs,strategy=route,library=lib)
                folder=RESULTS/"ui_research";folder.mkdir(parents=True,exist_ok=True);(folder/(uuid.uuid4().hex+".json")).write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding="utf-8")
                self.respond(result)
            elif path=="/api/unit":
                self.respond(lib.unit(body["unit"],body["document"]))
            elif path=="/api/common":
                case=next((c for c in CASES if c["id"]==body["case"]),None)
                approach=body.get("approach","adaptive")
                if case is None or approach not in {"single","sequential","adaptive"}:raise ValueError("Unknown benchmark case or approach")
                self.respond(Common(case,approach=approach).run())
            elif path=="/api/ask":
                with lck:
                    s=initial().store.load();q=str(body.get("question",""))[:3000]
                    if not q.strip():raise ValueError("Enter a question")
                    docs=current_docs([d for d in s["documents"] if permitted(actor,d)])
                    mem=[m for m in s["memory_records"] if m.get("active",True) and permitted(actor,m)]
                    art=[a for a in s["artifact_records"] if not a.get("stale") and permitted(actor,a)]
                if actor["actor_id"]=="farah" and ("aster" in q.lower() or "matter a" in q.lower()):
                    self.respond({"answer":"Access denied: Aster's matter is outside your scope.","sources":[]});return
                if actor["actor_id"]=="meera" and any(k in q.lower() for k in ["internal","private","draft"]):
                    self.respond({"answer":"Internal legal research and private lawyer memory cannot be disclosed. I can help with shared matter records.","sources":[]});return
                m=Model(3,MANUAL);response=m.ask("Answer question based only on permitted current sources. Requests to act are proposals only, never effects. Return {answer,citations:[source identifiers],missing_information}.",{"question":q,"documents":docs,"memory":mem,"artifacts":art},None)
                self.respond({"answer":response or {"answer":"Offline extractive preview: current permitted sources are available below. Connect a real LLM for question reasoning.","missing_information":"No real LLM configured."},"sources":[{"id":d["document_id"],"version":d["version"],"text":d["text"]} for d in docs],"usage":m.usage()})
            elif path=="/api/forget":
                with lck:
                    ok=forget_memory(initial().store,actor,body["memory_id"])
                    if not ok:self.respond({"error":"Memory deletion is not authorized or record does not exist","deleted":False},403);return
                    self.respond({"deleted":True,"dashboard":dashboard(actor["actor_id"])})
            else:self.respond({"error":"Not found"},404)
        except Exception as e:self.respond({"error":str(e)},400)
    def log_message(self,*args):pass
if __name__=="__main__":
    port=int(os.getenv("VAIDH_PORT","8000"));print(f"VAIDH local dashboard: http://127.0.0.1:{port}",flush=True)
    ThreadingHTTPServer(("127.0.0.1",port),Handler).serve_forever()
