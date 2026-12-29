# VAIDH — Evidence-First Agentic Legal Workspace

An AI-assisted educational legal-workspace prototype developed for the Agentic AI Developer Internship assignment by Exploration Lab, IIT Kanpur. This project is a personal portfolio showcase, not an official laboratory product or evidence of internship selection.

## Highlights

- Adaptive agent orchestration and context management.
- Versioned SQLite memory and simulated actor-based access controls.
- Evidence retrieval, structured output and passage-anchor validation.
- Reactive, proactive and adaptive sandbox workflows.
- Approval-controlled writes, transactional receipts and recovery.
- Separate benchmark and evaluation modules.

## Architecture

```mermaid
flowchart TD
    U[User / simulated actor] --> UI[Browser dashboard]
    UI --> API[Python HTTP backend]
    CLI[Benchmark CLI] --> API2[Shared agent and story modules]
    API --> API2
    API2 --> M[Local Ollama model]
    API2 --> R[Research tools and supplied data]
    API2 --> S[Versioned SQLite state]
    API2 --> G[Permission and exact approval checks]
    G --> W[Sandbox worker and receipt]
    API2 --> T[Execution traces]
    W --> T
    T --> E[Independent evaluation]
```

## Technology

Python 3.10+, HTML, CSS, JavaScript, SQLite, NumPy, and Ollama with Qwen2.5:3B. The local implementation is a single-user simulated legal sandbox.

## Run locally

**Data prerequisite:** this repository contains source code and aggregate results only. The assessment dataset and raw evidence are intentionally omitted pending redistribution permission. To execute the application or the assessment benchmarks, obtain the original authorized dataset separately and place it under `VAIDH_Agentic_AI_Data_230/` in the repository root (or set `VAIDH_DATA` to its absolute path). The app is not standalone without that dataset.

Install Python and dependencies:

```powershell
python -m pip install -r requirements.txt
```

Install Ollama separately and download `qwen2.5:3b`. In PowerShell window 1, start the local server if it is not already running:

```powershell
$env:CUDA_VISIBLE_DEVICES="-1"
$env:OLLAMA_HOST="127.0.0.1:11435"
ollama serve
```

In another PowerShell window, from the repository root:

```powershell
$env:VAIDH_PROVIDER="ollama"
$env:VAIDH_MODEL="qwen2.5:3b"
$env:VAIDH_BASE_URL="http://127.0.0.1:11435/v1"
$env:VAIDH_LLM_TIMEOUT="420"
$env:VAIDH_RESEARCH_CONTEXT_CHARS="14000"
$env:VAIDH_OLLAMA_NUM_CTX="12288"
$env:VAIDH_PORT="8001"
python app.py
```

Open http://127.0.0.1:8001 in a browser. For Linux and macOS, use equivalent shell environment exports. CPU inference may take several minutes. The local model weights are not included.

## Experiments and evaluation

With authorized data, dependencies and provider configuration:

```powershell
python -m unittest discover -s tests -v
python experiments.py --live --common-only
python replay.py --strategy adaptive
python research_cli.py R01 --strategy adaptive
```

Results are written to the configured `VAIDH_RESULTS` directory (default `results/`). Use distinct result directories for repeated runs.

### Observed results — 28 December 2026

These are aggregate metrics from the saved original local experiments, not newly executed tests of the portfolio archive.

| Metric | Observed result |
|---|---:|
| Common-case live benchmark | 36/36 strict, qualified live passes |
| Adaptive story replay | 16/16 events completed |
| Story model calls | 5/5 successful, 0 model errors |
| Final targeted S03 research retry | 8/8 successful model calls, 0 model errors |
| Valid citation anchor identifiers in S03 retry | 6/6 |
| Approved reminder committed effect count | 1 |

The common benchmark is not the complete live comparative experiment matrix. Offline engineering comparisons are distinct from live model evaluations. The original story research output contained missing-anchor rejections; the later S03 result was an isolated post-fix retry. Anchor validity does not establish semantic entailment or legal correctness.

## Limitations

- The local 3B model can make reasoning mistakes and CPU inference is slow.
- Complete live comparative evaluations remain incomplete.
- The application is a fictional educational sandbox, not production authentication or legal advice.
- No supplied assignment materials, dataset, model weights, personal submission documents, raw traces or API secrets are intentionally bundled.
- The dataset and raw experimental evidence remain in the separate original assessment submission, not in this portfolio copy.

AI assistance was used in development and debugging. Local installation, model configuration, benchmark execution and failure investigation were performed during the project. No production deployment or affiliation with IIT Kanpur is claimed.

Keep this repository private until authorization to publish the assessment-specific source and results is confirmed.
