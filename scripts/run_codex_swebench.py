#!/usr/bin/env python3
"""Batch runner wrapping Codex CLI to match mini-extra swebench CLI & outputs."""

import argparse
import json
import os
import re
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from datasets import load_dataset

DATASET_MAP = {
    "verified": "SWE-bench/SWE-bench_Verified",
    "lite": "SWE-bench/SWE-bench_Lite",
    "full": "SWE-bench/SWE-bench",
}
DATASET_REVISION = "78f471bf655a3137b2e8a75af1501690ec009ec3"

LOCK = threading.Lock()


def image_name_for(instance_id: str) -> str:
    return f"swebench/sweb.eval.x86_64.{instance_id.replace('__', '_1776_')}:latest"


def build_prompt(instance: dict, container_name: str) -> str:
    iid = instance["instance_id"]
    ps = instance["problem_statement"].strip()
    return (
        f"You are solving SWE-bench task `{iid}`.\n\n"
        f"CRITICAL ENVIRONMENT RULES:\n"
        f"1. All repository files, Python/conda environment (`testbed`), and tests live INSIDE "
        f"the offline Docker container `{container_name}` at `/testbed`.\n"
        f"2. Run EVERY inspection, edit, and test command strictly inside that container using:\n"
        f"   docker exec {container_name} bash -lc 'source /root/.bashrc 2>/dev/null || true; cd /testbed && <cmd>'\n"
        f"3. Do NOT modify files on the host machine and do NOT attempt any network/internet access "
        f"(the container is physically offline with --network none).\n"
        f"4. Make minimal, clean fixes to resolve the issue, run the relevant unit tests to verify, "
        f"and leave your final changes uncommitted in `/testbed` (the harness will collect `git diff`).\n"
        f"5. Do NOT create stray untracked files inside `/testbed`; clean up any temporary scripts.\n\n"
        f"ISSUE DESCRIPTION:\n{ps}\n"
    )


def parse_codex_jsonl(raw_lines: list[str]) -> tuple[list[dict], dict]:
    """Convert Codex CLI JSONL events into Inspector-compatible messages + stats."""
    messages = []
    usage_totals = {
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_output_tokens": 0,
        "turns": 0,
    }
    for line in raw_lines:
        line = line.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = evt.get("type", "")
        if etype == "turn.completed":
            usage_totals["turns"] += 1
            u = evt.get("usage") or {}
            for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens"):
                usage_totals[k] += int(u.get(k, 0) or 0)
        elif etype == "item.completed":
            item = evt.get("item") or {}
            itype = item.get("type", "")
            if itype == "agent_message":
                messages.append({"role": "assistant", "content": item.get("text", "")})
            elif itype == "command_execution":
                cmd = item.get("command", "")
                out = item.get("aggregated_output", "")
                rc = item.get("exit_code")
                messages.append({"role": "assistant", "content": f"[bash] {cmd}"})
                messages.append({"role": "user", "content": f"<returncode>{rc}</returncode>\n<output>\n{out}\n</output>"})
            elif itype == "reasoning":
                text = item.get("text", "")
                if text:
                    messages.append({"role": "assistant", "content": f"[reasoning] {text}"})
            elif itype == "error":
                messages.append({"role": "system", "content": f"[warning/error] {item.get('message', '')}"})
        elif etype in ("error", "turn.failed"):
            err = evt.get("error", {})
            msg = err.get("message") if isinstance(err, dict) else evt.get("message", str(evt))
            messages.append({"role": "system", "content": f"[{etype}] {msg}"})
    return messages, usage_totals


def save_pred(preds_path: Path, instance_id: str, model_label: str, patch: str) -> None:
    with LOCK:
        preds = {}
        if preds_path.exists():
            try:
                preds = json.loads(preds_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                preds = {}
        preds[instance_id] = {
            "instance_id": instance_id,
            "model_name_or_path": model_label,
            "model_patch": patch,
        }
        preds_path.write_text(json.dumps(preds, indent=2, ensure_ascii=False), encoding="utf-8")


def run_one(instance: dict, args, out_dir: Path, preds_path: Path) -> str:
    iid = instance["instance_id"]
    inst_dir = out_dir / iid
    inst_dir.mkdir(parents=True, exist_ok=True)
    traj_path = inst_dir / f"{iid}.traj.json"
    raw_path = inst_dir / "codex_events.jsonl"

    cname = f"codex-sb-{uuid.uuid4().hex[:8]}"
    img = image_name_for(iid)
    start_ts = time.time()
    exit_status = "Unknown"
    patch = ""
    raw_lines: list[str] = []

    env = os.environ.copy()
    env["CODEX_HOME"] = str(Path(args.codex_home).expanduser())

    prompt = build_prompt(instance, cname)

    try:
        # 1. Start physically offline container
        docker_cmd = [
            "docker", "run", "-d", "--rm",
            "--network", "none",
            "--platform", "linux/amd64",
            "--name", cname,
            "-w", "/testbed",
            img, "sleep", "2h",
        ]
        subprocess.run(docker_cmd, check=True, capture_output=True, text=True)

        # 2. Invoke Codex CLI non-interactively on host (API calls stay on host; shell goes via docker exec)
        codex_cmd = [
            "codex", "exec",
            "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox",
            "--json",
            "-m", args.model,
            prompt,
        ]
        proc = subprocess.Popen(
            codex_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            stdout, stderr = proc.communicate(timeout=args.timeout)
            raw_lines = stdout.splitlines()
            if proc.returncode == 0:
                exit_status = "Submitted"
            else:
                exit_status = f"CodexExit_{proc.returncode}"
                if stderr:
                    (inst_dir / "codex_stderr.log").write_text(stderr, encoding="utf-8")
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            raw_lines = (stdout or "").splitlines()
            exit_status = "Timeout"
            if stderr:
                (inst_dir / "codex_stderr.log").write_text(stderr, encoding="utf-8")

        # 3. Extract patch from inside the offline container
        diff_res = subprocess.run(
            ["docker", "exec", cname, "git", "-C", "/testbed", "diff"],
            capture_output=True, text=True,
        )
        patch = diff_res.stdout or ""
    except Exception as exc:
        exit_status = f"InfraError_{type(exc).__name__}"
        (inst_dir / "error.log").write_text(str(exc), encoding="utf-8")
    finally:
        subprocess.run(["docker", "stop", "-t", "2", cname], capture_output=True)

    elapsed = round(time.time() - start_ts, 2)
    raw_path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")
    messages, stats = parse_codex_jsonl(raw_lines)
    stats["elapsed_sec"] = elapsed

    traj = {
        "trajectory_format": "mini-swe-agent-compatible",
        "info": {
            "agent_id": "codex_cli",
            "experiment_id": args.experiment_id,
            "instance_id": iid,
            "model_name": args.model,
            "reasoning_effort": "high",
            "container_network": "none",
            "exit_status": exit_status,
            "submission": patch,
            "model_stats": stats,
        },
        "messages": [
            {"role": "system", "content": prompt},
            *messages,
        ],
    }
    traj_path.write_text(json.dumps(traj, indent=2, ensure_ascii=False), encoding="utf-8")
    model_label = f"codex-cli/{args.model}"
    save_pred(preds_path, iid, model_label, patch)
    print(f"[{exit_status}] {iid} | {elapsed}s | patch_chars={len(patch)} | in_tok={stats['input_tokens']}")
    return f"{iid}: {exit_status}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Codex CLI on SWE-bench instances (offline Docker).")
    parser.add_argument("--subset", default="verified", choices=list(DATASET_MAP.keys()))
    parser.add_argument("--split", default="test")
    parser.add_argument("--filter", default="", help="Regex matching instance_id")
    parser.add_argument("--output", required=True, help="Output directory")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--codex-home", default="~/.codex-p2")
    parser.add_argument("--experiment-id", default="codex_deepseek_eval20_offline")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=600, help="Per-instance timeout in seconds")
    parser.add_argument("--redo-existing", action="store_true")
    args = parser.parse_args()

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    preds_path = out_dir / "preds.json"

    ds_name = DATASET_MAP[args.subset]
    rev = DATASET_REVISION if args.subset == "verified" else None
    print(f"Loading {ds_name} ({args.split})...")
    ds = load_dataset(ds_name, split=args.split, revision=rev)

    instances = list(ds)
    if args.filter:
        pat = re.compile(args.filter)
        instances = [x for x in instances if pat.search(x["instance_id"])]

    if not args.redo_existing and preds_path.exists():
        existing = set(json.loads(preds_path.read_text(encoding="utf-8")).keys())
        skipped = len([x for x in instances if x["instance_id"] in existing])
        instances = [x for x in instances if x["instance_id"] not in existing]
        if skipped:
            print(f"Skipping {skipped} existing instance(s)")

    print(f"Running {len(instances)} instance(s) with workers={args.workers}, timeout={args.timeout}s...")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(run_one, inst, args, out_dir, preds_path) for inst in instances]
        for fut in as_completed(futs):
            fut.result()

    print(f"Done. Predictions saved to {preds_path}")


if __name__ == "__main__":
    main()
