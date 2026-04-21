# eval/langsmith_eval.py
#
# LangSmith Offline Evaluation — Event Planning Agent
#
# Flow:
#   1. Create (or reuse) a LangSmith Dataset from TC01–TC04
#   2. Run the NAT agent on each example
#   3. Score with Ollama/Mistral as LLM-as-a-Judge
#   4. Push scores to LangSmith → view at smith.langchain.com
#
# Requirements:
#   pip install langsmith requests
#
# Environment variables to set before running:
#   export LANGCHAIN_API_KEY="ls__xxxx"        # Your LangSmith API key
#   export LANGCHAIN_PROJECT="event-planner-eval"  # Project name in LangSmith UI

import os
import json
import subprocess
import requests
from datetime import datetime
from langsmith import Client
from langsmith.evaluation import evaluate
from langsmith.schemas import Run, Example

# ── Config ──────────────────────────────────────────────────────────────────

LANGSMITH_DATASET_NAME = "event-planner-tc01-tc04"   # Created once, reused on reruns
OLLAMA_URL             = "http://localhost:11434/api/generate"
OLLAMA_MODEL           = "mistral"
NAT_CONFIG             = "config_react.yml"           # path relative to project root

# ── Dataset: TC01–TC04 ───────────────────────────────────────────────────────

TEST_CASES = [
    {
        "id": "TC01",
        "name": "Theme + Weather",
        "prompt": "Plan an outdoor birthday party in Hyderabad this weekend",
        "expected_tools": ["theme_generator", "weather_checker"],
    },
    {
        "id": "TC02",
        "name": "Participant Management",
        "prompt": "Add John Doe (john@example.com, TechCorp, Engineer) as participant and list all participants",
        "expected_tools": ["save_participant_tool", "get_participants_tool"],
    },
    {
        "id": "TC03",
        "name": "Memory Recall",
        "prompt": "Remember that the venue is Taj Deccan, then tell me what venue we chose",
        "expected_tools": ["memory_tool"],
    },
    {
        "id": "TC04",
        "name": "Multi-Tool Stress Test",
        "prompt": "Plan a corporate team event for 20 people, save 3 participant names, check the weather in Hyderabad, and generate theme ideas",
        "expected_tools": ["theme_generator", "weather_checker", "save_participant_tool", "get_participants_tool"],
    },
]

# ── Step 1: Create or Reuse LangSmith Dataset ────────────────────────────────

def get_or_create_dataset(client: Client) -> str:
    """
    Creates the dataset in LangSmith if it doesn't exist yet.
    Returns the dataset ID.
    On reruns, it finds the existing dataset by name and skips creation.
    """
    # Check if dataset already exists
    datasets = list(client.list_datasets(dataset_name=LANGSMITH_DATASET_NAME))
    if datasets:
        dataset = datasets[0]
        print(f"  ✓ Reusing existing dataset: '{LANGSMITH_DATASET_NAME}' (id: {dataset.id})")
        return str(dataset.id)

    # Create fresh dataset
    dataset = client.create_dataset(
        dataset_name=LANGSMITH_DATASET_NAME,
        description="Event Planning Agent — TC01 to TC04 offline evaluation dataset",
    )
    print(f"  ✓ Created dataset: '{LANGSMITH_DATASET_NAME}' (id: {dataset.id})")

    # Upload each test case as an Example
    # inputs  → what goes into the agent
    # outputs → reference/expected output (used by some evaluators; here we store expected_tools)
    for tc in TEST_CASES:
        client.create_example(
            dataset_id=dataset.id,
            inputs={
                "prompt": tc["prompt"],
                "id":     tc["id"],
                "name":   tc["name"],
            },
            outputs={
                "expected_tools": tc["expected_tools"],
                # No ground-truth answer — judge scores freely
            },
            metadata={"test_id": tc["id"]},
        )
        print(f"    + Added {tc['id']}: {tc['name']}")

    return str(dataset.id)

# ── Step 2: Agent Runner ─────────────────────────────────────────────────────

def run_agent(inputs: dict) -> dict:
    """
    Called by LangSmith evaluate() for each dataset example.
    Receives the 'inputs' dict we stored, returns a dict with the agent output.
    """
    prompt = inputs["prompt"]

    result = subprocess.run(
        ["nat", "run", "--config_file", NAT_CONFIG, "--input", prompt],
        capture_output=True,
        text=True,
        timeout=120,
    )

    full_output = result.stdout + result.stderr

    # Extract Final Answer if present
    if "Final Answer:" in full_output:
        agent_output = full_output.split("Final Answer:")[-1].strip()[:2000]
    else:
        agent_output = full_output[-2000:] if full_output else "ERROR: empty agent output"

    return {
        "output":      agent_output,
        "full_output": full_output,   # stored for tool-coverage reference
        "exit_code":   result.returncode,
    }

# ── Step 3: Ollama/Mistral LLM-as-a-Judge Evaluators ────────────────────────
#
# LangSmith evaluators receive:
#   run     → the Run object (contains run.outputs from run_agent)
#   example → the Example object (contains example.inputs and example.outputs)
# Each evaluator must return:
#   {"key": "metric_name", "score": float_between_0_and_1}
#
# We score 1–5 from Mistral and normalise to 0–1 for LangSmith.

RUBRIC = """
You are an expert evaluator for an AI event planning assistant.
Score ONLY the dimension asked on a 1–5 scale.
Return ONLY valid JSON with a single key "score" and a single key "reason".
Example: {{"score": 4, "reason": "mostly complete but missed one subtask"}}

Dimension to score: {dimension}
Definition:
  relevance:    Does the response directly answer the user's request?
  completeness: Are all subtasks addressed?
  accuracy:     Is retrieved data (weather, themes, participants) used correctly?
  coherence:    Is the response well-structured and easy to follow?

User asked: {user_input}

Agent replied:
{agent_output}
"""

def _call_ollama(dimension: str, user_input: str, agent_output: str) -> dict:
    """Call Ollama and return parsed JSON with score + reason."""
    prompt = RUBRIC.format(
        dimension=dimension,
        user_input=user_input,
        agent_output=agent_output,
    )
    resp = requests.post(
        OLLAMA_URL,
        json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False, "format": "json"},
        timeout=120,
    )
    resp.raise_for_status()
    raw = resp.json().get("response", "{}").strip()
    raw = raw.replace("```json", "").replace("```", "").strip()
    return json.loads(raw)


def make_judge_evaluator(dimension: str):
    """
    Factory that returns a LangSmith-compatible evaluator function
    for a given dimension (relevance / completeness / accuracy / coherence).
    """
    def evaluator(run: Run, example: Example) -> dict:
        agent_output = (run.outputs or {}).get("output", "")
        user_input   = (example.inputs or {}).get("prompt", "")

        try:
            result = _call_ollama(dimension, user_input, agent_output)
            raw_score = float(result.get("score", 1))
            # Normalise 1–5 → 0–1 for LangSmith
            normalised = round((raw_score - 1) / 4, 2)
            return {
                "key":     dimension,
                "score":   normalised,
                "comment": result.get("reason", ""),
            }
        except Exception as e:
            return {"key": dimension, "score": 0.0, "comment": f"Judge error: {e}"}

    evaluator.__name__ = f"judge_{dimension}"   # LangSmith uses __name__ as label
    return evaluator


# Build all 4 evaluator functions
evaluators = [
    make_judge_evaluator("relevance"),
    make_judge_evaluator("completeness"),
    make_judge_evaluator("accuracy"),
    make_judge_evaluator("coherence"),
]

# ── Step 4: Main ─────────────────────────────────────────────────────────────

def main():
    print("\n" + "="*60)
    print("  LangSmith Offline Evaluation — Event Planning Agent")
    print("="*60)

    # Validate env vars
    api_key = os.environ.get("LANGCHAIN_API_KEY", "")
    if not api_key:
        print("\n  ✗ LANGCHAIN_API_KEY not set or invalid.")
        print("    Run:  export LANGCHAIN_API_KEY='ls__your_key_here'")
        return

    project = os.environ.get("LANGCHAIN_PROJECT", "event-planner-eval")
    print(f"\n  API key : {api_key[:12]}...")
    print(f"  Project : {project}")

    # Check Ollama
    try:
        requests.get("http://localhost:11434", timeout=5)
        print(f"  Judge   : Ollama/{OLLAMA_MODEL} ✓")
    except Exception:
        print("  ✗ Ollama not reachable. Run: ollama serve")
        return

    # Init LangSmith client
    client = Client(api_key=api_key)

    # Step 1 — Dataset
    print("\n── Step 1: Dataset ──────────────────────────────────────")
    dataset_id = get_or_create_dataset(client)

    # Step 2+3 — Run evaluation
    print("\n── Step 2: Running Experiment ───────────────────────────")
    experiment_name = f"event-planner-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    print(f"  Experiment: {experiment_name}")
    print("  This will take a few minutes (4 agent runs + 4×4 judge calls)...\n")

    results = evaluate(
        run_agent,                          # function: inputs → outputs
        data=LANGSMITH_DATASET_NAME,        # dataset name or id
        evaluators=evaluators,              # list of evaluator functions
        experiment_prefix=experiment_name,
        client=client,
        metadata={
            "agent": "nat react_agent",
            "judge": f"ollama/{OLLAMA_MODEL}",
            "version": "1.0",
        },
        max_concurrency=1,                  # run sequentially (safe for local Ollama)
    )

    # Step 4 — Print local summary
    print("\n── Step 3: Local Summary ────────────────────────────────")
    print(f"{'Example':<35} {'Relevance':<12} {'Completeness':<14} {'Accuracy':<10} {'Coherence'}")
    print("-"*80)

    for r in results:
        name    = r.get("example", {}).get("inputs", {}).get("name", "?")
        fb      = r.get("evaluation_results", {}).get("results", [])
        scores  = {f["key"]: round(f["score"] * 5, 1) for f in fb if "key" in f and "score" in f}
        rel     = scores.get("relevance",    "—")
        com     = scores.get("completeness", "—")
        acc     = scores.get("accuracy",     "—")
        coh     = scores.get("coherence",    "—")
        print(f"  {name:<33} {str(rel):<12} {str(com):<14} {str(acc):<10} {coh}")

    print("\n" + "="*60)
    print("  ✅ Experiment complete!")
    print(f"  🔗 View results at: https://smith.langchain.com")
    print(f"     → Projects → {project} → Experiments → {experiment_name}")
    print("="*60 + "\n")

if __name__ == "__main__":
    main()