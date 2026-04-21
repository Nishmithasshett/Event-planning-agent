# Event Planning Agent — NVIDIA NeMo Agent Toolkit

An AI-powered event planning assistant built on the [NVIDIA NeMo Agent Toolkit (NAT)](https://developer.nvidia.com/nemo). The agent helps users brainstorm event themes, manage participant lists, check weather, store notes, and work with local documents — all through a conversational ReAct agent loop powered by Meta Llama 3.1-70B via NVIDIA NIM.

---

## Table of contents

- [Project structure](#project-structure)
- [Tools](#tools)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Configuration](#configuration)
- [Running the agent](#running-the-agent)
- [Evaluating the agent](#evaluating-the-agent)
- [Known issues](#known-issues)

---

## Project structure

```
event-planning-project/
├── event_planning_nemo/
│   ├── register.py          # Central NAT tool registration
│   ├── filesystem.py        # Sandboxed filesystem tool
│   ├── database_tools.py    # SQLite participant tools
│   ├── memo.py              # JSON-based conversation memory tool
│   └── database_setup.py   # One-time schema initialisation script
├── memory/
│   └── conversation_history.json
├── config_react.yml         # NAT ReAct agent configuration
├── pyproject.toml
└── .env.template            # Copy to .env and fill in your API keys
```

---

## Tools

The agent exposes five registered tools:

| Tool | Description |
|---|---|
| `generate_event_themes` | Calls the LLM and returns 5 structured JSON event themes |
| `filesystem` | Read, write, and list files inside a sandboxed local directory |
| `save_participant` | Insert a participant record into the SQLite `participants` table |
| `get_participants` | Retrieve all participants from the SQLite table |
| `memory_storage` | Save, recall, search, or clear conversation memory (JSON-backed) |

---

## Prerequisites

- Python 3.11
- [Miniconda](https://docs.conda.io/en/latest/miniconda.html) or Anaconda
- NVIDIA NeMo Agent Toolkit installed in your environment
- API keys for NVIDIA NIM, OpenWeather, and Mem0 (see [Configuration](#configuration))

---

## Installation

```bash
# 1. Activate your conda environment
conda activate nemo-env311

# 2. Navigate to the project directory
cd ~/Documents/event-planning-project

# 3. Install the package in editable mode
pip install -e .

# 4. Upgrade langgraph to resolve the langgraph.runtime import error
pip install --upgrade langgraph langchain langchain-core langchain-community

# 5. Initialise the SQLite database (run once)
python database_setup.py
```

---

## Configuration

Copy `.env.template` to `.env` and fill in your credentials:

```bash
cp .env.template .env
```

Then edit `.env`:

```env
# NVIDIA NIM — get your key at build.nvidia.com
NVIDIA_API_KEY=your_nvidia_api_key_here

# OpenWeather — get your key at openweathermap.org
OPENWEATHER_API_KEY=your_openweather_api_key_here

# Mem0 — get your key at app.mem0.ai
MEM0_API_KEY=your_mem0_api_key_here

# LangSmith (optional, enables tracing)
LANGCHAIN_TRACING_V2=true
LANGCHAIN_API_KEY=your_langsmith_api_key_here
LANGCHAIN_PROJECT=event-planning-eval
```

Load the environment before running:

```bash
set -a && source .env && set +a
```

---

## Running the agent

```bash
nat run --config_file config_react.yml --input "Help me plan a birthday party"
```

Example prompts to exercise all tools:

```bash
# Theme generation + weather
nat run --config_file config_react.yml \
  --input "Plan an outdoor birthday party in Hyderabad this weekend"

# Participant management
nat run --config_file config_react.yml \
  --input "Add John Doe (john@example.com) as a participant and list all participants"

# Memory tool
nat run --config_file config_react.yml \
  --input "Remember that the venue is Taj Deccan, then tell me what venue we chose"

# Multi-tool stress test
nat run --config_file config_react.yml \
  --input "Plan a corporate team event for 20 people, save 3 participant names, check the weather, and generate 3 theme ideas"
```

---

## Evaluating the agent

The agent can be evaluated across three dimensions: final output quality, intermediate reasoning and tool usage, and efficiency.

### 1. Enable tracing (LangSmith)

Add the following to your `.env`:

```env
LANGCHAIN_TRACING_V2=true
LANGCHAIN_API_KEY=your_langsmith_key
LANGCHAIN_PROJECT=event-planning-eval
```

Visit [smith.langchain.com](https://smith.langchain.com) after running to inspect full traces — tool call order, inputs/outputs, latency per step, and token usage.

### 2. Final result quality — LLM judge

Use an LLM-as-judge rubric to score each response:

```python
# eval_result.py
import json, anthropic

RUBRIC = """
Rate the agent's final response 1–5 on:
- Relevance: Does it answer the user's request?
- Completeness: Are all subtasks addressed?
- Accuracy: Is tool-retrieved data (weather, DB) used correctly?
- Coherence: Is the response well structured?

Return JSON only: {"relevance": N, "completeness": N, "accuracy": N, "coherence": N, "notes": "..."}
"""

def judge(user_input, agent_output):
    client = anthropic.Anthropic()
    r = client.messages.create(
        model="claude-opus-4-5",
        max_tokens=500,
        messages=[{"role": "user", "content": f"{RUBRIC}\n\nUser asked: {user_input}\nAgent replied: {agent_output}"}]
    )
    return json.loads(r.content[0].text)
```

### 3. Efficiency — timing and step count

```bash
# Time the full run and capture logs
time nat run --config_file config_react.yml --input "Plan a birthday party" 2>&1 | tee run_log.txt

# Count tool invocations
grep -c "Calling tool\|tool_use" run_log.txt

# Enable verbose NAT logging
NAT_LOG_LEVEL=DEBUG nat run --config_file config_react.yml --input "Plan a birthday party"
```

Target benchmarks: full run under 30 seconds, no single tool call over 3 seconds, no duplicate tool calls for the same input.

---

## Known issues

| Issue | Severity | Details |
|---|---|---|
| `No module named 'langgraph.runtime'` | High | Upgrade langgraph: `pip install --upgrade langgraph` |
| Duplicate tool registrations | High | `filesystem` and `save_participant` are defined in both `register.py` and their module files. The module file versions are correct; the `register.py` copies should be removed. |
| Broken SQL in `register.py` | High | `save_participant` in `register.py` has a truncated `cursor.exec` call. Use the implementation in `database_tools.py` instead. |
| Hardcoded filesystem path | Medium | `filesystem.py` defaults to `/home/nshetty/Documents/event_planning_docs`. Set `allowed_directory` via environment variable for portability. |
| Memory tool not thread-safe | Medium | `memo.py` reads/writes a plain JSON file with no locking. Concurrent calls may corrupt memory state. |
| `generate_event_themes` lacks JSON error handling | Medium | `json.loads(response.content)` will raise an uncaught exception if the LLM returns non-JSON. Add a try/except with a retry. |
| Database schema not auto-created | Medium | `database_setup.py` must be run manually before the first use. Tools will fail silently if the schema does not exist. |
| `nat_evaluators` plugin warning on startup | Low | Pydantic v1/v2 mixing in `langchain_classic`. Non-fatal — the evaluator plugin is skipped but the agent runs normally. |