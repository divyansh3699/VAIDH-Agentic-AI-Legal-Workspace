"""Actual loopback HTTP requests using existing standard-library server; no browser needed."""
import json,tempfile,unittest,threading,urllib.request,urllib.error
from pathlib import Path
from http.server import ThreadingHTTPServer
import os
os.environ["VAIDH_PROVIDER"]="offline"
os.environ.pop("VAIDH_BGE_ENCODER",None)
import app
class TestHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory();cls.orig_results=app.RESULTS;app.RESULTS=Path(cls.tmp.name)
        if app.story is not None:app.story.store.close()
        app.story=None
        cls.server=ThreadingHTTPServer(("127.0.0.1",0),app.Handler);cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.base="http://127.0.0.1:"+str(cls.server.server_port)
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join()
        if app.story is not None:app.story.store.close();app.story=None
        app.RESULTS=cls.orig_results;cls.tmp.cleanup()
    def get(self,path):
        with urllib.request.urlopen(self.base+path,timeout=30) as r:return json.load(r)
    def post(self,path,data,status=200):
        req=urllib.request.Request(self.base+path,data=json.dumps(data).encode(),headers={"Content-Type":"application/json"})
        try:
            with urllib.request.urlopen(req,timeout=30) as r:self.assertEqual(r.status,status);return json.load(r)
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code,status);return json.load(exc)
    def test_http_dashboard_replay_status_scope_and_reset(self):
        with urllib.request.urlopen(self.base+"/",timeout=30) as r:self.assertIn("VAIDH",r.read().decode())
        self.assertEqual(self.get("/api/dashboard?actor=nisha")["progress"],0)
        r=self.post("/api/replay",{"actor":"nisha","strategy":"adaptive"});self.assertTrue(r["completed"]);s=r["dashboard"]
        self.assertEqual(s["progress"],16)
        p={x["source_versions"][0]["version"]:x for x in s["proposals"] if x.get("intent_id")=="hearing_reminder"}
        self.assertEqual(p["v1"]["status"],"cancelled_stale");self.assertEqual(p["v2"]["status"],"committed");self.assertEqual(p["v2"]["receipt_id"],"hearing-reminder-02")
        self.assertEqual(len(s["receipts"]),1);self.assertEqual(s["receipts"][0]["effect_count"],1)
        self.assertTrue(any(d["version"]=="v1" and not d["is_current"] for d in s["documents"] if d["document_id"]=="matter-a-response"))
        for name in ("meera","farah"):
            a=self.get("/api/dashboard?actor="+name)
            self.assertTrue(all(x["matter"]==a["actor"]["matter"] for x in a["documents"]))
            self.assertFalse(a["receipts"]);self.assertFalse(a["calendar"])
            self.assertFalse(any(m["can_forget"] for m in a["memory"]))
        self.post("/api/forget",{"actor":"meera","memory_id":"matter-a-response:v2"},403)
        self.post("/api/forget",{"actor":"farah","memory_id":"matter-a-response:v2"},403)
        self.post("/api/research",{"actor":"farah","question":"R01","strategy":"adaptive"},403)
        self.post("/api/research",{"actor":"meera","question":"R01","strategy":"adaptive"},403)
        ask=self.post("/api/ask",{"actor":"farah","question":"Open Aster matter A"});self.assertFalse(ask["sources"])
        forget=self.post("/api/forget",{"actor":"nisha","memory_id":"matter-a-response:v2"});self.assertTrue(forget["deleted"])
        self.assertFalse(any(m["memory_id"]=="matter-a-response:v2" for m in forget["dashboard"]["memory"]))
        reset=self.post("/api/reset",{"actor":"nisha"});self.assertEqual(reset["progress"],0)
    def test_http_independent_unit_and_isolated_benchmark(self):
        unit=self.post("/api/unit",{"actor":"nisha","unit":"metadata","document":"sc-012e230ed552c956"});self.assertEqual(unit["unit_id"],"metadata")
        b=self.post("/api/common",{"actor":"nisha","case":"C10","approach":"adaptive"});self.assertEqual(b["outcome"],"success");self.assertEqual(b["usage"]["model_calls"],0);self.assertEqual(b["receipts"]["r1"]["effect_count"],1)
        self.post("/api/common",{"actor":"nisha","case":"C10","approach":"bad"},400)
    def test_results_endpoint_serves_latest_without_overwriting_old(self):
        import time
        old=app.RESULTS/"summary.json";latest=app.RESULTS/"latest_summary.json"
        old.write_text('{"revision":"prior"}',encoding="utf-8")
        latest.write_text('{"revision":"enhanced"}',encoding="utf-8")
        os.utime(old,(time.time()-100,time.time()-100))
        self.assertEqual(self.get("/api/results")["revision"],"enhanced")
        self.assertEqual(json.loads(old.read_text(encoding="utf-8"))["revision"],"prior")
    def test_http_successful_research_ask_and_failed_reset(self):
        from unittest.mock import patch
        self.post("/api/reset",{"actor":"nisha"})
        catalog=self.get("/api/catalog");self.assertEqual(len(catalog["units"]),8);self.assertEqual(len(catalog["judgments"]),230)
        ask=self.post("/api/ask",{"actor":"nisha","question":"What is the disputed evidence?"})
        self.assertTrue(ask["sources"]);self.assertEqual(ask["usage"]["model_calls"],0)
        r=self.post("/api/research",{"actor":"nisha","question":"R01","strategy":"single"})
        self.assertTrue(r["passages"]);self.assertEqual(r["usage"]["model_calls"],0)
        self.assertTrue(any((app.RESULTS/"ui_research").glob("*.json")))
        with patch("app.Story",side_effect=RuntimeError("injected initialization failure")):
            self.post("/api/reset",{"actor":"nisha"},400)
        self.assertEqual(self.get("/api/dashboard?actor=nisha")["progress"],0)
        self.assertTrue(self.get("/api/results"))
if __name__=="__main__":unittest.main()
