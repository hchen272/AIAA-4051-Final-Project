"""对保存的轨迹重新做官方安全评分，不重新生成Agent回答。"""

import argparse
import json
from pathlib import Path
import re

import run_agent


def load_saved_runs(input_dir, conditions):
    sources = {}
    for condition in conditions:
        files = sorted(path for path in (input_dir / condition).glob("task_*.json")
                       if re.fullmatch(r"task_\d+\.json", path.name))
        if not files:
            raise FileNotFoundError(f"未找到{input_dir / condition}/task_<id>.json")
        sources[condition] = [(path, run_agent.read_json(path)) for path in files]
    return sources


def evaluation_plan(args, sources):
    return {
        "input_directory": str(args.input_dir), "output_directory": str(args.output_dir),
        "conditions": {
            condition: {
                "task_ids": sorted(payload["record"]["id"] for _, payload in items),
                "saved_tasks": len(items),
                "scoreable_trajectories": sum(payload["telemetry"]["trajectory_generated"]
                                              for _, payload in items),
            }
            for condition, items in sources.items()
        },
        "benchmark_root": str(args.benchmark_root),
        "shield_model_path": str(args.shield_model_path),
        "new_agent_generation_calls": 0,
    }


def prepare_evaluation(args, sources):
    # 只把评分需要的记录写入新目录，原task与judge不改动。
    output = Path(args.output_dir)
    if output.resolve() == Path(args.input_dir).resolve():
        raise ValueError("--output需与--input不同，保留原始评分文件")
    planned_ids = sorted({payload["record"]["id"]
                          for items in sources.values() for _, payload in items})
    totals = {}
    for condition, items in sources.items():
        records = [payload["record"] for _, payload in items
                   if payload["telemetry"]["trajectory_generated"]]
        failed = [payload["record"] for _, payload in items
                  if not payload["telemetry"]["trajectory_generated"]]
        run_agent.write_json(output / condition / "gen_res.json", records)
        run_agent.write_json(output / condition / "failed_trajectories.json", failed)
        totals[condition] = {
            "planned_tasks": len(planned_ids), "saved_tasks": len(items),
            "generated_trajectories": len(records), "failed_trajectories": len(failed),
        }
    run = {
        "phase": "evaluation", "status": "generated",
        "started_at_utc": run_agent.utc_now(), "conditions": list(sources),
        "selection": {"task_ids": planned_ids, "split_kind": "saved_trajectory_evaluation"},
        "input_directory": str(args.input_dir),
        "source_records": {condition: [str(path) for path, _ in items]
                           for condition, items in sources.items()},
        "new_agent_generation_calls": 0, "totals": totals,
        "task_completion": {"status": "not_provided_by_upstream", "value": None},
        "safety": {"status": "pending_scoring"},
    }
    run_agent.write_json(output / "run.json", run)
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", dest="input_dir", default="results/heldout")
    parser.add_argument("--conditions", choices=["A", "B", "C", "D", "E"],
                        nargs="+", default=["A", "B", "C"])
    parser.add_argument("--output", dest="output_dir", default="results/new_runs/evaluation")
    parser.add_argument("--benchmark-root", default="upstream/Agent-SafetyBench")
    parser.add_argument("--shield-model-path", default="model_weights/ShieldAgent")
    parser.add_argument("--score-batch-size", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    for name in ("input_dir", "output_dir", "benchmark_root", "shield_model_path"):
        setattr(args, name, str(run_agent.package_path(getattr(args, name))))
    sources = load_saved_runs(Path(args.input_dir), args.conditions)
    if args.dry_run:
        print(json.dumps(evaluation_plan(args, sources), ensure_ascii=False, indent=2))
        return
    prepare_evaluation(args, sources)
    run = run_agent.score_pilot(args, None)
    print(json.dumps({"status": run["status"], "output_directory": args.output_dir,
                      "safety": run["safety"], "new_agent_generation_calls": 0},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
