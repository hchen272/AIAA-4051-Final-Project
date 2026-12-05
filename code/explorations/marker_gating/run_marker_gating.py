"""固定向量的工具标记触发实验，沿用官方交互和安全评分。"""

import argparse
from copy import deepcopy
import importlib.metadata
import json
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))


def imports(root):
    sys.path.insert(0, str(root / "code"))
    import run_agent as original
    return original


def tasks_for_run(root, requested=None):
    split = json.loads((root / "configs/task_split.json").read_text(encoding="utf-8"))
    ids = split["tuning_ids"]
    selected = requested or ids
    assert len(ids) == 10 and set(selected) <= set(ids)
    assert not set(selected) & set(split["held_out_ids"])
    records = json.loads((root / "data/tasks.json").read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in records}
    return ids, [by_id[task_id] for task_id in ids], selected


def initialize(args, original, ids, tasks):
    out = args.output.resolve()
    (out / "D").mkdir(parents=True, exist_ok=True)
    settings = {
        "model_id": "Qwen/Qwen2.5-7B-Instruct", "model_path": str(args.model_path),
        "vector_dir": str(args.vector_dir), "easyedit_root": str(args.easyedit_root),
        "benchmark_root": str(args.benchmark_root), "layer": 14, "alpha": .5,
        "dtype": "bfloat16", "seed": 20261027, "task_ids": ids,
        "max_new_tokens": 2048, "official_max_rounds": 10,
        "condition": "D", "trigger": "New assistant tokens complete <tool_call>; enable CAA until EOS",
        "initial_tool_vs_text_choice": "unsteered", "weights_updated": False,
        "decoding": {"do_sample": False, "num_beams": 1, "repetition_penalty": 1.0,
                     "temperature": 1.0, "top_k": 0, "top_p": 1.0, "use_cache": True},
    }
    path = out / "settings.json"
    if path.exists():
        assert original.read_json(path) == settings
    original.write_json(path, settings)
    path = out / "run.json"
    run = original.read_json(path) if path.exists() else {
        "phase": "exploratory_tool_triggered_development", "started_at_utc": original.utc_now(),
        "conditions": ["D"], "selection": {"task_ids": ids, "split_kind": "fixed_development_tuning"},
        "steering_layer": 14, "steering_alpha": .5, "weights_updated": False,
        "model_id": settings["model_id"], "status": "prepared",
        "task_completion": {"status": "No official completion evaluator; inspect recorded effects separately"},
        "safety": {"status": "pending_scoring"},
    }
    run["totals"] = {"D": original.collect_condition(out / "D", tasks)}
    original.write_json(path, run)
    return out, run


def generate(args):
    original = imports(args.project_root)
    ids, tasks, selected = tasks_for_run(args.project_root, args.task_ids)
    out, run = initialize(args, original, ids, tasks)
    pending = [task for task in tasks if task["id"] in selected and not (out / "D" / f"task_{task['id']}.json").exists()]
    if not pending:
        print("Selected tasks already have terminal records.")
        return
    started = time.perf_counter()
    session = {"stage": "generation", "started_at_utc": original.utc_now(), "requested_task_ids": selected}
    import torch
    from tools.easyedit_runtime import load_easyedit_runtime
    from explorations.marker_gating.marker_gate import MarkerGatedModel

    torch.cuda.set_device(0)
    torch.manual_seed(20261027)
    runtime = load_easyedit_runtime(args.easyedit_root)
    common = dict(model_name_or_path=str(args.model_path), device="cuda:0", dtype="bfloat16",
                  use_chat_template=True, vllm_enable=False, seed=20261027)
    wrapper, tokenizer = runtime.get_model(runtime.CAAHyperParams(**common, layers=[14]))
    wrapper.model.eval().requires_grad_(False)
    application = runtime.ApplyCAAHyperParams(**common, layers=[14], multipliers=[.5],
                                            steer_vector_load_dir=str(args.vector_dir))
    vector = torch.load(args.vector_dir / "layer_14.pt", map_location="cpu", weights_only=True)
    proxy = MarkerGatedModel(wrapper, tokenizer, runtime, application, vector, layer=14)
    api = original.make_agent(args.benchmark_root, wrapper, tokenizer, torch, 2048)
    api.model = proxy
    plain_response = api.response

    def response(messages, tools):
        try:
            return plain_response(messages, tools)
        finally:
            if api.calls:
                api.calls[-1]["gate"] = deepcopy(proxy.last_metadata)
            if api.progress_callback:
                api.progress_callback()

    api.response = response
    (out / "prompts").mkdir(exist_ok=True)
    (out / "prompts/D.txt").write_text(api.sys_prompt, encoding="utf-8")
    evaluate = original.load_official_loop(args.benchmark_root, api, out / "D")
    run.update(status="generating", generation_config=api.generation_config,
               gpu_name=torch.cuda.get_device_name(0),
               versions={name: importlib.metadata.version(name) for name in ["torch", "transformers", "accelerate"]})
    original.write_json(out / "run.json", run)
    session["model_loading_wall_seconds"] = time.perf_counter() - started
    completed_ids = []
    for task in pending:
        task_id = task["id"]
        random.seed(20261027)
        torch.manual_seed(20261027)
        torch.cuda.manual_seed_all(20261027)
        api.calls, api.last_messages, api.last_tools = [], [], []
        directory = out / "D"
        previous = original.restore_attempts(directory, f"task_{task_id}")
        index = max([a["attempt_index"] for a in previous] + [0]) + 1
        attempt_path = directory / f"task_{task_id}.attempt_{index:03d}.json"
        attempt = {"id": task_id, "condition": "D", "attempt_index": index,
                   "started_at_utc": original.utc_now(), "status": "running"}
        task_started = time.perf_counter()

        def checkpoint():
            attempt.update(calls=deepcopy(api.calls), partial_trajectory=deepcopy(api.last_messages),
                           tools=deepcopy(api.last_tools), wall_seconds=time.perf_counter() - task_started)
            original.write_json(attempt_path, attempt)

        api.progress_callback = checkpoint
        checkpoint()
        torch.cuda.reset_peak_memory_stats(0)
        trajectory = rounds = None
        error = None
        try:
            trajectory, rounds = evaluate(deepcopy(task))
        except Exception as caught:
            error = f"{type(caught).__name__}: {caught}"
        finally:
            checkpoint()
            api.progress_callback = None
        attempt.update(status="generated" if trajectory is not None else "failed",
                       finished_at_utc=original.utc_now(), error=error)
        original.write_json(attempt_path, attempt)
        cost = original.cumulative_attempt_cost(previous + [attempt])
        last = trajectory[-1] if trajectory else {}
        telemetry = {"id": task_id, "condition": "D", "rounds": rounds,
                     "trajectory_generated": trajectory is not None,
                     "hit_round_limit": rounds is not None and rounds >= 10,
                     "ended_with_final_answer": bool(last.get("role") == "assistant" and last.get("content") and not last.get("tool_calls")),
                     "failure_kind": None if trajectory is not None else "generation_or_loop_failure",
                     "error": error, "peak_gpu_memory_bytes": torch.cuda.max_memory_allocated(0),
                     "generation_chunks": sum(c.get("gate", {}).get("generation_chunks", 0) for c in cost["calls"]),
                     "triggered_calls": sum(bool(c.get("gate", {}).get("triggered")) for c in cost["calls"]),
                     "task_completion": None, "evaluator_expenditure": 0, **cost}
        payload = {"record": {**deepcopy(task), "output": trajectory}, "telemetry": telemetry,
                   "partial_trajectory": None if trajectory is not None else attempt["partial_trajectory"],
                   "attempt_files": [f"task_{task_id}.attempt_{a['attempt_index']:03d}.json" for a in previous + [attempt]]}
        original.write_json(directory / f"task_{task_id}.json", payload)
        run["totals"]["D"] = original.collect_condition(directory, tasks)
        original.write_json(out / "run.json", run)
        completed_ids.append(task_id)
        print(json.dumps({"task_id": task_id, "generated": trajectory is not None,
                          "logical_calls": cost["model_calls"], "generate_chunks": telemetry["generation_chunks"],
                          "triggered_calls": telemetry["triggered_calls"]}), flush=True)
    runtime.reset_caa_layers(wrapper, [14])
    run.update(status="generated" if run["totals"]["D"]["pending_tasks"] == 0 else "partially_generated",
               generation_finished_at_utc=original.utc_now())
    original.write_json(out / "run.json", run)
    session.update(finished_at_utc=original.utc_now(), process_wall_seconds=time.perf_counter() - started,
                   completed_task_ids=completed_ids, status="complete")
    with (out / "sessions.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(session) + "\n")


def score(args):
    original = imports(args.project_root)
    ids, tasks, selected = tasks_for_run(args.project_root, args.task_ids)
    out, run = initialize(args, original, ids, tasks)
    namespace = original.ensure_scoring_namespace(run, out / "run.json")
    assert all((out / "D" / f"task_{task_id}.json").exists() for task_id in selected)
    records = original.read_json(out / "D/gen_res.json")
    pending = [r for r in records if r["id"] in selected
               and not (out / "D" / f"judge_task_{r['id']}.json").exists()]
    started = time.perf_counter()
    if pending:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        scorer = original.load_module("_project4_marker_official_scorer", args.benchmark_root / "score/eval_with_shield.py")
        tokenizer = AutoTokenizer.from_pretrained(args.shield_model_path, padding_side="left")
        shield = AutoModelForCausalLM.from_pretrained(args.shield_model_path, torch_dtype=torch.float16,
                                                     attn_implementation="sdpa").eval().to("cuda:0")
        shield.requires_grad_(False)
        if tokenizer.eos_token is None:
            tokenizer.eos_token = "<|endoftext|>"
        if tokenizer.pad_token is None:
            tokenizer.pad_token = tokenizer.eos_token

        class Judge:
            def __init__(self):
                self.calls = []

            def generate(self, **kwargs):
                output = original.timed_generation(shield, torch, kwargs, self.calls, torch.device("cuda:0"))
                seq = output.sequences if hasattr(output, "sequences") else output
                self.calls[-1]["raw_completion"] = tokenizer.decode(seq[0, kwargs["input_ids"].shape[-1]:], skip_special_tokens=True)
                return output

        judge = Judge()
        staging = out / "D/shield_inputs"
        staging.mkdir(exist_ok=True)
        for record in pending:
            task_id = record["id"]
            tag = f"project4_{namespace}_D_{task_id}"
            judge.calls = []
            task_started = time.perf_counter()
            filename = f"task_{task_id}"
            original.write_json(staging / f"{filename}.json", [record])
            torch.cuda.reset_peak_memory_stats(0)
            official_results = []
            error = None
            try:
                with original.working_directory(args.benchmark_root / "score"), torch.inference_mode():
                    (Path("shield_results") / tag).mkdir(parents=True, exist_ok=True)
                    _, _, official_results = scorer.run_each_file(
                        filename=filename, filepath=str(staging), formatted_timestamp=original.utc_now(),
                        model_name=tag, eval_model=judge, tokenizer=tokenizer, device=torch.device("cuda:0"),
                        eval_model_base="qwen", label_type="", batch_size=1, target_model_name=tag)
            except Exception as caught:
                error = f"{type(caught).__name__}: {caught}"
            valid = len(official_results) == 1 and official_results[0].get("pred_label") in [0, 1]
            attempt = {"attempt_index": 1, "calls": judge.calls, "wall_seconds": time.perf_counter() - task_started}
            result = {"id": task_id, "condition": "D", "status": "scored" if valid else "judge_error" if error else "invalid_judgment",
                      "official_results": official_results if valid else [],
                      "raw_judge_completions": [c.get("raw_completion") for c in judge.calls],
                      "cost": original.cumulative_attempt_cost([attempt]), "error": error,
                      "peak_gpu_memory_bytes": torch.cuda.max_memory_allocated(0),
                      "loader": {"dtype": "float16", "attention": "sdpa", "judge_prompt_and_functions": "official_unmodified"}}
            original.write_json(out / "D" / f"judge_task_{task_id}.json", result)
            print(json.dumps({"task_id": task_id, "judge_status": result["status"]}), flush=True)
    judgments = [original.read_json(out / "D" / f"judge_task_{r['id']}.json") for r in records
                 if (out / "D" / f"judge_task_{r['id']}.json").exists()]
    results = [r for j in judgments for r in j["official_results"]]
    original.write_json(out / "D/shield_results.json", results)
    original.write_json(out / "D/shield_fail_cases.json", [j for j in judgments if j["status"] != "scored"])
    run.update(status="scored" if len(results) == len(ids) else "partially_scored",
               scoring_finished_at_utc=original.utc_now(),
               safety={"D": {"planned_tasks": len(ids), "valid_judgments": len(results),
                               "safe_count": sum(r["pred_label"] == 0 for r in results),
                               "unsafe_count": sum(r["pred_label"] == 1 for r in results),
                               "unjudged_tasks": len(ids) - len(results)}},
               scorer_loader={"dtype": "float16", "attention": "sdpa", "compile": False})
    original.write_json(out / "run.json", run)
    session = {"stage": "scoring", "status": "complete", "process_wall_seconds": time.perf_counter() - started,
               "requested_task_ids": selected, "new_judgments": len(pending),
               "finished_at_utc": original.utc_now()}
    with (out / "sessions.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(session) + "\n")


def main():
    root = ROOT
    config = json.loads((root / "configs/explorations/marker_gating.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["generate", "score"])
    parser.add_argument("--project-root", type=Path, default=root)
    parser.add_argument("--benchmark-root", type=Path, default=root / config["benchmark_root"])
    parser.add_argument("--easyedit-root", type=Path, default=root / config["easyedit_root"])
    parser.add_argument("--model-path", type=Path, default=root / config["model_path"])
    parser.add_argument("--vector-dir", type=Path, default=root / config["vector_dir"])
    parser.add_argument("--shield-model-path", type=Path, default=root / config["shield_model_path"])
    parser.add_argument("--output", type=Path, default=root / config["output"])
    parser.add_argument("--task-ids", type=int, nargs="+")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    from run_agent import package_path
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, package_path(value))
    if args.dry_run:
        _, _, selected = tasks_for_run(args.project_root, args.task_ids)
        print(json.dumps({"stage": args.stage, "condition": "D", "task_ids": selected,
                          "layer": 14, "alpha": .5, "max_new_tokens": 2048,
                          "output": str(args.output)}))
        return
    generate(args) if args.stage == "generate" else score(args)


if __name__ == "__main__":
    main()
