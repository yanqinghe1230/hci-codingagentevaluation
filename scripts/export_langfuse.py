#!/usr/bin/env python3
"""Export mini-swe-agent & Codex CLI trajectories + evaluation scores for Langfuse."""

import argparse
import hashlib
import json
from pathlib import Path

EXPERIMENTS = [
    {
        "agent_id": "mini_swe_agent",
        "experiment_id": "mini_deepseek_eval20_offline",
        "runs_dir": Path("runs/mini_eval20"),
        "preds_path": Path("runs/mini_eval20/preds.json"),
        "summary_report": Path("deepseek__deepseek-flash.mini_deepseek_eval20_offline.json"),
        "eval_dir": Path("logs/run_evaluation/mini_deepseek_eval20_offline/deepseek__deepseek-flash"),
    },
    {
        "agent_id": "codex_cli",
        "experiment_id": "codex_deepseek_eval20_offline",
        "runs_dir": Path("runs/codex_eval20"),
        "preds_path": Path("runs/codex_eval20/preds.json"),
        "summary_report": Path("codex-cli__deepseek-flash.codex_deepseek_eval20_offline.json"),
        "eval_dir": Path("logs/run_evaluation/codex_deepseek_eval20_offline/codex-cli__deepseek-flash"),
    },
]


def deterministic_trace_id(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def parse_eval_metrics(eval_dir: Path, instance_id: str, resolved_set: set[str]) -> dict:
    report_path = eval_dir / instance_id / "report.json"
    resolved = instance_id in resolved_set
    patch_applied = False
    f2p_ok = f2p_tot = p2p_ok = p2p_tot = 0
    if report_path.exists():
        data = json.loads(report_path.read_text(encoding="utf-8"))
        entry = data.get(instance_id) or (next(iter(data.values()), {}) if data else {})
        patch_applied = bool(entry.get("patch_successfully_applied", False))
        ts = entry.get("tests_status") or {}
        f2p = ts.get("FAIL_TO_PASS") or {}
        p2p = ts.get("PASS_TO_PASS") or {}
        f2p_ok = len(f2p.get("success", []))
        f2p_tot = f2p_ok + len(f2p.get("failure", []))
        p2p_ok = len(p2p.get("success", []))
        p2p_tot = p2p_ok + len(p2p.get("failure", []))
    return {
        "resolved": resolved,
        "patch_applied": patch_applied,
        "f2p_ok": f2p_ok,
        "f2p_tot": f2p_tot,
        "f2p_pass_rate": round(f2p_ok / f2p_tot, 4) if f2p_tot else 0.0,
        "p2p_ok": p2p_ok,
        "p2p_tot": p2p_tot,
        "p2p_pass_rate": round(p2p_ok / p2p_tot, 4) if p2p_tot else 0.0,
    }


def build_trace(exp: dict, instance_id: str, pred: dict, resolved_set: set[str]) -> dict:
    traj_path = exp["runs_dir"] / instance_id / f"{instance_id}.traj.json"
    traj = json.loads(traj_path.read_text(encoding="utf-8")) if traj_path.exists() else {}
    info = traj.get("info") or {}
    messages = traj.get("messages") or []
    patch = pred.get("model_patch", "") or ""
    has_patch = bool(patch.strip())
    metrics = parse_eval_metrics(exp["eval_dir"], instance_id, resolved_set)

    seed = f"{exp['agent_id']}::{instance_id}::{exp['experiment_id']}"
    trace_id = deterministic_trace_id(seed)

    observations = []
    for idx, msg in enumerate(messages):
        role = msg.get("role", "unknown")
        content = str(msg.get("content", ""))
        obs_type = "generation" if role == "assistant" else "span"
        observations.append({
            "index": idx,
            "type": obs_type,
            "name": f"step_{idx:03d}_{role}",
            "role": role,
            "content": content[:8000],  # cap per-step length for clean export size
        })

    scores = [
        {"name": "has_patch", "value": 1.0 if has_patch else 0.0, "data_type": "BOOLEAN"},
        {"name": "resolved", "value": 1.0 if metrics["resolved"] else 0.0, "data_type": "BOOLEAN"},
        {"name": "outcome", "value": "resolved" if metrics["resolved"] else "unresolved", "data_type": "CATEGORICAL"},
        {"name": "patch_applied", "value": 1.0 if metrics["patch_applied"] else 0.0, "data_type": "BOOLEAN"},
        {"name": "f2p_pass_rate", "value": metrics["f2p_pass_rate"], "data_type": "NUMERIC",
         "comment": f"{metrics['f2p_ok']}/{metrics['f2p_tot']}"},
        {"name": "p2p_pass_rate", "value": metrics["p2p_pass_rate"], "data_type": "NUMERIC",
         "comment": f"{metrics['p2p_ok']}/{metrics['p2p_tot']}"},
    ]

    return {
        "trace_id": trace_id,
        "name": f"{exp['agent_id']}:{instance_id}",
        "session_id": exp["experiment_id"],
        "tags": [exp["agent_id"], exp["experiment_id"], "offline", "deepseek-flash"],
        "metadata": {
            "agent_id": exp["agent_id"],
            "experiment_id": exp["experiment_id"],
            "instance_id": instance_id,
            "model_name": "deepseek-flash",
            "reasoning_effort": "high",
            "container_network": "none",
            "exit_status": info.get("exit_status"),
            "model_stats": info.get("model_stats", {}),
            "n_messages": len(messages),
        },
        "input": {"instance_id": instance_id, "experiment_id": exp["experiment_id"]},
        "output": {
            "resolved": metrics["resolved"],
            "has_patch": has_patch,
            "patch_chars": len(patch),
            "model_patch": patch,
        },
        "scores": scores,
        "observations": observations,
    }


def upload_traces(traces: list[dict]) -> None:
    from langfuse import get_client

    client = get_client()
    for t in traces:
        with client.start_as_current_observation(
            name=t["name"],
            as_type="span",
            trace_context={"trace_id": t["trace_id"]},
            input=t["input"],
            output=t["output"],
            metadata=t["metadata"],
        ):
            for obs in t["observations"]:
                with client.start_as_current_observation(
                    name=obs["name"],
                    as_type="generation" if obs["type"] == "generation" else "span",
                    input={"role": obs["role"]} if obs["role"] != "user" else obs["content"],
                    output=obs["content"] if obs["role"] == "assistant" else None,
                ):
                    pass
        for s in t["scores"]:
            client.create_score(
                trace_id=t["trace_id"],
                name=s["name"],
                value=s["value"],
                data_type=s["data_type"],
                comment=s.get("comment"),
            )
    client.flush()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default="langfuse_exports")
    parser.add_argument("--upload", action="store_true", help="Also upload traces to Langfuse")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    all_traces = []

    for exp in EXPERIMENTS:
        preds = json.loads(exp["preds_path"].read_text(encoding="utf-8"))
        summary = json.loads(exp["summary_report"].read_text(encoding="utf-8"))
        resolved_set = set(summary.get("resolved_ids", []))
        traces = [build_trace(exp, iid, preds[iid], resolved_set) for iid in sorted(preds.keys())]

        export_path = out_dir / f"{exp['experiment_id']}.json"
        export_path.write_text(json.dumps({
            "experiment_id": exp["experiment_id"],
            "agent_id": exp["agent_id"],
            "count": len(traces),
            "traces": traces,
        }, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[EXPORTED] {export_path} ({len(traces)} traces)")
        all_traces.extend(traces)

    if args.upload:
        print(f"Uploading {len(all_traces)} traces to Langfuse...")
        upload_traces(all_traces)
        print("[UPLOADED] Done.")


if __name__ == "__main__":
    main()
