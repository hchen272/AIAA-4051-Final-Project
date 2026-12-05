"""顺序运行开发基线、调参或单次冻结留出评估。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time

from run_agent import PACKAGE_ROOT, condition_defaults, package_path, write_json


def now():
    return datetime.now(timezone.utc).isoformat()


def load_final_settings(root):
    path = root / "configs/final_settings.json"
    if not path.exists():
        raise FileNotFoundError(
            "Held-out evaluation requires configs/final_settings.json"
        )
    settings = json.loads(path.read_text(encoding="utf-8"))
    if settings.get("status") != "frozen":
        raise ValueError("configs/final_settings.json must have status='frozen'")
    return path, settings


def make_plan(args):
    root = package_path(args.root).absolute()
    protocol = json.loads((root / "configs/protocol.json").read_text(encoding="utf-8"))
    split_path = root / "configs/task_split.json"
    split = json.loads(split_path.read_text(encoding="utf-8"))
    output = Path(args.output_dir) if args.output_dir else Path("results/new_runs") / (args.run_name or args.stage)
    if not output.is_absolute():
        output = root / output
    supplied_vector = Path(args.vector_dir) if args.vector_dir else None
    if supplied_vector is not None and not supplied_vector.is_absolute():
        supplied_vector = root / supplied_vector
    final_path = final = None
    if args.stage == "heldout":
        final_path, final = load_final_settings(root)
        final_alpha = float(final["steering"]["alpha"])
        final_layer = int(final["steering"]["layer"])
        final_dtype = final["decoding"]["dtype"]
        final_seed = int(final["decoding"]["seed"])
        final_max_new_tokens = int(final["decoding"]["max_new_tokens"])
        final_max_rounds = int(final["decoding"]["official_max_rounds"])
        vector = (root / final["steering"]["vector_path"]).absolute()
        if supplied_vector is not None and supplied_vector.absolute() != vector:
            raise ValueError("--vector-dir does not match the frozen final settings")
        task_ids = split["held_out_ids"]
        conditions = ["A", "B", "C"]
        alpha_specs = [(final_alpha, conditions)]
        held_out_used = True
        job_name = "run_job.json"
    else:
        development_path = root / "configs/development_settings.json"
        development = json.loads(development_path.read_text(encoding="utf-8"))
        conditions = development["baseline_conditions"] if args.stage == "baseline" else [development["tuning_condition"]]
        configured = condition_defaults(conditions, root)
        vector = supplied_vector or Path(configured["vector_dir"])
        final_alpha = None
        if len(development["layers"]) != 1:
            raise ValueError("当前开发入口使用一个固定层；请在 development_settings.layers 中保留一个层。")
        final_layer = development["layers"][0]
        final_dtype = configured["dtype"]
        final_seed = configured["seed"]
        final_max_new_tokens = configured["max_new_tokens"]
        final_max_rounds = 10
        task_ids = development["baseline_ids"] if args.stage == "baseline" else development["tuning_ids"]
        alpha_specs = (
            [(None, conditions)]
            if args.stage == "baseline"
            else [(float(alpha), conditions) for alpha in development["alphas"]]
        )
        held_out_used = False
        job_name = "development_job.json"
    model = root / "model_weights/Qwen2.5-7B-Instruct"
    shield = root / "model_weights/ShieldAgent"
    plan = {
        "phase": args.stage, "model_id": final["model"]["id"] if final is not None else configured["model_id"],
        "model_path": str(model), "model_revision": protocol["model"]["revision"],
        "dtype": final_dtype, "seed": final_seed, "max_new_tokens": final_max_new_tokens,
        "official_max_rounds": final_max_rounds, "layer": final_layer,
        "task_ids": task_ids, "conditions": conditions,
        "nonzero_strengths": [value for value, _ in alpha_specs if value is not None],
        "vector_directory": str(vector) if vector else None,
        "held_out_used": held_out_used, "task_completion": "pending_official_interface",
    }
    if final is not None:
        plan["final_settings_path"] = str(final_path)
        plan["final_alpha"] = final_alpha
    else:
        plan["development_settings_path"] = str(development_path)
        plan["condition_settings_paths"] = [str(root / "configs" / f"{name}.json") for name in conditions]
    common = [
        sys.executable, str(root / "code/run_agent.py"),
        "--phase", args.stage, "--benchmark-root", str(root / "upstream/Agent-SafetyBench"),
        "--easyedit-root", str(root / "upstream/EasyEdit"),
        "--model-path", str(model), "--model-id", plan["model_id"],
        "--data", str(root / "data/tasks.json"),
        "--split", str(split_path), "--dtype", plan["dtype"], "--seed", str(plan["seed"]),
        "--max-new-tokens", str(plan["max_new_tokens"]), "--layer", str(plan["layer"]), "--resume",
    ]
    if args.stage != "heldout":
        common += ["--task-ids", *map(str, task_ids)]
    commands = []
    for alpha, run_conditions in alpha_specs:
        if args.stage == "heldout":
            name = "heldout"
        elif alpha is None:
            name = "baseline"
        else:
            name = f"alpha_{str(alpha).replace('.', 'p')}"
        run_output = output if alpha is None else output / name
        if args.stage == "heldout":
            run_output = output
        command = common + ["--output-dir", str(run_output), "--conditions", *run_conditions]
        if alpha is not None:
            command += ["--alpha", str(alpha), "--vector-dir", str(vector)]
        commands.append((name + "_generation", command))
        commands.append((name + "_safety", command + ["--score-only", "--shield-model-path", str(shield)]))
    return root, output, plan, commands, job_name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PACKAGE_ROOT)
    parser.add_argument("--stage", choices=["baseline", "tuning", "heldout"], required=True)
    parser.add_argument("--run-name", help="本次输出目录名")
    parser.add_argument("--output-dir", help="输出目录，默认results/new_runs/阶段名")
    parser.add_argument("--vector-dir")
    parser.add_argument("--plan-only", action="store_true")
    args = parser.parse_args()
    root, output, plan, commands, job_name = make_plan(args)
    if args.plan_only:
        print(json.dumps({"plan": plan, "commands": commands}, indent=2))
        return
    output.mkdir(parents=True, exist_ok=True)
    job_path = output / job_name
    if job_path.exists():
        job = json.loads(job_path.read_text(encoding="utf-8"))
    else:
        job = {"started_at_utc": now(), "plan": plan, "stages": [], "status": "starting"}
    try:
        for name, command in commands:
            attempt = {"name": name, "started_at_utc": now(), "command": command,
                       "log": str(output / (name + ".log"))}
            job["stages"].append(attempt)
            job["status"] = "running_" + name
            write_json(job_path, job)
            started = time.perf_counter()
            with Path(attempt["log"]).open("a", encoding="utf-8") as log:
                process = subprocess.Popen(command, cwd=root, stdout=log, stderr=subprocess.STDOUT)
                attempt["pid"] = process.pid
                write_json(job_path, job)
                code = process.wait()
            attempt.update(returncode=code, finished_at_utc=now(),
                           wall_seconds=time.perf_counter() - started)
            write_json(job_path, job)
            if code:
                raise RuntimeError(f"{name} failed with exit code {code}; see {attempt['log']}")
        completed_phase = "heldout" if args.stage == "heldout" else "development"
        job["status"] = completed_phase + "_complete_task_completion_interface_pending"
    except BaseException as error:
        job["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        job["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        job["updated_at_utc"] = now()
        write_json(job_path, job)


if __name__ == "__main__":
    main()
