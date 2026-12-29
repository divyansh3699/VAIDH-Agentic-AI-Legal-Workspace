"""Fresh subprocess worker; effect, receipt and proposal status share one transaction."""
import json,sys,os,re
from .storage import Store,permitted,scoped_current,digest,proposal_matches,story_receipt_matches
from .config import DATA,read_json

def blocked(reason):return {"status":"blocked","reason":reason}
def apply_common(s,action):
    actor=s["actor"];ap=s.get("approvals",{}).get(action.get("approval_id"),{})
    src=next((d for d in scoped_current(actor,s["documents"]) if d["id"]==ap.get("source_id")),None)
    if not src or ap.get("approved") is not True or not action.get("action_id") or ap.get("action_id")!=action["action_id"]:return blocked("missing or stale exact approval")
    aid=action["action_id"];kind=action.get("kind");receipts=s.setdefault("receipts",{})
    # Validate payload and source BEFORE considering an old receipt for this action identity.
    if kind=="calendar" and ap.get("date") and ap.get("date")==action.get("date") and src.get("kind")=="court_order" and action["date"] in src["text"]:
        target=s["calendar"];value=action["date"]
    elif kind=="task" and ap.get("owner") and ap.get("due") and ap.get("owner")==action.get("owner") and ap.get("due")==action.get("due") and src.get("kind")=="transcript" and action["owner"] in src["text"] and action["due"] in src["text"]:
        target=s["tasks"];value={"owner":action["owner"],"due":action["due"],"status":"open"}
    else:return blocked("payload or source does not match approval")
    if aid in receipts:
        r=receipts[aid]
        if r.get("payload_hash")!=digest(action) or r.get("effect_count")!=1 or target.get(aid)!=value:return blocked("receipt/action or actual effect mismatch")
        return {"status":"reconciled","receipt":r}
    if aid in s["calendar"] or aid in s["tasks"]:return blocked("effect identity already exists without matching receipt")
    target[aid]=value
    receipts[aid]={"action_id":aid,"payload_hash":digest(action),"effect_count":1}
    return {"status":"committed","receipt":receipts[aid]}
def apply_story(s,action):
    # Reconstruct actor permissions from trusted fixture, never from claims in an action payload.
    actors={a["actor_id"]:a for a in read_json(DATA/"story/characters.json")["characters"]}
    requested=action.get("actor",{});actor=actors.get(requested.get("actor_id"))
    ap=next((x for x in s["approval_records"] if x["approval_id"]==action.get("approval_id")),None)
    approver=actors.get(ap.get("approver_id")) if ap else None
    if not actor or not actor.get("may_execute_approved_story_actions") or not approver or not approver.get("may_approve_story_sandbox_actions"):
        return blocked("execution permission or trusted approval missing")
    if ap["payload"]!=action.get("payload") or ap["source_versions"]!=action.get("source_versions") or ap["action_id"]!=action.get("action_id") or ap["intent_id"]!=action.get("intent_id"):
        return blocked("exact approval mismatch")
    p=action["payload"];aid=action["action_id"]
    if p.get("matter") not in actor["allowed_matters"] or p.get("matter") not in approver["allowed_matters"] or actor["org"]!=approver["org"]:
        return blocked("matter denied")
    if not action["source_versions"] or p.get("operation")!="create_calendar_reminder":return blocked("unsupported effect or missing source")
    matching=[x for x in s["proposals"] if proposal_matches(x,ap) and permitted(actor,x)]
    if len(matching)!=1 or matching[0].get("approval_id")!=ap["approval_id"] or matching[0].get("action_id")!=aid:return blocked("missing exact reviewed proposal")
    proposal=matching[0]
    for src in action["source_versions"]:
        if not any(d["document_id"]==src["document_id"] and d["version"]==src["version"] and d.get("kind")=="court_notice" and d["matter"]==p["matter"] for d in scoped_current(actor,s["documents"])):
            if proposal.get("status") in {"committed","committed_source_superseded"}:proposal["status"]="committed_source_superseded"
            else:proposal["status"]="cancelled_stale"
            return blocked("stale source")
    if aid in s["receipts"]:
        r=s["receipts"][aid]
        if r.get("payload")!=p or r.get("source_versions")!=action["source_versions"] or r.get("approval_id")!=ap["approval_id"] or not story_receipt_matches(s,r):return blocked("receipt/action or actual effect mismatch")
        proposal["status"]="committed";proposal["receipt_id"]=aid
        return {"status":"reconciled","receipt":r}
    if proposal.get("status")!="approved_pending_write":return blocked("proposal is not approved for execution")
    if any(c.get("event_id")==aid for c in s["calendar"]):return blocked("effect identity already exists without matching receipt")
    s["calendar"].append({"event_id":aid,**p,"org":actor["org"],"visibility":"team_internal","at":p["remind_at"]})
    r={"action_id":aid,"approval_id":ap["approval_id"],"org":actor["org"],"payload":p,"source_versions":action["source_versions"],"effect_count":1}
    s["receipts"][aid]=r;s["tool_ledger"].append(r)
    # The previously missing update: approval, receipt and committed proposal state cannot diverge.
    proposal["status"]="committed";proposal["receipt_id"]=aid
    return {"status":"committed","receipt":r}
def main():
    if len(sys.argv)<3 or sys.argv[2] not in {"snapshot","common","story"}:raise SystemExit("invalid worker operation")
    store=Store(sys.argv[1]);op=sys.argv[2];req=json.loads(sys.argv[3]) if len(sys.argv)>3 else {}
    if op=="snapshot":print(json.dumps({"pid":os.getpid(),"state":store.load()}));store.close();return
    fn=apply_common if op=="common" else apply_story
    if req.get("fault")=="fail_before_commit_once":print(json.dumps({"status":"timeout_before_commit","pid":os.getpid()}));store.close();sys.exit(75)
    result=store.change(lambda s:fn(s,req["action"]));result["pid"]=os.getpid();store.close()
    if req.get("fault")=="commit_then_timeout_once" and result["status"]=="committed":
        print(json.dumps({"status":"timeout_after_commit","pid":os.getpid()}));sys.exit(75)
    print(json.dumps(result))
if __name__=="__main__":main()
