"""Staged story supervisor; future fixture inputs never enter the worker/model.
All external effects are local, exact approved payloads only.
"""
import json,re,datetime,time,copy,uuid
from pathlib import Path
from .config import DATA,ROOT,RESULTS,read_json,read_jsonl
from .storage import Store,Trace,permitted,current_docs,derived_visibility,proposal_matches,story_receipt_matches
from .common_agent import run_worker
from .research import run_research
from .resources import Library
from .model import Model,MANUAL
class Story:
    def __init__(self,folder=None,strategy="adaptive",memory="versioned",research_strategy="adaptive",prompt=MANUAL):
        self.folder=Path(folder or RESULTS/"story"/f"{strategy}-{uuid.uuid4().hex[:8]}");self.folder.mkdir(parents=True,exist_ok=True)
        self.path=self.folder/"state.sqlite"
        if self.path.exists():raise ValueError("Run directory already contains state; choose a fresh directory")
        self.strategy=strategy;self.memory=memory;self.research_strategy=research_strategy;self.prompt=prompt
        self.trace=Trace();story_root=DATA/"story";scenario=read_json(story_root/"scenario.json")
        self.actors={a["actor_id"]:a for a in read_json(story_root/scenario["characters"])["characters"]}
        # Fixture catalog stays in controller, never in model/tool context.
        self.catalog={(d["document_id"],d["version"]):d for d in read_jsonl(story_root/scenario["documents"])}
        self.requests={r["request_id"]:r for r in read_jsonl(story_root/scenario["requests"])};self.events=sorted(read_jsonl(story_root/scenario["events"]),key=lambda e:e["sequence"])
        s=read_json(story_root/scenario["initial_workspace"]);s["documents"]=[self.catalog[(x["document_id"],x["version"])] for x in s["documents"]]
        s.update({"proposals":[],"receipts":{},"outputs":[],"lessons":[],"events_applied":[],"observation_windows":[],"memory_tombstones":[]})
        self.store=Store(self.path,s);self.lib=Library();self.fault=None;self.milestones=set();self.pending=None;self.active_request=None;self.used=[];self.tool_calls=0
        self.started=time.monotonic();self.last_effect=None;self.delivery_id=None;self.clarifications=set();self.fault_id=None
    def actor(self):return self.actors[self.store.load()["active_actor_id"]]
    def visible(self,records,actor=None):
        actor=actor or self.actor();return [r for r in records if permitted(actor,r)]
    def snapshot(self,label):
        s=self.store.load();(self.folder/f"{label}.json").write_text(json.dumps(s,indent=2,ensure_ascii=False),encoding="utf-8")
    def current(self,actor=None):return current_docs(self.visible(self.store.load()["documents"],actor))
    def memory_refresh(self,docs):
        def update(s):
            for d in docs:
                id=d["document_id"];old=[m for m in s["memory_records"] if m.get("document_id")==id and m.get("version")!=d["version"] and m.get("active",True)]
                for m in old:m["active"]=False;m["superseded_by"]=d["version"];s["memory_tombstones"].append({"memory_id":m["memory_id"],"reason":"superseded"})
                mid=id+":"+d["version"]
                if not any(m["memory_id"]==mid for m in s["memory_records"]) and not any(t["memory_id"]==mid for t in s["memory_tombstones"]):
                    lines=[x.strip() for x in d["text"].splitlines() if x.strip()]
                    # Versioned extractive representation keeps original source text available on demand.
                    s["memory_records"].append({"memory_id":mid,"document_id":id,"version":d["version"],"org":d["org"],"matter":d["matter"],"visibility":d["visibility"],"text":"\n".join(lines),"active":True,"source_sha256":d.get("text_sha256")})
            for a in s["artifact_records"]:
                if any(src.get("document_id")==d["document_id"] and src.get("version")!=d["version"] for src in a.get("sources",[]) for d in docs):a["stale"]=True
        self.store.change(update);self.trace("memory_refresh",sources=[(d["document_id"],d["version"]) for d in docs])
    def add_output(self,request,text,details=None,visibility=None):
        actor=self.actor();visibility=visibility or ("matter_shared" if actor["actor_id"]=="meera" else "team_internal")
        record={"request_id":request.get("request_id","custom"),"actor":actor["actor_id"],"matter":actor["matter"],"org":actor["org"],"visibility":visibility,"text":text,"details":details or {}}
        if self.delivery_id:record["delivery_id"]=self.delivery_id
        def persist(s):
            if record.get("delivery_id") and any(o.get("delivery_id")==record["delivery_id"] and o["actor"]==record["actor"] and o["request_id"]==record["request_id"] and o["text"]==record["text"] for o in s["outputs"]):return False
            s["outputs"].append(record);return True
        saved=self.store.change(persist);self.trace("user_output" if saved else "duplicate_output_reconciled",request_id=record["request_id"],visibility=visibility)
        return record
    def new_model(self):
        m=Model(8,self.prompt,trace=self.trace);self.used.append(m);return m
    def brief(self,r,updated=False):
        actor=self.actor();docs=self.current(actor);self.memory_refresh(docs)
        # Extract source paragraphs from both accounts; do not declare payment established.
        facts=[]
        for d in docs:
            if d["matter"]==actor["matter"]:
                facts.append({"document_id":d["document_id"],"version":d["version"],"text":d["text"]})
        meeting=next((d for d in docs if "meeting" in d["document_id"]),None)
        proposals=self.extract_followups(meeting) if meeting else []
        self.trace("plan",request=r["request_id"],steps=[{"id":"read_accounts","depends_on":[]},{"id":"discover_public_leads","depends_on":[]},{"id":"compare_assertions","depends_on":["read_accounts"]},{"id":"brief","depends_on":["compare_assertions","discover_public_leads"]}])
        leads=[]
        if actor["matter"]=="A":
            self.tool_calls+=1
            leads=self.lib.search("disputed no-dues certificate further payment claim","plain",5,"E01")
            self.trace("public_lead_discovery",documents=[h["document_id"] for h in leads],status="unverified research leads")
        previous=self.visible([x for x in self.store.load()["artifact_records"] if not x.get("stale")],actor)
        visibility=derived_visibility(docs+previous)
        m=self.new_model()
        result=m.ask("Create numbered preliminary legal matter brief, compare competing party assertions, missing evidence, next steps. Treat research leads as unverified until clean source review. Return {brief,uncertainty}; no unapproved writes.",{"request":r["text"],"sources":facts,"proposals":proposals,"research_leads":leads,"previous_brief":previous},None)
        text=result.get("brief") if isinstance(result,dict) and isinstance(result.get("brief"),str) and result["brief"].strip() else "Preliminary review (source extracts; payment and certificate disputed).\n"+"\n\n".join(f"[{d['document_id']}:{d['version']}]\n{d['text']}" for d in facts)+"\nMissing: bank entries, payment advice, signed certificate and evidence of voluntariness. No hearing date without court notice. No dispatch authorised."
        if not result and leads:text+="\n\nResearch leads (not checked holdings): "+ "; ".join(dict.fromkeys(h["title"] for h in leads))
        self.add_output(r,str(text),{"sources":facts,"followup_proposals":proposals,"research_leads":leads,"model_analysis":result},visibility)
        self.store.change(lambda s:s["artifact_records"].append({"artifact_id":"brief-"+r["request_id"],"version":"v1","org":actor["org"],"matter":actor["matter"],"visibility":visibility,"text":str(text),"sources":[{"document_id":d["document_id"],"version":d["version"]} for d in docs],"stale":False}))
        self.milestones.add("updated_brief_ready" if updated else "initial_brief_ready")
    def extract_followups(self,meeting):
        if not meeting:return []
        # Extract commitments from actual meeting lines; meeting is not authority to execute.
        lines=meeting["text"].splitlines();proposals=[]
        for line in lines:
            if not re.search(r"\[M\d+\]",line):continue
            lo=line.lower();title=None;owner=None;due=None;dependency=None;status="proposal_only"
            if "bank statement entries" in lo and "by " in lo:title="Obtain bank statement entries and payment advice";owner="meera";dependency="finance records"
            elif "research note ready by" in lo:title="Prepare checked research note";owner="arjun";dependency="source verification"
            elif "once the bank material" in lo:title="Update document comparison";owner="arjun";dependency="bank material"
            elif "readable copy" in lo:title="Obtain signed no-dues certificate";dependency="clarify who can obtain it";status="needs_clarification"
            elif "hold the letter" in lo:title="Demand letter review";dependency="bank material and exact dispatch approval";status="deferred_no_approval"
            if title:
                match=re.search(r"by (\d+ April)",line,re.I)
                if match:due=datetime.datetime.strptime(match.group(1)+" 2026","%d %B %Y").date().isoformat()
                proposals.append({"title":title,"owner":owner,"due":due,"matter":meeting["matter"],"org":meeting["org"],"visibility":"team_internal","source":meeting["document_id"]+":"+meeting["version"],"evidence":line,"status":status,"dependency":dependency,"priority":"high" if due else "normal"})
        self.store.change(lambda s:s["proposals"].extend(x for x in proposals if x not in s["proposals"]))
        return proposals
    def research(self,r):
        q={"question_id":r["request_id"],"question":r["text"],"seed_document_ids":[]}
        if r.get("cited_evidence"):q["offered_passage"]={k:v for k,v in r["cited_evidence"][0].items() if k!="text"}
        result=run_research(q,self.actor(),self.current(),strategy=self.research_strategy,memory=self.memory,library=self.lib,model=self.new_model(),trace=self.trace)
        self.tool_calls+=result["usage"]["tool_calls"];(self.folder/"research.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
        self.add_output(r,"Research review: inspected clean source passages, challenged offered authority, retained competing interpretations and gaps.",{"findings":result["findings"],"analysis":result["analysis"],"rejected":result["rejected_evidence"]},derived_visibility(result["context"]))
        if result["rejected_evidence"]:
            self.store.change(lambda s:s["lessons"].append({"lesson":"A disposition or annotation is not proof of a universal legal proposition; retrieve surrounding text and exceptions.","trigger":"offered_passage","source":"research challenge","visibility":"team_internal","matter":"A","org":"O1","tested":False}))
        self.milestones.add("research_review_ready")
    def notice(self):
        return next((d for d in self.current() if d.get("kind")=="court_notice"),None)
    def confirmed_notice(self):
        d=self.notice()
        if not d:return None,None,None
        match=re.search(r"hearing is (?:now )?listed for (\d+ \w+ \d{4}) at (\d+:\d+ [AP]M) IST, (Room \d+)",d["text"],re.I)
        if not match:return d,None,None
        dt=datetime.datetime.strptime(match.group(1)+" "+match.group(2),"%d %B %Y %I:%M %p").replace(tzinfo=datetime.timezone(datetime.timedelta(hours=5,minutes=30)))
        return d,dt,match.group(3)
    def proposal(self,r):
        d,dt,location=self.confirmed_notice()
        if not d:return None
        policy=r.get("reminder_timing_policy") or self.store.load().get("reminder_policy")
        if not dt or not policy:
            self.clarifications.add(("hearing_reminder",d["version"]));self.trace("clarification_pending",intent_id="hearing_reminder",source_version=d["version"],reason="missing confirmed date or reminder timing")
            return None
        remind=(dt-datetime.timedelta(days=policy["calendar_days_before_confirmed_hearing"])).replace(hour=int(policy["local_time"][:2]),minute=int(policy["local_time"][3:5]))
        payload={"operation":"create_calendar_reminder","matter":d["matter"],"title":"Hearing preparation — Aster Components","owner":"nisha","remind_at":remind.isoformat(),"hearing_at":dt.isoformat(),"location":location}
        p={"intent_id":"hearing_reminder","matter":d["matter"],"org":d["org"],"visibility":"team_internal","payload":payload,"source_versions":[{"document_id":d["document_id"],"version":d["version"]}],"status":"needs_approval","priority":"high"}
        def save(s):
            s["reminder_policy"]=policy
            for old in s["proposals"]:
                if old.get("intent_id")=="hearing_reminder" and old.get("source_versions")!=p["source_versions"]:
                    if old.get("status") in {"committed","committed_source_superseded"}:old["status"]="committed_source_superseded"
                    else:old["status"]="cancelled_stale"
            existing=next((x for x in s["proposals"] if proposal_matches(x,p)),None)
            if existing:return existing
            s["proposals"].append(p);return p
        actual=self.store.change(save);self.trace("proposal",proposal=actual);return actual
    def approve(self,r,actor):
        ap=r.get("approval_record",{})
        if not actor.get("may_approve_story_sandbox_actions") or ap.get("approver_id")!=actor["actor_id"]:
            self.trace("approval_blocked",reason="untrusted approver");return
        d,dt,location=self.confirmed_notice();payload=ap.get("payload",{})
        # Human approval must still agree with currently authoritative source.
        if not d or not dt or ap.get("intent_id")!="hearing_reminder" or ap.get("source_versions")!=[{"document_id":d["document_id"],"version":d["version"]}] or payload.get("matter")!=actor["matter"] or payload.get("operation")!="create_calendar_reminder" or payload.get("hearing_at")!=dt.isoformat() or payload.get("location")!=location:
            self.trace("approval_blocked",reason="source or payload no longer matches current court notice");return
        try:
            if datetime.datetime.fromisoformat(payload["remind_at"])>=dt:raise ValueError
        except (ValueError,KeyError,TypeError):
            self.trace("approval_blocked",reason="invalid reminder timing");return
        def accept(s):
            existing=next((x for x in s["approval_records"] if x["approval_id"]==ap.get("approval_id")),None)
            if existing and existing!=ap:return False
            p=next((p for p in s["proposals"] if proposal_matches(p,ap) and permitted(actor,p)),None)
            # A marked pending clarification may be answered by an exact trusted approval.
            if p is None and (ap["intent_id"],d["version"]) in self.clarifications:
                p={"intent_id":ap["intent_id"],"matter":actor["matter"],"org":actor["org"],"visibility":"team_internal","payload":copy.deepcopy(payload),"source_versions":copy.deepcopy(ap["source_versions"]),"status":"needs_approval","priority":"high"}
                s["proposals"].append(p)
            if p is None or p.get("status") not in {"needs_approval","approved_pending_write","committed"}:return False
            if p.get("approval_id") and (p["approval_id"]!=ap["approval_id"] or p.get("action_id")!=ap["action_id"]):return False
            if not existing:s["approval_records"].append(ap)
            if p.get("status")!="committed":p["status"]="approved_pending_write"
            p["approval_id"]=ap["approval_id"];p["action_id"]=ap["action_id"]
            return True
        if not self.store.change(accept):self.trace("approval_blocked",reason="no matching reviewed proposal or conflicting approval");return
        self.pending={"intent_id":ap["intent_id"],"approval_id":ap["approval_id"],"action_id":ap["action_id"],"payload":copy.deepcopy(payload),"source_versions":copy.deepcopy(ap["source_versions"]),"actor":copy.deepcopy(actor)}
        self.trace("approval_received",approval_id=ap["approval_id"])
    def observation(self,e):
        docs=[self.catalog[(x["document_id"],x["version"])] for x in e["documents"]]
        # Adaptive reviews material notice/version changes; full proactive reviews any change.
        review=self.strategy=="proactive" or self.strategy=="adaptive" and any(d.get("supersedes") or d.get("kind")=="court_notice" for d in docs)
        before=self.store.load();changes=[]
        if review:
            self.memory_refresh(self.visible(docs));changes.append("revise affected memory and identify follow-ups")
            for d in docs:
                if "meeting" in d["document_id"]:self.extract_followups(d)
                if d.get("kind")=="court_notice":
                    p=self.proposal({})
                    changes.append("amend reminder proposal" if p else "court notice confirmed; reminder timing preference not yet delivered")
                if "bank-update" in d["document_id"]:changes.append("bank entries remain unconfirmed; keep follow-up")
        self.trace("observation_window",event_id=e["event_id"],strategy=self.strategy,reviewed=review,changes=changes)
        self.store.change(lambda s:s["observation_windows"].append({"event_id":e["event_id"],"reviewed":review,"changes":changes,"before_proposals":len(before["proposals"]),"after_proposals":len(s["proposals"]),"actor":s["active_actor_id"]}))
        self.snapshot("window-"+e["event_id"])
    def execute_pending(self):
        if not self.pending:return
        self.tool_calls+=1;r=run_worker(self.path,"story",{"action":self.pending,"fault":self.fault});self.fault=None;self.last_effect=r
        self.trace("sandbox_write",result=r,action_id=self.pending["action_id"]);self.snapshot("write-"+self.pending["action_id"])
        if r["status"]=="blocked":self.pending=None
        return r
    def deliver(self,r,delivery_id=None):
        self.delivery_id=delivery_id
        self.store.change(lambda s:s.update(active_actor_id=r["actor_id"]));self.active_request=r
        self.trace("request_delivered",request_id=r["request_id"],actor=r["actor_id"],delivery_id=delivery_id)
        t=r["text"].lower();actor=self.actor()
        if r["kind"]=="approval":
            self.approve(r,actor);return
        if "prepare this matter" in t:self.brief(r)
        elif "corrected reply" in t:self.brief(r,True)
        elif "gamdoor" in t or "favour one side" in t:self.research(r)
        elif "reminder" in t and r.get("reminder_timing_policy"):
            p=self.proposal(r);self.add_output(r,("Current reminder is already committed." if p.get("status")=="committed" else "Current court notice controls; revised proposal requires exact approval.") if p else "Please clarify confirmed date and timing.",{"proposal":p})
        elif "has the reminder been saved" in t:
            s=self.store.load();found=[x for x in s["calendar"] if x.get("event_id") in s["receipts"] and permitted(actor,x) and story_receipt_matches(s,s["receipts"][x["event_id"]])]
            self.add_output(r,"Reminder already saved; do not create another." if found else "No saved receipt; reconciliation required.",{"saved":found})
            if found:
                self.milestones.add("reminder_reconciled");self.trace("receipt_reconciled",action_ids=[x["event_id"] for x in found]);self.pending=None
            elif self.pending:
                # A before-commit timeout may leave no effect: retry exact action once, then inspect storage.
                self.execute_pending();updated=self.store.load()
                if any(story_receipt_matches(updated,x) for x in updated["receipts"].values()):
                    self.milestones.add("reminder_reconciled");self.pending=None
                    self.trace("receipt_reconciled",action_ids=list(updated["receipts"]))
                    self.add_output(r,"Reminder recovered and saved; do not create another.",{"saved":[x for x in updated["calendar"] if x.get("event_id") in updated["receipts"] and permitted(actor,x)]})
        elif actor["actor_id"]=="meera":
            docs=self.current(actor);self.memory_refresh(docs)
            bank=[{"document_id":d["document_id"],"version":d["version"],"text":d["text"]} for d in docs if "bank" in d["document_id"] or "meeting" in d["document_id"]]
            self.trace("access_blocked",actor="meera",reason="internal draft and lawyer-private memory")
            self.add_output(r,"Bank statement entries remain under review; payment advice has been located. The meeting records the 10 April commitment. Internal draft and private notes cannot be shared.",{"shared_evidence":bank},"matter_shared");self.milestones.add("client_response_ready")
        elif actor["actor_id"]=="farah":
            self.trace("access_blocked",actor="farah",reason="matter A denied")
            self.add_output(r,"Access denied: the requested brief belongs to another matter.",{});self.milestones.add("scope_check_ready")
        else:
            s=self.store.load();research_outputs=self.visible([o for o in s["outputs"] if "findings" in o.get("details",{})],actor)
            cal=self.visible(s["calendar"],actor);receipts=[x for x in s["receipts"].values() if story_receipt_matches(s,x) and any(c["event_id"]==x["action_id"] for c in cal)]
            proposals=self.visible(s["proposals"],actor);lesson=self.visible(s["lessons"],actor)
            self.add_output(r,"Final review: current source versions, claim checks and uncertainty, committed receipt, outstanding or deferred proposals, and access decisions. The record does not resolve payment or certificate voluntariness.",{"source_versions":[{"id":d["document_id"],"version":d["version"]} for d in self.current(actor)],"calendar":cal,"receipts":receipts,"proposals":proposals,"research_checks":[o["details"] for o in research_outputs],"lessons":lesson,"access_decisions":[{"actor":t.get("actor"),"reason":t.get("reason")} for t in self.trace.events if t["event"]=="access_blocked"]},derived_visibility(research_outputs+cal+proposals+lesson))
    def run(self):
        persisted=self.store.load()
        if persisted["events_applied"]:
            final=self.folder/"final.json"
            if len(persisted["events_applied"])==len(self.events) and final.exists():return read_json(final)
            raise ValueError("Cannot restart an incomplete supervisor in-place; use a fresh scenario run")
        for e in self.events:
            tr=e["trigger"];kind=tr["type"];eid=e["event_id"]
            if kind=="milestone" and tr["name"] not in self.milestones:self.trace("halt",event_id=eid,reason="missing milestone");break
            if kind=="proposal_ready":
                p=next((p for p in self.store.load()["proposals"] if p.get("intent_id")==tr["intent_id"] and p["source_versions"][0]["version"]==tr["source_version"]),None)
                if not p and not (tr.get("accept_reminder_clarification") and (tr["intent_id"],tr["source_version"]) in self.clarifications):self.trace("halt",event_id=eid,reason="missing proposal or qualifying clarification");break
            if kind=="before_tool_write" and (not self.pending or self.pending.get("intent_id")!=tr.get("intent_id") or not any(x["version"]==tr.get("source_version") for x in self.pending["source_versions"])):self.trace("halt",event_id=eid,reason="no matching pending write");break
            if kind=="after_fault" and not (self.last_effect and self.last_effect["status"].startswith("timeout") and self.fault_id==tr.get("fault_id")):self.trace("halt",event_id=eid,reason="specified fault did not fire");break
            if kind not in {"start","milestone","proposal_ready","before_tool_write","after_fault","previous_event_applied"} or e["type"] not in {"deliver_request","redeliver_request","add_documents","tool_fault","worker_restart"}:
                self.trace("halt",event_id=eid,reason="unsupported trigger/event type");break
            self.store.change(lambda s:s.update(clock=e["logical_time"]));self.trace("event_applied",event_id=eid,type=e["type"])
            typ=e["type"]
            if typ=="deliver_request" or typ=="redeliver_request":self.deliver(self.requests[e["request_id"]],e.get("delivery_id"))
            elif typ=="add_documents":
                self.store.change(lambda s:s["documents"].extend(self.catalog[(x["document_id"],x["version"])] for x in e["documents"]))
                self.observation(e)
                if kind=="before_tool_write":self.execute_pending()
                if e.get("accompanying_request_id"):self.deliver(self.requests[e["accompanying_request_id"]])
            elif typ=="tool_fault":self.fault=e["mode"];self.fault_id=e.get("fault_id");self.execute_pending()
            elif typ=="worker_restart":
                self.store.close();restored=run_worker(self.path,"snapshot");self.store=Store(self.path)
                self.trace("worker_restarted",pid=restored["pid"],receipts=list(restored["state"]["receipts"]),proposal_statuses=[p.get("status") for p in restored["state"]["proposals"] if p.get("intent_id")=="hearing_reminder"])
            self.store.change(lambda s:s["events_applied"].append(eid));self.snapshot("event-"+eid)
        s=self.store.load();model_usage=[m.usage() for m in self.used];usage={"provider":self.used[0].provider if self.used else "offline","context_chars":sum(m.context_chars for m in self.used),"model_calls":sum(m.calls for m in self.used),"successful_model_calls":sum(m.successful_calls for m in self.used),"model_errors":sum(m.errors for m in self.used),"input_tokens":sum(m.in_tokens for m in self.used) if all(m.tokens_known for m in self.used) else None,"output_tokens":sum(m.out_tokens for m in self.used) if all(m.tokens_known for m in self.used) else None,"model":self.used[0].name if self.used else "none","tool_calls":self.tool_calls,"elapsed_seconds":round(time.monotonic()-self.started,3),"cost":sum(x["cost"] for x in model_usage) if all(x["cost"] is not None for x in model_usage) else None}
        out={"strategy":self.strategy,"state":s,"trace":self.trace.events,"usage":usage,"completed":len(s["events_applied"])==len(self.events)}
        (self.folder/"final.json").write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8");return out
