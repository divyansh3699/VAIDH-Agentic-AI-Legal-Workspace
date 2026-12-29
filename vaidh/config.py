import os
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.getenv("VAIDH_DATA", ROOT / "VAIDH_Agentic_AI_Data_230")).expanduser().resolve()
RESULTS = Path(os.getenv("VAIDH_RESULTS", ROOT / "results")).expanduser().resolve()
def read_json(path):
    import json
    return json.loads(Path(path).read_text(encoding="utf-8"))
def read_jsonl(path):
    import json
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]

def result_path(path):
    """Use a portable project-relative path where possible; allow an independent output root."""
    path = Path(path).resolve()
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
