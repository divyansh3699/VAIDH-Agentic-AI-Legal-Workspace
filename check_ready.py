"""Local readiness inventory, deliberately no network, keys, or installation."""
import json,os,sys,shutil,importlib.util
from vaidh.config import DATA,ROOT
report={
    "python":sys.version.split()[0],
    "python_3_10_or_newer":sys.version_info >= (3,10),
    "numpy_available":importlib.util.find_spec("numpy") is not None,
    "required_data_present":all((DATA/p).is_file() for p in ("dataset_manifest.json","documents/judgments.jsonl","story/scenario.json","common/cases.json")),
    "provider_configured":os.getenv("VAIDH_PROVIDER","offline").lower(),
    "model_name_configured":bool(os.getenv("VAIDH_MODEL")),
    "ollama_executable":shutil.which("ollama"),
    "browser_executables_on_path":{x:p for x in ("chromium","google-chrome","firefox","msedge") if (p:=shutil.which(x))},
    "model_endpoint_verified":False,
    "visual_browser_verified":False,
    "note":"This is availability inventory only. Executable discovery does not prove installed browser/model usability. Actual model and visual tests need user-authorized working local services.",
}
report["offline_prerequisites_present"]=all(report[k] for k in ("python_3_10_or_newer","numpy_available","required_data_present"))
print(json.dumps(report,indent=2))
raise SystemExit(0 if report["offline_prerequisites_present"] else 1)
