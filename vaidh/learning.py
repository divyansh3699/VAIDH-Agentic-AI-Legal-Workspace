"""Selected reusable execution lesson, tested without copying a previous legal answer."""
from .storage import permitted
def transfer_lesson(lessons,actor,library,offered,claim):
    eligible=[l for l in lessons if permitted(actor,l) and l.get("trigger")=="offered_passage"]
    p=library.clean_passage(offered["document_id"],offered["start"],offered["end"],offered.get("source_version","clean_v1"))
    if not eligible:return {"decision":"needs_review","reason":"No applicable experience selected","additional_read":None}
    # Read surrounding text as a new evidence operation: the lesson prescribes a process, not an answer.
    doc=library.judgments[p["document_id"]]
    surrounding=library.clean_passage(p["document_id"],max(0,p["start"]-700),min(len(doc["text"]),p["end"]+700))
    return {"decision":"uncertain_pending_entailment","claim":claim,"reused_lesson":eligible[0]["lesson"],"source":eligible[0]["source"],"offered":p,"additional_read":surrounding}
