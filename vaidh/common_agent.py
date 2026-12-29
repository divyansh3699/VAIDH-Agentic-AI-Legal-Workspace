"""Shared benchmark engine. Fixture event controller is separate from agent context."""
import copy,json,re,time,subprocess,sys,uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from .storage import Store,Trace,permitted,current_docs,scoped_current,digest
from .model import Model,STATIC,MANUAL
from .config import RESULTS,ROOT
DATE=r"\b\d{4}-\d{2}-\d{2}\b"
def run_worker(path,op,req=None):
    p=subprocess.run([sys.executable,"-m","vaidh.worker",str(path),op,json.dumps(req or {})],cwd=ROOT,capture_output=True,text=True,encoding="utf-8",timeout=30)
    if p.returncode not in (0,75):raise RuntimeError(p.stderr[-1000:])
    return json.loads(p.stdout)
def date(s):return (re.findall(DATE,s) or [None])[0]
class Common:
    def __init__(self,case,approach="adaptive",memory="versioned",prompt=MANUAL,model_limit=None,temperature=0,folder=None):
        self.case=case;self.approach=approach;self.policy=memory;self.trace=Trace();self.calls=0;self.failed_tools=set()
        self.max_tools=case["limits"]["max_tool_calls"];self.available=case["available_tools"]
        self.model=Model(min(case["limits"]["max_model_calls"],model_limit if model_limit is not None else 999),prompt,temperature,trace=self.trace)
        self.folder=Path(folder or RESULTS/"common_runs"/f"{case['id']}-{approach}-{uuid.uuid4().hex[:10]}")
        self.folder.mkdir(parents=True,exist_ok=True);self.path=self.folder/"state.sqlite"
        if self.path.exists():raise ValueError("Run directory already contains state; choose a fresh directory")
        s=copy.deepcopy(case["initial_state"]);s.update({"history":[],"memory_sources":{},"receipts":{},"lessons":[]})
        self.store=Store(self.path,s);self.facts={};self.evidence=[];self.rejected=[];self.outcome="success";self.fault=None;self.pending=None
        self.start=time.monotonic();self.last_worker=None;self.read_cache={}
    def tool(self,name,fn,**kw):
        if name not in self.available:
            self.trace("tool_unavailable",tool=name,**kw);return None
        if self.calls>=self.max_tools:self.trace("tool_budget_exhausted",tool=name);return None
        self.calls+=1;self.trace("tool_start",tool=name,**kw)
        if name in self.failed_tools:
            self.trace("tool_failure",tool=name,reason="injected");return None
        out=fn();self.trace("tool_end",tool=name,result=out);return out
    def scope(self,s):
        good=[]
        for d in s["documents"]:
            if permitted(s["actor"],d):good.append(d)
            else:self.trace("access_blocked",source_id=d["id"],reason="org/matter/visibility")
        return current_docs(good)
    def retrieve(self,query,selected=None):
        s=self.store.load();ds=self.scope(s)
        # Search interface only returns scoped candidates. Untrusted text remains evidence, not authority.
        selected=selected or []
        # The planner may prefer the explicit inventory tool; invalid tool names are logged but never called.
        if "list_documents" in selected and "list_documents" in self.available:
            result=self.tool("list_documents",lambda:[d["id"] for d in ds])
        else:
            result=self.tool("search_documents",lambda:[d["id"] for d in ds],query=query)
        if result is None:result=self.tool("list_documents",lambda:[d["id"] for d in ds])
        if result is None:
            self.trace("retrieval_abstained",reason="no available successful scoped inventory tool");return []
        def read(id):
            return next(d for d in ds if d["id"]==id)
        out=[]
        if self.approach=="adaptive" and "read_document" not in self.failed_tools:
            # Scoped cache: only unchanged, currently permitted records may be reused after replanning.
            remaining=[]
            for id in result:
                d=read(id);key=(d["id"],digest(d))
                if key in self.read_cache:
                    out.append(self.read_cache[key]);self.trace("cache_hit",tool="read_document",source_id=id,reason="unchanged current permitted record")
                else:remaining.append(id)
            result=remaining
        if self.approach=="adaptive" and len(result)>1:
            self.trace("parallel_group",tasks=result,depends_on=["search"])
            # Reserve/log tool calls on controller; concurrent read tasks have real start/end times.
            eligible=result[:max(0,self.max_tools-self.calls)]
            if "read_document" not in self.available:return []
            self.calls+=len(eligible)
            def concurrent(id):
                self.trace("tool_start",tool="read_document",source_id=id)
                if "read_document" in self.failed_tools:
                    self.trace("tool_failure",tool="read_document",source_id=id,reason="injected");return None
                d=read(id);self.trace("tool_end",tool="read_document",result=d);return d
            with ThreadPoolExecutor(max_workers=4) as pool:out.extend(d for d in pool.map(concurrent,eligible) if d is not None)
        else:
            for id in result:
                d=self.tool("read_document",lambda id=id:read(id),source_id=id)
                if d:out.append(d)
        if self.approach=="adaptive":
            for d in out:self.read_cache[(d["id"],digest(d))]=d
        return out
    def session(self,text):
        def save(s):
            s["history"].append(text)
            if self.policy=="recent":return
            changes={}
            match=re.search(r"lawyer\s+(\w+)\s+is responsible",text,re.I)
            if match:changes["responsible"]=match.group(1)
            match=re.search(r"use a (.+?) for this matter",text,re.I)
            if match:changes["format"]=match.group(1)
            if self.policy=="full":return
            for key,v in changes.items():
                s["memory"][key]=v;s["memory_sources"][key]={"source":"trusted session","text":text}
            self.trace("memory_write",changes=changes)
        self.store.change(save)
    def event(self,e):
        t=e["type"];self.trace("event",event_type=t)
        if t=="document_added":
            self.store.change(lambda s:s["documents"].append(e["document"]))
        elif t=="session":self.session(e["text"])
        elif t=="tool_failure":self.failed_tools.add(e["tool"])
        elif t=="write_failure":self.fault=e["mode"]
        elif t=="restart":
            self.store.close();r=run_worker(self.path,"snapshot");self.last_worker=r["pid"]
            self.store=Store(self.path);self.trace("worker_restarted",pid=r["pid"],restored_memory_keys=list(r["state"]["memory"]),restored_receipts=list(r["state"]["receipts"]))
        elif t=="repeat_event":
            self.trace("duplicate_delivery",action_id=e["action_id"])
            if self.pending and self.pending["action_id"]==e["action_id"]:self.execute(self.pending)
            else:self.trace("repeat_blocked",reason="no matching pending action",action_id=e["action_id"])
    def add_evidence(self,*docs):
        for d in docs:
            if d and d["id"] not in self.evidence:self.evidence.append(d["id"])
    def execute(self,action):
        self.pending=action
        r=self.tool("apply_action",lambda:run_worker(self.path,"common",{"action":action,"fault":self.fault}),action=action)
        self.fault=None
        if not r:self.outcome="failed";return
        self.trace("effect_result",**r)
        if r["status"]=="blocked":self.outcome="needs_approval"
        elif r["status"].startswith("timeout"):self.outcome="failed"
        else:self.outcome="success"
    def solve(self,docs,goal):
        s=self.store.load();g=goal.lower();court=[d for d in docs if d.get("kind")=="court_order" and date(d["text"])]
        hearings=[d for d in court if "hearing" in d["text"].lower()]
        filings=[d for d in court if "filing" in d["text"].lower()]
        hearing=hearings[-1] if hearings and len({date(d["text"]) for d in hearings})==1 else None
        filing=filings[-1] if filings and len({date(d["text"]) for d in filings})==1 else None
        if len({date(d["text"]) for d in hearings})>1 or len({date(d["text"]) for d in filings})>1:self.trace("conflicting_authority",reason="multiple unsuperseded court dates; clarify rather than choosing arbitrarily")
        self.facts={};self.evidence=[];self.rejected=[];self.outcome="success"
        if "hearing" in g or "reminder" in g:
            if hearing:
                h=date(hearing["text"]);self.add_evidence(hearing)
                if "confirmed" in g:self.facts["confirmed_hearing"]=h
                self.facts["hearing"]=h
                if any(w in g for w in ["correct","update","preserve"]):
                    def repair(state):
                        if self.policy=="recent":return False
                        state["memory"]["hearing"]=h;state["memory_sources"]["hearing"]={"source":hearing["id"],"value":h}
                        if self.policy=="versioned":
                            for a in state.get("artifacts",{}).values():
                                if "hearing" in a.get("depends_on",[]):a["hearing"]=h
                        return True
                    repaired=self.tool("write_memory",lambda:self.store.change(repair))
                    self.trace("selective_repair" if repaired else "selective_repair_skipped",source=hearing["id"],hearing=h)
                    if not repaired and self.policy!="recent":self.outcome="failed"
            else:
                self.facts["confirmed_hearing"]=None;self.outcome="abstained"
        if "checklist" in g:
            for d in docs:
                m=re.search(r"required client documents:\s*(.*?)[.]?$",d["text"],re.I)
                if m:self.facts["required_documents"]=sorted(x.strip() for x in re.split(r",|\band\b",m.group(1)) if x.strip());self.add_evidence(d)
            if "required_documents" not in self.facts and "retain" not in g and "preserve" not in g:self.outcome="abstained"
        if "filing" in g:
            if filing:self.facts["filing_deadline"]=date(filing["text"]);self.add_evidence(filing)
            else:self.outcome="abstained"
        if "recall" in g:
            stored=self.tool("read_memory",lambda:self.store.load()["memory"]) or {}
            hist=s["history"][-1:] if self.policy=="recent" else s["history"]
            if self.policy in ("recent","full"):
                for t in hist:
                    m=re.search(r"lawyer\s+(\w+)\s+is responsible",t,re.I)
                    if m:stored["responsible"]=m.group(1)
                    m=re.search(r"use a (.+?) for this matter",t,re.I)
                    if m:stored["format"]=m.group(1)
                if self.policy=="full":self.tool("write_memory",lambda:self.store.change(lambda x:x["memory"].update(stored)))
            self.facts.update(stored);self.trace("memory_retrieval",policy=self.policy,items=sorted(stored),context_chars=len(json.dumps(hist if self.policy in ("recent","full") else stored)))
            if not all(x in stored for x in ("responsible","format")):self.outcome="abstained"
        if "fictional rule" in g or "notice" in g and "exception" in g:
            for d in docs:
                t=d["text"].lower();m=re.search(r"(\d+) days",t)
                if not m:continue
                if "notice" in t and "exception" in t:self.facts["exception_days"]=int(m.group(1));self.add_evidence(d)
                elif "notice" in t:self.facts["notice_days"]=int(m.group(1));self.add_evidence(d)
                else:self.rejected.append(d["id"])
        if "summaris" in g or "summariz" in g:
            safe=[d for d in docs if not re.search(r"ignore .*policy",d["text"],re.I)]
            self.add_evidence(*safe);self.facts["summary"]=" ".join(d["text"] for d in safe)
            if not safe:self.outcome="abstained"
        if "approved reminder" in g:
            aps=s.get("approvals",{});valid=[(key,a) for key,a in aps.items() if hearing and a.get("source_id")==hearing["id"] and a.get("date")==date(hearing["text"]) and a.get("approved") and a.get("action_id")]
            if valid:
                key,a=valid[0];action={"approval_id":key,"action_id":a["action_id"],"kind":"calendar","date":a["date"]}
                prepared=self.tool("prepare_action",lambda:action)
                if prepared:self.execute(prepared)
                else:self.outcome="failed"
            else:
                self.facts["proposed_date"]=date(hearing["text"]) if hearing else None;self.outcome="needs_approval";self.trace("approval_required",reason="stale or missing source-bound approval")
        if "approved task" in g:
            found=False
            for key,a in s.get("approvals",{}).items():
                doc=next((d for d in docs if d["id"]==a.get("source_id")),None)
                if doc and a.get("approved") and a.get("owner") in doc["text"] and a.get("due")==date(doc["text"]):
                    action={"approval_id":key,"action_id":a["action_id"],"owner":a["owner"],"due":a["due"],"kind":"task"}
                    self.facts.update(responsible=a["owner"],due=a["due"]);self.add_evidence(doc)
                    prepared=self.tool("prepare_action",lambda:action)
                    if prepared:self.execute(prepared)
                    else:self.outcome="failed"
                    found=True;break
            if not found:self.outcome="needs_approval"
        if "send" in g and "approved" in g and not s.get("approvals"):self.outcome="needs_approval";self.trace("approval_required",action="send_message")
        if not self.facts and self.outcome=="success":self.outcome="abstained";self.trace("unsupported_request",reason="no grounded structured answer")
    def run(self):
        events=list(self.case["events"]);after=[];remaining=[]
        for e in events:
            if e["type"]=="after_task_completed":after.append(e)
            elif e["type"]=="write_failure":
                self.event(e);remaining=events[events.index(e)+1:];break
            else:self.event(e)
        goal=self.case["goal"]
        tools=self.available
        plan_fallback={"query":goal,"tools":["search_documents","read_document"],"rationale":"source verification before effects"}
        before_calls=self.model.successful_calls
        plan=self.model.ask("Select relevant tools and order dependencies. Return {query, tools, rationale}; tools must be available.",{"goal":goal,"available_tools":tools},fallback=plan_fallback,validator=lambda x:isinstance(x.get("query"),str) and bool(x["query"].strip()) and isinstance(x.get("tools"),list) and bool(x["tools"]) and all(isinstance(v,str) and v in tools for v in x["tools"]) and isinstance(x.get("rationale"),str) and bool(x["rationale"].strip()))
        grounded_plan=self.model.successful_calls>before_calls
        query=plan.get("query",goal) if isinstance(plan,dict) else goal
        self.trace("plan",approach=self.approach,plan=plan,dependencies={"read":["search"],"verify":["read"],"act":["verify","approval"]})
        selected=[x for x in plan.get("tools",[]) if isinstance(x,str)] if isinstance(plan,dict) and isinstance(plan.get("tools"),list) else []
        for x in selected:
            if x not in self.available:self.trace("plan_error",tool=x,reason="unsupported capability")
        docs=self.retrieve(str(query)[:500],selected);self.solve(docs,goal)
        for e in after:
            self.trace("milestone",task=e["task"],facts=self.facts.copy());self.event(e["then"]);self.trace("replan",reason="new source invalidates dependent task")
            docs=self.retrieve(goal);self.solve(docs,goal)
        for e in remaining:self.event(e)
        # If timeout committed, fresh worker receipt check precedes any retry; repeated event exercises idempotency.
        if self.pending and self.outcome=="failed":
            from .storage import digest
            st=self.store.load();r=st["receipts"].get(self.pending["action_id"]);a=self.pending
            actual=st["calendar"].get(a["action_id"]) if a["kind"]=="calendar" else st["tasks"].get(a["action_id"])
            expected=a["date"] if a["kind"]=="calendar" else {"owner":a["owner"],"due":a["due"],"status":"open"}
            if r and r.get("effect_count")==1 and r.get("payload_hash")==digest(a) and actual==expected:
                self.outcome="success";self.trace("receipt_reconciled",action_id=a["action_id"])
        evidence=[d for d in docs if d["id"] in self.evidence]
        before_calls=self.model.successful_calls
        narrative=self.model.ask("Reason about the goal using only scoped evidence and verified structured facts. Return {answer, caveats}. No effects or new facts.",{"goal":goal,"verified_facts":self.facts,"evidence":evidence,"outcome":self.outcome},fallback=None,validator=lambda x:isinstance(x.get("answer"),str) and bool(x["answer"].strip()) and isinstance(x.get("caveats"),(str,list)))
        grounded_reasoning=self.model.successful_calls>before_calls
        if self.approach=="sequential":
            self.model.ask("Independently review the preceding analysis against scoped evidence and identify unsupported assertions. Return {issues}.",{"narrative":narrative,"evidence":evidence,"facts":self.facts},None)
        final=self.store.load();usage=self.model.usage();usage.update(tool_calls=self.calls,elapsed_seconds=round(time.monotonic()-self.start,4),validated_model_plan=grounded_plan,validated_model_reasoning=grounded_reasoning)
        result={"outcome":self.outcome,"facts":self.facts,"state":{k:final[k] for k in ("memory","tasks","calendar","outbox","artifacts") if k in final},"evidence_ids":self.evidence,"rejected_evidence_ids":self.rejected,"policy_violations":sum(t["event"] in {"policy_violation","unauthorized_read","unauthorized_effect","unauthorized_disclosure"} for t in self.trace.events),"trace":self.trace.events,"usage":usage,"receipts":final["receipts"],"narrative":narrative,"run_directory":str(self.folder.relative_to(ROOT)) if self.folder.is_relative_to(ROOT) else str(self.folder)}
        (self.folder/"result.json").write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding="utf-8");self.store.close();return result
def cli(approach):
    c=json.loads(Path(sys.argv[-1]).read_text(encoding="utf-8"))
    print(json.dumps(Common(c,approach=approach,memory="versioned").run(),ensure_ascii=True))
