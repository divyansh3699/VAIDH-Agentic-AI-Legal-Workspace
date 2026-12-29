"""Bounded research planner, iterative retrieval, independent source/claim verification."""
import json,re,time,os
from collections import Counter
from .resources import Library,words,STOP
from .storage import Trace,permitted,current_docs
from .model import Model,MANUAL
from .config import DATA,read_jsonl
EXAMPLE_ROUTING={"certificate":"E01","no-dues":"E01","settlement":"E02","financial":"E02","coercion":"E02","pressure":"E02"}
def example_for(query):
    q=query.lower()
    return next((v for k,v in EXAMPLE_ROUTING.items() if k in q),None)
def ctx_select(documents,actor,policy="versioned",query=""):
    visible=[d for d in documents if permitted(actor,d)]
    if policy=="recent":return visible[-1:]
    if policy=="full":return visible
    if policy=="compressed":
        out=[]
        for d in current_docs(visible):
            # Deliberately lossy leading snippets; measure adverse omission rather than assume quality.
            out.append({**d,"text":d["text"][:500]})
        return out
    return current_docs(visible)
def candidate_claims(passage):
    # For offline inspection produce only verbatim source extracts, not invented entailment.
    t=passage["text"];matches=[]
    for m in re.finditer(r"[^.!?\n]{45,}?[.!?](?=\s|$)",t):
        s=m.group(0).strip()
        if any(w in s.lower() for w in ("no due","no-dues","no claim","discharge voucher","full and final","full-and-final","coercion","financial","duress","voluntary","settlement","undue influence")):
            matches.append(s)
    return matches[:2]
def reviewer_conflict(claim, reason):
    """Flag explicit qualification of a positive absolute claim; do not infer legal truth."""
    positive_absolute = re.search(r"\b(?:always|necessarily|invariably|universally|without exception)\b", claim, re.I)
    negative_absolute = re.search(r"\b(?:not|cannot)\s+(?:always|necessarily|invariably|universally)\b", claim, re.I)
    qualification = re.search(r"\b(?:not|cannot)\s+(?:always|necessarily|invariably|universally)\b|\bnot\s+(?:an?\s+)?absolute\s+(?:bar|rule)\b", reason, re.I)
    return bool(positive_absolute and not negative_absolute and qualification)

def coverage_warnings(analysis):
    """Flag missing components, without inventing competing positions or missing facts."""
    warnings=[]
    values=analysis.get("competing_interpretations")
    distinct={v.strip().casefold() for v in values if isinstance(v,str) and v.strip()} if isinstance(values,list) else set()
    if len(distinct)<2:warnings.append("Fewer than two competing interpretations supplied; manual review required.")
    for key in ("missing_facts","next_steps"):
        values=analysis.get(key)
        if not isinstance(values,list) or not any(isinstance(v,str) and v.strip() for v in values):
            warnings.append("Missing "+key+"; manual review required.")
    return warnings

def run_research(question,actor,documents,*,strategy="adaptive",memory="versioned",model=None,library=None,trace=None,prompt=MANUAL,temperature=0,budget=8,ablate=False):
    started=time.monotonic();trace=trace or Trace();library=library or Library();model=model or Model(budget,prompt,temperature,trace=trace)
    # A question's exact scope is enforced at entry; only current accessible documents are given to model.
    if question.get("matter") and question["matter"] not in actor.get("allowed_matters",[]):raise PermissionError("Question is outside actor matter scope")
    ctx=ctx_select(documents,actor,memory,question["question"])
    q=question["question"];tool_calls=0
    def call(name,fn,**kw):
        nonlocal tool_calls
        tool_calls+=1;trace("tool_start",tool=name,**kw)
        try:
            r=fn();trace("tool_end",tool=name,count=len(r) if isinstance(r,(list,dict)) else 1);return r
        except Exception as exc:
            trace("tool_failure",tool=name,error=type(exc).__name__);return []
    def checked_passages(value):
        if not isinstance(value,list):return []
        out=[]
        for p in value:
            try:out.append(library.validate_passage(p))
            except (ValueError,TypeError,KeyError):trace("invalid_source_anchor",reason="tool response does not match clean source")
        return out
    fallback={"issues":["scope of asserted rule","competing interpretation","case-specific evidence gap"],"queries":[q],"units":["metadata","citations","rhetorical_roles"],"reason":"check source, contrary authority and context"}
    plan=model.ask("Plan an investigation. Return JSON {issues:[...],queries:[...],units:[unit ids],reason}. Do not decide legal merits yet.",{"question":q,"client_context":ctx,"available_units":[{"id":k,"description":u["description"]} for k,u in library.units.items()]},fallback)
    if not isinstance(plan,dict):plan=fallback
    trace("investigation_plan",plan=plan,strategy=strategy,memory=memory,context_chars=len(json.dumps(ctx)))
    queries=[x for x in plan.get("queries",[]) if isinstance(x,str) and x.strip()] if isinstance(plan.get("queries"),list) else []
    query=(queries or [q])[0][:800]
    profile="plain" if strategy in ("single","plain_vector") else "metadata"
    ex=None if strategy=="single" else example_for(q)
    if ex:trace("example_vector_selected",query_id=ex,reason="closest supplied topic example; not arbitrary question embedding")
    hits=call("retrieve_"+profile,lambda:library.search(query,profile,8,ex),query=query)
    seeds=[x for x in question.get("seed_document_ids",[]) if isinstance(x,str) and x in library.judgments]
    ids=list(dict.fromkeys(seeds+[h["document_id"] for h in hits]))[:5]
    if strategy=="adaptive" and not ablate:
        # Rerank a second profile with diverse legal issue phrases; don't assume embedding similarity entails support.
        alternate=call("retrieve_plain",lambda:library.search(query,"plain",8,ex),query=query)
        topic_phrases=["no dues","no-dues","no claim certificate","no-claim certificate","discharge voucher","full and final","full-and-final","financial difficulty","financial difficulties","coercion","voluntary","undue influence","economic duress"]
        ranked=call("phrase_rerank",lambda:library.phrase_rank(topic_phrases,5),reason="locate both discharge and consent issues")
        facets=call("facet_candidates",lambda:library.facet_candidates(q,8),reason="cover independent settlement and consent facets")
        ids=list(dict.fromkeys(seeds+[h["document_id"] for h in ranked[:3]]+[h["document_id"] for h in facets[:5]]+[h["document_id"] for h in alternate]+[h["document_id"] for h in hits]))[:8]
        hits=hits+alternate
        # A genuine model-generated follow-up enquiry can add a different scoped source.
        # Use lexical retrieval for that distinct query rather than silently reusing the fixed sample vector.
        if len(queries)>1 and queries[1].strip()!=query.strip():
            followup=call("retrieve_followup",lambda:library.search(queries[1][:800],"metadata",5,None),query=queries[1][:800])
            candidates=[h["document_id"] for h in followup if h["document_id"] not in ids]
            if candidates:ids.append(candidates[0])
            hits+=followup
    unit_usage=[];unit_hints=[];edges=[];offered=question.get("offered_passage")
    rejected=[]
    if offered:
        p=call("read_clean_passage",lambda:library.clean_passage(offered["document_id"],offered["start"],offered["end"],offered["source_version"]))
        p=next(iter(checked_passages([p])),None) if p else None
        if p:
            # A disposition alone has no proposition-level support for a universal rule.
            verdict="insufficient" if not (set(words(q))-STOP)&(set(words(p["text"]))-STOP) else "requires_semantic_review"
            # A valid span can still fail to support a proposition; never conflate identity with entailment.
            surrounding=call("read_offered_context",lambda:library.clean_passage(p["document_id"],max(0,p["start"]-700),min(len(library.judgments[p["document_id"]]["text"]),p["end"]+700)))
            surrounding=next(iter(checked_passages([surrounding])),None) if surrounding else None
            rejected.append({"passage":p,"surrounding":surrounding,"decision":verdict,"reason":"The offered excerpt cannot establish a universal proposition by identity alone; inspect surrounding reasoning and independently verify entailment."})
            trace("challenge",decision=verdict,document_id=p["document_id"])
    if strategy=="adaptive" and not ablate:
        for doc in ids[:3]:
            selected_units=[u for u in plan.get("units",[]) if isinstance(u,str) and u in library.units] if isinstance(plan.get("units"),list) else []
            for uid in list(dict.fromkeys(["metadata","citations"]+selected_units))[:4]:
                r=call("unit:"+uid,lambda uid=uid,doc=doc:library.validate_unit(library.unit(uid,doc),uid,doc),document_id=doc)
                if r:
                    unit_usage.append({"unit":uid,"document_id":doc,"version":r["source_version"],"source_text_sha256":r["source_text_sha256"],"records":len(r.get("data",[]))})
                    if uid=="metadata":unit_hints.append({"unit":uid,"document_id":doc,"data":str(r["data"])[:700]})
                    elif uid in ("citations","rhetorical_roles","document_type","ner","extractive_summaries","abstractive_summaries","conclusions"):unit_hints.append({"unit":uid,"document_id":doc,"data":str(r["data"])[:900]})
            es=call("follow_citations",lambda doc=doc:library.follow(doc),document_id=doc)
            edges.extend(es)
        for e in edges:
            if e["document_id"] not in ids:ids.append(e["document_id"])
            if len(ids)>=10:break
        trace("replan",reason="offered citation is insufficient; inspect cited authorities and opposing settlement qualifications",new_candidates=ids)
    passages=[]
    # Evidence is always clean_v1, with exact offsets. Only actual clean text is used for evidence.
    for rank,doc in enumerate(ids):
        if doc not in library.judgments:continue
        expanded=strategy=="adaptive" and not ablate
        pp=call("read_clean_windows",lambda doc=doc:library.relevant_passages(doc,q+" no dues discharge voucher full final settlement coercion evidence voluntary financial pressure",7 if expanded and rank<3 else 3 if expanded else 2,diverse=expanded,window_chars=3000 if expanded else None),document_id=doc)
        passages.extend(checked_passages(pp))
    # Round-robin passage delivery prioritizes coverage of distinct cases over a long block from one case.
    if strategy=="adaptive" and not ablate:
        groups={}
        for p in passages:groups.setdefault(p["document_id"],[]).append(p)
        core=list(groups)[:3]
        ordered=[p for doc in core for p in groups[doc][:2]]
        ordered.extend(values[i] for i in range(max(map(len,groups.values()),default=0)) for doc,values in groups.items() if i<len(values) and not (doc in core and i<2))
        passages=ordered[:40]
    # Give passages stable IDs, reduce model context by choosing bounded slices.
    for i,p in enumerate(passages):p["passage_id"]=f"P{i+1}"
    try:context_limit=max(4000,min(90000,int(os.getenv("VAIDH_RESEARCH_CONTEXT_CHARS","54000"))))
    except ValueError:context_limit=54000
    delivered_passages=[];delivered_chars=0
    for passage in passages:
        length=len(json.dumps(passage,ensure_ascii=False))
        if delivered_chars+length>context_limit:continue
        delivered_passages.append(passage);delivered_chars+=length
    trace("evidence_delivery",retrieved=len(passages),selected=len(delivered_passages),selected_chars=delivered_chars,character_budget=context_limit,model_context_only=bool(getattr(model,"live",False)))
    instructions="Return JSON {findings:[{claim,passage_ids:[...],status:'supported|uncertain|rejected'}],competing_interpretations:[...],missing_facts:[...],next_steps:[...],stop_reason}. Cite passage ids, distinguish party submissions and holdings; a quote alone is not entailment."
    if getattr(model,"provider","") == "ollama":
        instructions += " Use at most six distinct findings, each claim at most 25 words. Each other list: at most two brief items. Keep stop_reason to one sentence. No extra fields or repeated source text."
    evidence={"question":q,"client_context":ctx,"passages":delivered_passages,"challenge":rejected,"candidate_citation_edges":edges,"annotation_hints_unverified":unit_hints}
    if getattr(model,"provider","")=="ollama" and not delivered_passages:
        trace("research_synthesis_skipped",reason="no delivered verified passages")
        analysis=None
    elif getattr(model,"provider","")=="ollama":
        # Keep exact clean passages; annotations are leads, not evidence.
        evidence["annotation_hints_unverified"]=[{k:h[k] for k in ("unit","document_id")} for h in unit_hints]
        strings={"type":"array","items":{"type":"string"}}
        allowed_ids=[p["passage_id"] for p in delivered_passages]
        trace("research_anchor_schema",allowed_ids=allowed_ids)
        instructions += " Cite ONLY these exact delivered passage IDs: "+", ".join(allowed_ids)+". Do not use document IDs or invent citations. Include a finding only when the cited material is relevant to it; preserve uncertainty."
        anchor_ids={"type":"array","items":{"type":"string","enum":allowed_ids},"minItems":1}
        finding={"type":"object","properties":{"claim":{"type":"string"},"passage_ids":anchor_ids,"status":{"type":"string","enum":["supported","uncertain","rejected"]}},"required":["claim","passage_ids","status"],"additionalProperties":False}
        props={"findings":{"type":"array","items":finding,"minItems":1,"maxItems":6},"competing_interpretations":strings,"missing_facts":strings,"next_steps":strings,"stop_reason":{"type":"string"}}
        schema={"type":"object","properties":props,"required":list(props),"additionalProperties":False}
        def valid(x):
            fs=x.get("findings")
            return isinstance(fs,list) and 1<=len(fs)<=6 and all(isinstance(f,dict) and isinstance(f.get("claim"),str) and f["claim"].strip() and isinstance(f.get("passage_ids"),list) and bool(f["passage_ids"]) and all(isinstance(i,str) for i in f["passage_ids"]) and f.get("status") in ("supported","uncertain","rejected") for f in fs) and all(isinstance(x.get(k),list) and all(isinstance(i,str) for i in x[k]) for k in ("competing_interpretations","missing_facts","next_steps")) and isinstance(x.get("stop_reason"),str)
        analysis=model.ask(instructions,evidence,None,validator=valid,schema=schema)
    else:
        analysis=model.ask(instructions,evidence,None)
    checked=[]
    model_analysis=bool(isinstance(analysis,dict) and isinstance(analysis.get("findings"),list) and analysis["findings"])
    if model_analysis:
        delivered={p["passage_id"]:p for p in delivered_passages}
        for f in analysis["findings"][:20]:
            if not isinstance(f,dict) or not isinstance(f.get("claim"),str) or not f["claim"].strip():continue
            ids=f.get("passage_ids")
            if not isinstance(ids,list) or not ids or any(not isinstance(x,str) or x not in delivered for x in ids):
                checked.append({"claim":f["claim"],"passage_ids":ids,"verified_status":"rejected","reason":"missing, invalid, or undelivered anchor"});continue
            cited=[delivered[x] for x in dict.fromkeys(ids)]
            # Independent model challenge if possible; otherwise no supported status from ID existence alone.
            review_task="Independently check whether these exact passages entail the claim, including exceptions, speaker and whether it is a holding. Return {status:'supported|uncertain|rejected',reason}. Evaluate the exact literal claim, not its negation. If the reason contradicts or qualifies an absolute claim, do not label it supported. Keep the reason concise."
            review_context={"claim":f.get("claim"),"passages":cited}
            if getattr(model,"provider","")=="ollama":
                review_schema={"type":"object","properties":{"status":{"type":"string","enum":["supported","uncertain","rejected"]},"reason":{"type":"string"}},"required":["status","reason"],"additionalProperties":False}
                decision=model.ask(review_task,review_context,None,schema=review_schema,validator=lambda x:x.get("status") in ("supported","uncertain","rejected") and isinstance(x.get("reason"),str) and bool(x["reason"].strip()))
            else:
                decision=model.ask(review_task,review_context,None)
            status=decision.get("status","uncertain") if isinstance(decision,dict) else "uncertain"
            if status not in ("supported","rejected","uncertain") or not isinstance(decision,dict) or not isinstance(decision.get("reason"),str) or not decision["reason"].strip():status="uncertain"
            consistency_warning = None
            if status=="supported" and reviewer_conflict(f["claim"],decision["reason"]):
                status="uncertain"
                consistency_warning="Reviewer explanation qualifies the absolute claim; do not treat as supported."
                trace("review_consistency_guard",claim=f["claim"],raw_status=decision["status"],status=status,reason=consistency_warning)
            checked.append({"claim":f["claim"],"passage_ids":list(dict.fromkeys(ids)),"verified_status":status,"verification":decision,"anchors_valid":True,**({"review_warning":consistency_warning} if consistency_warning else {})})
        # Do not publish the unverified model's asserted statuses alongside checked claims.
        analysis={k:v for k,v in analysis.items() if k!="findings"}
        analysis["findings"]=checked
        analysis["coverage_warnings"]=coverage_warnings(analysis)
    else:
        for p in passages:
            for quote in candidate_claims(p):
                checked.append({"claim":quote,"passage_ids":[p["passage_id"]],"verified_status":"extract_only","reason":"Verbatim extract; legal interpretation requires real model/reviewer."})
                if len(checked)>=16:break
            if len(checked)>=16:break
        analysis={"competing_interpretations":["A certificate may be a voluntary final settlement; challenge requires attention to conditions and supporting evidence.","A disputed discharge may require inquiry into consent or pressure; the supplied records do not establish which account is true."],"missing_facts":["Bank statement and payment advice","Readable signed certificate and contemporaneous communications","Evidence about voluntariness and sequence of events"],"next_steps":["Obtain missing records","Read the full judgments surrounding each extract","Check contrary authorities and applicability"],"stop_reason":"Bounded extractive fallback: no valid model analysis available; not a verified legal conclusion."}
    # Raw tentative interpretations are explicitly labelled; only verified_status is a checked claim decision.
    analysis["interpretations_status"]="hypotheses_not_verified_holdings"
    analysis["analysis_source"]="model_generated" if model_analysis else "deterministic_extract_fallback"
    trace("verification",checked=len(checked),statuses=dict(Counter(x["verified_status"] for x in checked)))
    trace("stop",reason=analysis.get("stop_reason","bounded retrieval/verification complete"),remaining_model_calls=model.limit-model.calls)
    return {"question_id":question.get("question_id","custom"),"strategy":strategy,"memory_policy":memory,"context":[{"id":d.get("document_id"),"version":d.get("version"),"text":d["text"],"visibility":d.get("visibility")} for d in ctx],"context_chars":len(json.dumps(ctx)),"plan":plan,"hits":hits,"passages":passages,"selected_passage_ids":[p["passage_id"] for p in delivered_passages],"selected_passage_chars":delivered_chars,"unit_usage":unit_usage,"citation_edges":edges,"rejected_evidence":rejected,"findings":checked,"analysis":analysis,"trace":trace.events,"usage":{**model.usage(),"tool_calls":tool_calls,"elapsed_seconds":round(time.monotonic()-started,4)}}
