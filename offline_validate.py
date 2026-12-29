"""Reproducible no-install / no-key offline validation. Run from the project folder."""
import json,os,sys,subprocess,time,shutil,re,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parent
RUN=ROOT/"results"/"new_validation"/(time.strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:6]);OUT=RUN/"validation";OUT.mkdir(parents=True,exist_ok=False)
env=os.environ.copy()
env["PYTHONUTF8"]="1";env["PYTHONIOENCODING"]="utf-8";env["VAIDH_PROVIDER"]="offline";env["VAIDH_RESULTS"]=str(RUN)
for k in ("GEMINI_API_KEY","OPENAI_API_KEY","VAIDH_MODEL","VAIDH_BASE_URL","VAIDH_BGE_ENCODER","VAIDH_USD_INPUT_PER_MILLION","VAIDH_USD_OUTPUT_PER_MILLION"):env.pop(k,None)
report={"provider":"offline","credentials_configured":False,"install_performed":False,"commands":[]}
def run(label,args):
    start=time.monotonic();r=subprocess.run(args,cwd=ROOT,env=env,capture_output=True,text=True,encoding="utf-8",errors="replace")
    f=OUT/(label+".txt");f.write_text(r.stdout+r.stderr,encoding="utf-8")
    report["commands"].append({"name":label,"args":args,"exit_code":r.returncode,"seconds":round(time.monotonic()-start,3),"log":str(f.relative_to(ROOT))})
    print(f"{label}: exit {r.returncode} ({report['commands'][-1]['seconds']}s)",flush=True)
    return r.returncode
rc=0
rc|=run("environment",[sys.executable,"-c","import sys,sqlite3,numpy,os;print('Python',sys.version.split()[0]);print('SQLite',sqlite3.sqlite_version);print('NumPy',numpy.__version__);print('Provider',os.environ['VAIDH_PROVIDER']);print('Keys configured',bool(os.getenv('GEMINI_API_KEY') or os.getenv('OPENAI_API_KEY')))"])
rc|=run("dataset",[sys.executable,"VAIDH_Agentic_AI_Data_230/verify_data.py"])
rc|=run("unit_tests",[sys.executable,"-m","unittest","discover","-s","tests","-v"])
rc|=run("story_replay",[sys.executable,"replay.py","--strategy","adaptive"])
rc|=run("experiments",[sys.executable,"experiments.py","--offline"])
node=shutil.which("node")
if node:
    js=re.search(r"<script>(.*?)</script>",(ROOT/"web/index.html").read_text(encoding="utf-8"),re.S).group(1)
    (OUT/"dashboard.js").write_text(js,encoding="utf-8")
    rc|=run("js_syntax",[node,"--check",str(OUT/"dashboard.js")])
else:report["js_syntax"]="not run: node unavailable"
report["browser_visual"]="not performed by this test driver; inspect locally using an existing browser"
report["note"]="Official offline benchmark may report all trials failed due to required model_calls=0; experiment process exit is not an official benchmark pass."
(OUT/"validation_summary.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
raise SystemExit(1 if rc else 0)
