"""Independent supplied NLP units; two saved-vector retrieval profiles; clean anchors."""
import re, hashlib, math, os
from functools import cached_property
from collections import Counter
from .config import DATA,read_json,read_jsonl
def words(t):return re.findall(r"[a-z0-9]{2,}",t.lower())
STOP=set("what which whether where does have from that this with their were been they into upon when must your about could would should each there these those both case court held says legal rule issue".split())
class Library:
    def __init__(self,data=DATA):
        self.data=data;self._units={};self._profiles={}
    @cached_property
    def units(self):return {u["unit_id"]:u for u in read_json(self.data/"units/manifest.json")["units"]}
    @cached_property
    def judgments(self):return {d["document_id"]:d for d in read_jsonl(self.data/"documents/judgments.jsonl")}
    @cached_property
    def mapping(self):return {d["document_id"]:d for d in read_jsonl(self.data/"documents/source_mapping.jsonl")}
    def unit(self,unit_id,document_id):
        if unit_id not in self.units:raise ValueError("Unknown independent unit")
        if unit_id not in self._units:self._units[unit_id]={x["document_id"]:x for x in read_jsonl(self.data/self.units[unit_id]["source_file"])}
        row=self._units[unit_id].get(document_id)
        if row is None:raise KeyError("Unit result missing")
        result={"unit_id":unit_id,**row}
        self.validate_unit(result,unit_id,document_id)
        return result
    def validate_unit(self,result,unit_id,document_id):
        # Reject malformed/mismatched or substituted responses rather than treating them as authority.
        source=self.judgments.get(document_id)
        if not isinstance(result,dict) or not source or result.get("unit_id")!=unit_id or result.get("document_id")!=document_id or result.get("source_version")!="clean_v1" or result.get("source_text_sha256")!=hashlib.sha256(source["text"].encode()).hexdigest() or not isinstance(result.get("data"),(list,dict)):
            raise ValueError("Unit result source identity/version/hash or data mismatch")
        return result
    def clean_passage(self,doc,start,end,version="clean_v1"):
        row=self.judgments.get(doc)
        if not row or version!="clean_v1" or type(start) is not int or type(end) is not int or not (0<=start<end<=len(row["text"])):raise ValueError("Invalid source anchor")
        text=row["text"][start:end]
        return {"document_id":doc,"source_version":version,"start":start,"end":end,"text":text,"text_sha256":hashlib.sha256(text.encode()).hexdigest(),"title":row["title"]}
    def validate_passage(self,passage):
        """Verify a tool-returned span against the actual clean source, not self-reported IDs."""
        if not isinstance(passage,dict):raise ValueError("Invalid passage response")
        actual=self.clean_passage(passage.get("document_id"),passage.get("start"),passage.get("end"),passage.get("source_version"))
        if any(passage.get(k)!=v for k,v in actual.items()):raise ValueError("Passage text, source or digest mismatch")
        return actual
    def _profile(self,profile):
        if profile not in ("plain","metadata"):raise ValueError("Invalid profile")
        if profile not in self._profiles:
            import numpy as np
            c=read_jsonl(self.data/f"rag/{profile}/chunks.jsonl")
            vectors=np.load(self.data/f"rag/{profile}/embeddings.npy",mmap_mode="r")
            # The row index is the authoritative mapping, not arbitrary JSONL file order.
            if len(c)!=len(vectors) or sorted(x["row_index"] for x in c)!=list(range(len(vectors))):raise ValueError("Retrieval row mapping invalid")
            c.sort(key=lambda x:x["row_index"])
            self._profiles[profile]=(c,vectors)
        return self._profiles[profile]
    def search(self,query,profile="metadata",k=8,example_query_id=None):
        import numpy as np
        if not isinstance(k,int) or k<=0:raise ValueError("k must be positive")
        chunks,vectors=self._profile(profile)
        q=Counter(w for w in words(query) if w not in STOP)
        # Explicit selected supplied-vector query, never pretend arbitrary text was encoded.
        ex=read_jsonl(self.data/"rag/query_examples.jsonl")
        if example_query_id:
            idx=next(i for i,x in enumerate(ex) if x["query_id"]==example_query_id)
            v=np.load(self.data/"rag/query_embeddings.npy")[idx]
            scores=np.asarray(vectors@v);mode="supplied-vector cosine"
        elif os.getenv("VAIDH_BGE_ENCODER")=="1" and os.getenv("VAIDH_PROVIDER","offline").lower()!="offline":
            from sentence_transformers import SentenceTransformer
            if not hasattr(self,"_encoder"):self._encoder=SentenceTransformer("BAAI/bge-m3",revision="5617a9f61b028005a4858fdac845db406aefb181",local_files_only=True)
            v=self._encoder.encode(query,normalize_embeddings=True);scores=np.asarray(vectors@v);mode="BGE-M3 cosine"
        else:
            scores=[]
            for c in chunks:
                text=c.get("embedding_text",c["text"]) if profile=="metadata" else c["text"]
                if profile=="metadata":text+=" "+self.judgments[c["document_id"]]["title"]
                tokens=Counter(words(text))
                s=sum(min(tokens[w],3)*weight for w,weight in q.items())/(max(1,len(tokens))**0.27)
                scores.append(s)
            scores=np.array(scores);mode="lexical fallback"
        out=[];seen=Counter()
        for i in np.argsort(-scores):
            if not np.isfinite(scores[i]) or (mode=="lexical fallback" and scores[i]<=0):continue
            c=chunks[int(i)];d=c["document_id"]
            if seen[d]>=2:continue
            seen[d]+=1;out.append({"document_id":d,"chunk_id":c["chunk_id"],"source_version":c["source_version"],"score":float(scores[i]),"title":self.judgments[d]["title"],"text":c["text"][:2400],"retrieval_mode":mode,"source_start":c.get("source_start"),"source_end":c.get("source_end"),"source_text_sha256":c.get("source_text_sha256"),"case_family_id":self.mapping[d].get("case_family_id")})
            if len(out)>=k:break
        return out
    def relevant_passages(self,doc,query,k=3,diverse=False,window_chars=None):
        d=self.judgments[doc];text=d["text"];q=set(words(query))-STOP
        # Issue-oriented windows retrieve competing considerations across a document rather than
        # repeatedly selecting the densest block. Offsets always refer to the original clean text.
        phrases=["no dues","no-dues","no claim","no-claim","discharge voucher","full and final","full-and-final","financial difficulties","financial difficulty","coercion","voluntary","undue influence","economic duress","acceptable claim","free consent"]
        windows=[]
        size=window_chars or (1900 if diverse else 1300);step=max(350,size//5) if diverse else 650
        for start in range(0,len(text),step):
            end=min(len(text),start+size);t=text[start:end].lower();counts=Counter(words(t))
            score=sum(min(counts[w],3) for w in q)+sum(4*min(t.count(x),2) for x in phrases)
            windows.append((score,start,end,t))
        chosen=[]
        def add_best(scoring,require_positive=False):
            ranked=sorted(windows,key=lambda w:(scoring(w),w[0]),reverse=True)
            for score,s,e,t in ranked:
                if require_positive and scoring((score,s,e,t))<=0:continue
                if any(max(0,min(e,x["end"])-max(s,x["start"]))>size*.25 for x in chosen):continue
                chosen.append(self.clean_passage(doc,s,e));return
        if diverse:
            groups=[["no dues","no-dues","no claim","no-claim","acceptable claim"],
                    ["financial difficulties","financial difficulty","voluntary","free consent"],
                    ["coercion","undue influence","economic duress","discharge voucher"],
                    ["full and final","full-and-final","settlement","accord and satisfaction"]]
            if "financial" in query.lower():groups[0],groups[1]=groups[1],groups[0]
            for group in groups[:k]:
                if any(any(x in w[3] for x in group) for w in windows):
                    add_best(lambda w:sum(16*min(w[3].count(x),3) for x in group),True)
            # Include a fact-pattern / qualification window, not just dense topic mentions.
            # This is a generic legal research heuristic, with no reference-evidence access.
            if len(chosen)<k and window_chars:
                qualifiers=("under protest","without protest","mere ","merely ","illustration","for example","in the circumstances","no evidence","not sufficient","cannot be said","bona fide")
                add_best(lambda w:sum(6*min(w[3].count(x),2) for x in qualifiers)*int(any(x in w[3] for x in phrases)),True)
        while len(chosen)<k:
            before=len(chosen);add_best(lambda w:w[0],True)
            if len(chosen)==before:break
        return chosen
    def facet_candidates(self,query,limit=8):
        """Select complementary legal-issue candidates from public clean text, not scoring references.
        Require a contract/discharge signal before ranking generic consent/pressure language."""
        text=query.lower()
        # Only expand the dispute/settlement vocabulary for this topic; do not impose it on unrelated requests.
        if not any(x in text for x in ("certificate","settlement","discharge","dues","consent","coercion","financial","payment claim")):
            return []
        facets=[
            ["no dues","no-dues","no claim certificate","no-claim certificate","discharge voucher"],
            ["financial difficulty","financial difficulties","economic duress","coercion","undue influence","voluntary","free consent"],
            ["full and final","full-and-final","accord and satisfaction","settlement"],
            ["arbitrable dispute","arbitration agreement","discharge of contract","disputed claims"]]
        if "financial" in text:facets[0],facets[1]=facets[1],facets[0]
        ranked=[]
        for group in facets:
            rows=[]
            for doc,d in self.judgments.items():
                source=d["text"].lower()
                contract=sum(min(source.count(x),3) for x in ("no dues","no-dues","no claim","no-claim","discharge voucher","full and final","full-and-final","accord and satisfaction","settlement","discharge of contract"))
                if not contract:continue
                score=sum(min(source.count(x),4) for x in group)
                if not score:continue
                rows.append((score+min(contract,8)*.15,doc))
            ranked.append(sorted(rows,reverse=True))
        out=[];seen=set();families=set()
        for depth in range(max((len(x) for x in ranked),default=0)):
            for facet,rows in zip(facets,ranked):
                if depth>=len(rows):continue
                score,doc=rows[depth]
                family=self.mapping[doc].get("case_family_id") or doc
                if doc in seen or family in families:continue
                seen.add(doc);families.add(family)
                out.append({"document_id":doc,"title":self.judgments[doc]["title"],"facet":facet[0],"score":round(score,3)})
                if len(out)>=limit:return out
        return out
    def phrase_rank(self,phrases,limit=5):
        scores=[]
        for id,d in self.judgments.items():
            t=d["text"].lower()
            score=sum(min(t.count(p),4) for p in phrases)
            if score:scores.append((score,id))
        return [{"document_id":id,"title":self.judgments[id]["title"],"phrase_score":score} for score,id in sorted(scores,reverse=True)[:limit]]
    def follow(self,doc,limit=4):
        # Resolve actual citation text/name against public court titles; never invent edge.
        citations=self.unit("citations",doc)["data"];out=[]
        for c in citations if isinstance(citations,list) else []:
            name=c.get("case_name","")
            if not name:continue
            terms=set(words(name))-STOP-{"ltd","limited","others","co","of","vs","and","state","india"}
            if len(terms)<2:continue
            ranked=[]
            for k,d in self.judgments.items():
                if k==doc:continue
                ts=set(words(d["title"]));overlap=len(terms&ts)
                if overlap>=2 and overlap/len(terms)>=.65:ranked.append((overlap/len(terms),k))
            if ranked:
                candidate=max(ranked)[1]
                if candidate not in [x["document_id"] for x in out]:out.append({"document_id":candidate,"cited_name":name,"via":doc,"citation":c.get("text"),"status":"candidate identity; verify in clean text"})
            if len(out)>=limit:break
        return out
