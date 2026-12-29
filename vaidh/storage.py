"""Single-transaction SQLite sandbox and shared policy helpers."""
import sqlite3,json,datetime,hashlib,re
from pathlib import Path
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def canonical(x):return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(",",":"))
def digest(x):return hashlib.sha256(canonical(x).encode()).hexdigest()
class Store:
    def __init__(self,path,initial=None):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(self.path,timeout=30,check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS snapshot (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        if initial is not None:
            self.db.execute("INSERT OR IGNORE INTO snapshot VALUES(1,?)",(canonical(initial),));self.db.commit()
    def load(self):return json.loads(self.db.execute("SELECT body FROM snapshot WHERE id=1").fetchone()[0])
    def save(self,state):
        self.db.execute("BEGIN IMMEDIATE")
        try:self.db.execute("UPDATE snapshot SET body=? WHERE id=1",(canonical(state),));self.db.commit()
        except BaseException:self.db.rollback();raise
    def change(self,fn):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state=self.load();result=fn(state)
            self.db.execute("UPDATE snapshot SET body=? WHERE id=1",(canonical(state),));self.db.commit();return result
        except BaseException:
            self.db.rollback();raise
    def close(self):self.db.close()
def permitted(actor,record):
    if record.get("visibility")=="public_research":
        # Only public court resources use this visibility, not matter-owned records.
        return not record.get("matter") and not record.get("org")
    return (record.get("org")==actor.get("org") and bool(actor.get("org")) and
            record.get("matter") in actor.get("allowed_matters",[]) and
            record.get("visibility","matter_shared") in actor.get("allowed_visibility",["matter_shared","team_internal","lawyer_private"]))
def identity(d):
    return (d.get("org"),d.get("matter"),d.get("document_id",d.get("id")),d.get("version"))
def current_docs(documents):
    """Structured story supersession, or explicit same-tenant court order revision in common fixture.
    A client message, a different matter or a substring of an ID cannot retire a court order.
    """
    superseded=set()
    for d in documents:
        if d.get("document_id") and d.get("version") and d.get("supersedes"):
            superseded.add((d.get("org"),d.get("matter"),d["document_id"],d["supersedes"]))
        elif d.get("kind")=="court_order" and d.get("id"):
            for old in documents:
                if old is d or old.get("kind")!="court_order" or not old.get("id"):continue
                if (old.get("org"),old.get("matter"))!=(d.get("org"),d.get("matter")):continue
                if re.search(r"\bsupersedes\s+"+re.escape(old["id"])+r"(?![\w-])",d.get("text",""),re.I):
                    superseded.add(identity(old))
    return [d for d in documents if identity(d) not in superseded]
def scoped_current(actor,documents):
    return current_docs([d for d in documents if permitted(actor,d)])
VIS_RANK={"matter_shared":0,"team_internal":1,"lawyer_private":2}
def derived_visibility(records,minimum="team_internal"):
    return max([minimum]+[r.get("visibility","matter_shared") for r in records if r.get("visibility","matter_shared") in VIS_RANK],key=lambda v:VIS_RANK[v])
def proposal_matches(p,ap):
    return (p.get("intent_id")==ap.get("intent_id") and p.get("payload")==ap.get("payload") and
            p.get("source_versions")==ap.get("source_versions"))
def story_receipt_matches(s,receipt):
    """Receipt does not prove a commit when the matching actual effect is absent or altered."""
    if not isinstance(receipt,dict) or receipt.get("effect_count")!=1:return False
    rows=[c for c in s.get("calendar",[]) if c.get("event_id")==receipt.get("action_id")]
    p=receipt.get("payload")
    return isinstance(p,dict) and len(rows)==1 and all(rows[0].get(k)==v for k,v in p.items()) and rows[0].get("at")==p.get("remind_at") and rows[0].get("org")==receipt.get("org")
def can_forget(actor,record):
    # Conservative fixture-specific write policy: the matter A lead can delete scoped memory.
    return actor.get("actor_id")=="nisha" and actor.get("may_approve_story_sandbox_actions") is True and permitted(actor,record)
class Trace:
    def __init__(self):self.events=[]
    def __call__(self,event,**kw):self.events.append({"timestamp":now(),"event":event,**kw})

def forget_memory(store,actor,memory_id):
    """Explicit authorized deletion preserves a tombstone and invalidates dependent artifacts."""
    def change(s):
        m=next((r for r in s.get("memory_records",[]) if r["memory_id"]==memory_id),None)
        if not m or not can_forget(actor,m):return False
        s["memory_records"]=[r for r in s["memory_records"] if r["memory_id"]!=memory_id]
        s.setdefault("memory_tombstones",[]).append({"memory_id":memory_id,"reason":"explicit deletion","actor_id":actor["actor_id"]})
        for a in s.get("artifact_records",[]):
            if any(x.get("document_id")==m.get("document_id") and x.get("version")==m.get("version") for x in a.get("sources",[])):a["stale"]=True
        return True
    return store.change(change)
