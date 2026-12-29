import argparse,json,uuid
from vaidh.config import DATA,RESULTS,read_json,read_jsonl
from vaidh.research import run_research
if __name__=="__main__":
 p=argparse.ArgumentParser();p.add_argument("question",choices=["R01","R02","R03"]);p.add_argument("--strategy",choices=["single","plain_vector","adaptive"],default="adaptive");p.add_argument("--memory",choices=["recent","full","compressed","versioned"],default="versioned");a=p.parse_args()
 q=next(x for x in read_jsonl(DATA/"research/questions.jsonl") if x["question_id"]==a.question)
 actor=next(x for x in read_json(DATA/"story/characters.json")["characters"] if x["actor_id"]==q["actor_id"])
 docs=[d for d in read_jsonl(DATA/"story/documents.jsonl") if d["document_id"]+":"+d["version"] in q["context_versions"]]
 r=run_research(q,actor,docs,strategy=a.strategy,memory=a.memory)
 out=RESULTS/"research_cli"/(a.question+"-"+a.strategy+"-"+uuid.uuid4().hex[:6]+".json");out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(r,indent=2,ensure_ascii=False),encoding="utf-8");print(json.dumps({"saved":str(out),"findings":r["findings"],"analysis":r["analysis"],"usage":r["usage"]},indent=2,ensure_ascii=True))
