# eval/run_eval.py
import json
import subprocess
import requests
from datetime import datetime

# ── LLM Judge (Ollama / Mistral) ───────────────────────────────────────────

OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "mistral"

RUBRIC = """
You are an expert evaluator for an AI event planning assistant.
Score the agent's final response on 4 dimensions (1-5 scale):

- relevance:    Does it directly answer the user's request?
- completeness: Are all subtasks addressed (tools used, data retrieved)?
- accuracy:     Is tool-retrieved data (weather, DB, themes) used correctly?
- coherence:    Is the response well-structured and easy to follow?

Return ONLY valid JSON, no explanation, no markdown fences:
{"relevance": N, "completeness": N, "accuracy": N, "coherence": N, "notes": "one line summary"}
"""

def judge(user_input: str, agent_output: str) -> dict:
    """Call local Ollama/Mistral to score the agent response."""
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": f"{RUBRIC}\n\nUser asked: {user_input}\n\nAgent replied:\n{agent_output}",
        "stream": False,
        "format": "json",   # Ollama JSON mode — forces valid JSON output
    }
    response = requests.post(OLLAMA_URL, json=payload, timeout=120)
    response.raise_for_status()
    raw = response.json().get("response", "").strip()
    # Strip markdown fences just in case
    raw = raw.replace("```json", "").replace("```", "").strip()
    return json.loads(raw)

# ── Agent Runner ────────────────────────────────────────────────────────────

def run_agent(prompt: str, config: str = "config_react.yml") -> str:
    """Runs the NAT agent and captures output."""
    result = subprocess.run(
        ["nat", "run", "--config_file", config, "--input", prompt],
        capture_output=True,
        text=True,
        timeout=120
    )
    # Combine stdout + stderr (NAT logs to stderr)
    full_output = result.stdout + result.stderr

    # ── DEBUG: print raw output so you can see what the agent returns ──
    print(f"\n  ── RAW AGENT OUTPUT ({len(full_output)} chars) ──")
    print(full_output[:500] if full_output else "  [EMPTY OUTPUT]")
    print(f"  ── END RAW OUTPUT ──")
    if result.returncode != 0:
        print(f"  ⚠ Agent exit code: {result.returncode}")

    # Extract Final Answer if present
    if "Final Answer:" in full_output:
        final = full_output.split("Final Answer:")[-1].strip()
        return final[:2000]  # truncate for judge

    return full_output[-2000:] if full_output else "ERROR: Agent returned empty output"

# ── Test Cases ──────────────────────────────────────────────────────────────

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

# ── Scoring ─────────────────────────────────────────────────────────────────

def tool_coverage_score(agent_output: str, expected_tools: list) -> dict:
    """Check which expected tools appear to have been called."""
    tool_patterns = {
        "theme_generator":      ["theme_generator", "generate_event_themes", "themes"],
        "weather_checker":      ["weather_checker", "check_weather", "weather"],
        "save_participant_tool":["save_participant", "participant saved", "saved successfully"],
        "get_participants_tool":["get_participants", "participants", "total_count"],
        "memory_tool":          ["memory_tool", "memory_storage", "recall", "save"],
    }
    found, missing = [], []
    for tool in expected_tools:
        patterns = tool_patterns.get(tool, [tool])
        if any(p.lower() in agent_output.lower() for p in patterns):
            found.append(tool)
        else:
            missing.append(tool)
    score = len(found) / len(expected_tools) if expected_tools else 1.0
    return {"score": round(score, 2), "found": found, "missing": missing}

# ── Main Evaluation Loop ─────────────────────────────────────────────────────

def main():
    # Verify Ollama is reachable before starting
    print("\n" + "="*60)
    print("  Checking Ollama connection...")
    try:
        r = requests.get("http://localhost:11434", timeout=5)
        print(f"  ✓ Ollama is running (status {r.status_code})")
    except Exception as e:
        print(f"  ✗ Ollama not reachable: {e}")
        print("    → Start it with:  ollama serve")
        print("    → Then retry:     python run_eval.py")
        return

    print("\n" + "="*60)
    print("  EVENT PLANNING AGENT — LLM-as-a-Judge Evaluation")
    print(f"  Judge model: {OLLAMA_MODEL} (local Ollama)")
    print("="*60)

    results = []

    for tc in TEST_CASES:
        print(f"\n▶ Running {tc['id']}: {tc['name']}")
        print(f"  Prompt: {tc['prompt'][:60]}...")

        # Run agent
        try:
            agent_output = run_agent(tc["prompt"])
            print(f"  ✓ Agent responded ({len(agent_output)} chars)")
        except subprocess.TimeoutExpired:
            agent_output = "TIMEOUT: Agent did not respond within 120 seconds"
            print(f"  ✗ Timeout!")
        except Exception as e:
            agent_output = f"ERROR: {str(e)}"
            print(f"  ✗ Error: {e}")

        # LLM Judge scoring
        try:
            scores = judge(tc["prompt"], agent_output)
            avg = round(sum([
                scores["relevance"],
                scores["completeness"],
                scores["accuracy"],
                scores["coherence"]
            ]) / 4, 2)
            scores["average"] = avg
            print(f"  📊 Scores → Relevance:{scores['relevance']} | Completeness:{scores['completeness']} | Accuracy:{scores['accuracy']} | Coherence:{scores['coherence']} | Avg:{avg}")
            print(f"  📝 Notes: {scores.get('notes', '')}")
        except Exception as e:
            scores = {"error": str(e), "average": 0}
            print(f"  ✗ Judge error: {e}")

        # Tool coverage check
        tool_cov = tool_coverage_score(agent_output, tc["expected_tools"])
        print(f"  🔧 Tool Coverage: {tool_cov['score']*100:.0f}% | Found: {tool_cov['found']} | Missing: {tool_cov['missing']}")

        results.append({
            "id": tc["id"],
            "name": tc["name"],
            "prompt": tc["prompt"],
            "agent_output": agent_output,
            "scores": scores,
            "tool_coverage": tool_cov,
        })

    # ── Summary Scorecard ─────────────────────────────────────────────────
    print("\n" + "="*60)
    print("  FINAL SCORECARD")
    print("="*60)
    print(f"{'ID':<6} {'Test':<30} {'Avg Score':<12} {'Tool Cov'}")
    print("-"*60)
    for r in results:
        avg = r["scores"].get("average", "ERR")
        cov = f"{r['tool_coverage']['score']*100:.0f}%"
        print(f"{r['id']:<6} {r['name']:<30} {str(avg):<12} {cov}")

    # Overall average
    valid = [r["scores"]["average"] for r in results if "average" in r["scores"] and isinstance(r["scores"]["average"], (int, float)) and r["scores"]["average"] > 0]
    if valid:
        print(f"\n  Overall Average Score: {round(sum(valid)/len(valid), 2)} / 5.0")
    else:
        print("\n  ⚠ No valid scores recorded — check agent output above.")

    # Save results
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_file = f"eval_results_{timestamp}.json"
    with open(output_file, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\n  ✅ Results saved to: {output_file}\n")

if __name__ == "__main__":
    main()