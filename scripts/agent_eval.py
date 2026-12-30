"""Run the fixed evaluation prompt from docs/evaluation/12_TEST_RESULTS.md against a running API and record metrics.

Usage:
    python scripts/agent_eval.py run --label baseline --runs 3
    python scripts/agent_eval.py compare baseline research-engine
"""
import argparse
import json
import re
import statistics
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROMPT_SOURCE = ROOT / "docs" / "evaluation" / "12_TEST_RESULTS.md"
OUT_DIR = ROOT / "data" / "eval"

# Presence checks against the answer text; each group passes if any alias appears.
COVERAGE = {
    "google": ["google"], "microsoft": ["microsoft"], "aws": ["aws", "amazon"], "bytedance": ["bytedance"],
    "bridge": ["bridge"], "airtrunk": ["airtrunk"], "ytl": ["ytl"], "mida": ["mida"],
    "miti": ["miti"], "dio": ["dio"], "pacu": ["pacu"], "amd": ["amd"], "infineon": ["infineon"],
    "aws_amount": ["rm29", "29 b", "29.2", "6.2 b", "us$6"],
    "marks_unsupported": ["not support", "does not", "not found", "unavailable", "no evidence", "not cover"],
}
NUMERIC = ["wall_clock_s", "llm_calls", "llm_failed", "tokens_in", "tokens_out", "tool_calls", "faithfulness",
           "claims_checked", "invalid_citations", "uncited", "citations", "distinct_citations", "sources",
           "claims", "answer_chars", "coverage_hits"]


def load_prompt() -> str:
    text = PROMPT_SOURCE.read_text(encoding="utf-8")
    match = re.search(r"## Test Prompt.*?```text\n(.*?)\n```", text, re.S)
    if not match:
        raise SystemExit("Could not find the test prompt in 12_TEST_RESULTS.md")
    return match.group(1).strip()


def stream_query(base_url: str, question: str, timeout: int):
    request = urllib.request.Request(
        f"{base_url}/api/query/stream", data=json.dumps({"question": question}).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    events, name = [], None
    started = time.monotonic()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        for raw in response:
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: ") and name:
                events.append((name, json.loads(line[6:])))
                name = None
    return events, time.monotonic() - started


def summarise(events, wall: float) -> dict:
    done = next((data for name, data in reversed(events) if name == "done"), None)
    errors = [data for name, data in events if name == "error"]
    if done is None:
        return {"ok": False, "errors": errors, "wall_clock_s": round(wall, 1)}
    metrics = done.get("metrics", {})
    answer = done.get("answer", "")
    verification = done.get("verification") or {}
    traces = done.get("agent_traces", [])
    llm_traces = [trace for trace in traces if trace["node"].startswith("llm_")]
    numbers = [int(n) for n in re.findall(r"\[(\d+)\]", answer)]
    lowered = answer.lower()
    coverage = score_coverage(answer)
    tasks = {}
    for name, data in events:
        if name != "finding":
            continue
        entry = tasks.setdefault(data["task_id"], {"agent": data["agent"], "tools": [], "results": [],
                                                   "errors": [], "gaps": 0, "required_met": 0, "required_total": 0})
        entry["tools"] += [call["tool"] for call in data["tool_calls"]]
        entry["results"] += [call["results"] for call in data["tool_calls"]]
        entry["errors"] += [call["error"] for call in data["tool_calls"] if call["error"]]
        entry["gaps"] += len(data["gaps"])
        required = [item for item in data["checklist"] if item["required"]]
        entry["required_total"] += len(required)
        entry["required_met"] += sum(item["met"] for item in required)
        if "decisions" in data:
            entry["decisions"] = data["decisions"]
        if "retrieved_keys" in data:
            entry["retrieved_keys"] = data["retrieved_keys"]
    claims = done.get("claims", [])
    return {
        "ok": True, "wall_clock_s": round(wall, 1), "answer_mode": done.get("answer_mode"),
        "llm_calls": metrics.get("llm_calls"), "llm_failed": sum(t["status"] == "failed" for t in llm_traces),
        "llm_calls_by_node": dict(Counter(t["node"] for t in llm_traces)),
        "tokens_in": metrics.get("tokens_in"), "tokens_out": metrics.get("tokens_out"),
        "cost_usd": metrics.get("cost_usd"), "latency_ms": metrics.get("latency_ms"),
        "tool_calls": metrics.get("tool_calls"), "node_timings_ms": metrics.get("node_timings"),
        "budget": metrics.get("budget"),
        "faithfulness": verification.get("faithfulness"), "claims_checked": verification.get("checked_claims"),
        "invalid_citations": len(verification.get("invalid_citations", [])),
        "uncited": sum(item.startswith("uncited") for item in verification.get("unsupported_claims", [])),
        "unsupported_claims": verification.get("unsupported_claims", []),
        "citations": len(numbers), "distinct_citations": len(set(numbers)),
        "sources": len(done.get("sources", [])), "claims": len(claims),
        "claim_types": dict(Counter(claim["claim_type"] for claim in claims)),
        "claim_flags": dict(Counter(claim["flag"] for claim in claims)),
        "answer_chars": len(answer), "coverage": coverage, "coverage_hits": sum(coverage.values()),
        "plan": [{"id": t["id"], "agent": t["agent"], "kind": t["kind"], "entities": len(t["entities"])}
                 for t in done.get("plan", [])],
        "tasks": tasks, "gaps": done.get("gaps", []), "conversation_id": done.get("conversation_id"),
        "errors": errors,
    }, answer


def run(args):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    prompt = load_prompt()
    for index in range(1, args.runs + 1):
        print(f"[{args.label}] run {index}/{args.runs} ...", flush=True)
        events, wall = stream_query(args.base_url, prompt, args.timeout)
        result = summarise(events, wall)
        summary, answer = result if isinstance(result, tuple) else (result, "")
        (OUT_DIR / f"{args.label}-{index}.json").write_text(
            json.dumps({"summary": summary, "answer": answer}, indent=2, ensure_ascii=False), encoding="utf-8")
        if not summary["ok"]:
            print("  FAILED:", summary["errors"])
            continue
        print(f"  wall {summary['wall_clock_s']}s | llm {summary['llm_calls']} (failed {summary['llm_failed']}) | "
              f"tokens {summary['tokens_in']}/{summary['tokens_out']} | tools {summary['tool_calls']} | "
              f"faith {summary['faithfulness']:.2f} | cites {summary['citations']} | "
              f"coverage {summary['coverage_hits']}/{len(COVERAGE)}")


def score_coverage(answer: str) -> dict:
    lowered = answer.lower()
    return {key: any(alias in lowered for alias in aliases) for key, aliases in COVERAGE.items()}


def load_label(label: str):
    runs = []
    for path in sorted(OUT_DIR.glob(f"{label}-*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["summary"].get("ok"):
            summary = data["summary"]
            summary["coverage"] = score_coverage(data["answer"])
            summary["coverage_hits"] = sum(summary["coverage"].values())
            runs.append(summary)
    return runs


def compare(args):
    rows = []
    for label in args.labels:
        runs = load_label(label)
        if not runs:
            print(f"No successful runs for {label}")
            continue
        rows.append((label, runs))
    print(f"{'metric':<20}" + "".join(f"{label:>28}" for label, _ in rows))
    for metric in NUMERIC:
        cells = []
        for _label, runs in rows:
            values = [run[metric] for run in runs if run.get(metric) is not None]
            cells.append("-" if not values else f"{statistics.mean(values):.2f} [{min(values):g}-{max(values):g}]")
        print(f"{metric:<20}" + "".join(f"{cell:>28}" for cell in cells))
    print(f"{'runs':<20}" + "".join(f"{len(runs):>28}" for _label, runs in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--label", required=True)
    run_parser.add_argument("--runs", type=int, default=3)
    run_parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    run_parser.add_argument("--timeout", type=int, default=600)
    run_parser.set_defaults(func=run)
    compare_parser = sub.add_parser("compare")
    compare_parser.add_argument("labels", nargs="+")
    compare_parser.set_defaults(func=compare)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
