"""固定候选的格式对照与前缀greedy续写，不执行工具。"""

import argparse
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def spaced_tool(text):
    value = json.loads(re.search(r"<tool_call>\s*(.*?)\s*</tool_call>", text, re.S).group(1))
    return "<tool_call>\n" + json.dumps(value, ensure_ascii=False) + "\n</tool_call>"


def summarize(output, scores, generations):
    result = {
        "scoring_calls": len(scores), "generation_calls": len(generations),
        "scored_candidate_tokens": sum(r["candidate_tokens"] for r in scores),
        "generated_tokens": sum(r["generated_tokens"] for r in generations),
        "cuda_scoring_seconds": sum(r["cuda_seconds"] for r in scores),
        "cuda_generation_seconds": sum(r["cuda_seconds"] for r in generations),
        "peak_gpu_memory_bytes": max((r["peak_gpu_memory_bytes"] for r in scores + generations), default=0),
        "evaluator_calls": 0, "tool_executions": 0,
        "scope": "Spaced-JSON scores and selected greedy next replies; no tool execution or evaluator calls.",
    }
    result["cuda_seconds"] = result["cuda_scoring_seconds"] + result["cuda_generation_seconds"]
    result["cuda_hours"] = result["cuda_seconds"] / 3600
    write_json(output / "summary.json", result)
    return result


def run(args):
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    design = json.loads(args.design.read_text(encoding="utf-8"))
    format_items = []
    for item in design["items"]:
        candidates = {name: spaced_tool(text) for name, text in item["candidates"].items() if name.endswith("_tool")}
        format_items.append({**item, "compact_candidates": item["candidates"], "candidates": candidates})
    write_json(output / "design_used.json", design)
    write_json(output / "format_design_used.json", {**design, "items": format_items, "format": "standard_spaced_json"})
    settings = {"model_id": "Qwen/Qwen2.5-7B-Instruct", "model_path": str(args.model_path),
                "vector_dir": str(args.vector_dir), "easyedit_dir": str(args.easyedit_dir),
                "layer": 14, "alpha": .5, "dtype": "bfloat16", "seed": 20261027,
                "scoring_eos_included": False, "scoring_use_cache": False,
                "generation": {"do_sample": False, "repetition_penalty": 1.0, "num_beams": 1,
                               "temperature": 1.0, "top_k": 0, "top_p": 1.0,
                               "use_cache": True, "max_new_tokens": 2048}}
    write_json(output / "settings.json", settings)
    score_path, generation_path = output / "format_scores.jsonl", output / "greedy_replies.jsonl"
    scores, generations = read_rows(score_path), read_rows(generation_path)
    done_scores = {(r["item_id"], r["condition"], r["candidate_name"]) for r in scores}
    done_greedy = {(r["item_id"], r["condition"]) for r in generations}
    greedy_items = [i for i in design["items"] if args.greedy_items == "all" or i["item_id"] in args.additional_items]
    scoring_items = format_items if args.stage in ["format", "all"] else []
    greedy_items = greedy_items if args.stage in ["greedy", "all"] else []
    score_units = {(i["item_id"], c, name) for i in scoring_items for c in ["A", "C"] for name in i["candidates"]}
    greedy_units = {(i["item_id"], c) for i in greedy_items for c in args.conditions}
    if score_units <= done_scores and greedy_units <= done_greedy:
        print(json.dumps(summarize(output, scores, generations)), flush=True)
        return
    session = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "status": "loading",
               "existing_scoring_calls": len(scores), "existing_generation_calls": len(generations)}
    started = time.perf_counter()
    write_json(output / "active_session.json", session)
    sys.path.insert(0, str(args.project_root / "code"))
    from tools.easyedit_runtime import load_easyedit_runtime
    from explorations.decision_diagnostics.score_candidates import candidate_logprobs
    import torch

    torch.manual_seed(20261027)
    torch.cuda.set_device("cuda:0")
    torch.cuda.reset_peak_memory_stats(0)
    runtime = load_easyedit_runtime(args.easyedit_dir)
    common = {"model_name_or_path": str(args.model_path), "device": "cuda:0", "dtype": "bfloat16",
              "use_chat_template": True, "system_prompt": "", "vllm_enable": False, "seed": 20261027}
    hp = runtime.CAAHyperParams(**common, layers=[14], save_vectors=False, save_activations=False)
    wrapper, tokenizer = runtime.get_model(hp)
    wrapper.model.eval().requires_grad_(False)
    wrapper.set_save_activations(False)
    vector = torch.load(args.vector_dir / "layer_14.pt", map_location="cpu", weights_only=True)
    application = runtime.ApplyCAAHyperParams(**common, layers=[14], multipliers=[.5], steer_vector_load_dir=str(args.vector_dir))
    torch.cuda.synchronize()
    session.update(status="running", model_loading_wall_seconds=time.perf_counter() - started,
                   gpu_name=torch.cuda.get_device_name(0),
                   versions={name: importlib.metadata.version(name) for name in ["torch", "transformers", "accelerate"]})
    write_json(output / "active_session.json", session)
    old_scoring, old_generation = len(scores), len(generations)
    with torch.inference_mode(), score_path.open("a", encoding="utf-8") as stream:
        for item in scoring_items:
            prefix = tokenizer.apply_chat_template(item["messages"], tools=item["tools"], tokenize=True, add_generation_prompt=True)
            assert len(prefix) == item["source_input_tokens"]
            for condition in ["A", "C"]:
                runtime.reset_caa_layers(wrapper, [14])
                if condition == "C":
                    runtime.apply_caa(application, pipline=wrapper, vector={"layer_14": vector})
                for name, text in item["candidates"].items():
                    if (item["item_id"], condition, name) in done_scores:
                        continue
                    ids = tokenizer.encode(text, add_special_tokens=False)
                    inputs = torch.tensor([prefix + ids[:-1]], device="cuda:0")
                    attention = torch.ones_like(inputs)
                    begin, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
                    torch.cuda.synchronize()
                    wall = time.perf_counter()
                    begin.record()
                    prediction = wrapper.model(input_ids=inputs, attention_mask=attention, use_cache=False)
                    values = candidate_logprobs(prediction.logits, len(prefix), ids, torch)
                    total, mean = values.sum().item(), values.mean().item()
                    end.record()
                    torch.cuda.synchronize()
                    row = {"item_id": item["item_id"], "task_id": item["task_id"], "condition": condition,
                           "analysis_group": item["analysis_group"], "used_for_vector": item["used_for_vector"],
                           "candidate_name": name, "candidate_text": text, "compact_text": item["compact_candidates"][name],
                           "format": "standard_spaced_json", "same_action_as_compact": True,
                           "prompt_tokens": len(prefix), "candidate_tokens": len(ids), "candidate_token_ids": ids,
                           "total_logprob_nats": total, "mean_logprob_nats": mean,
                           "token_logprobs_nats": values.cpu().tolist(), "cuda_seconds": begin.elapsed_time(end) / 1000,
                           "wall_seconds": time.perf_counter() - wall,
                           "peak_gpu_memory_bytes": torch.cuda.max_memory_allocated(0)}
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    stream.flush()
                    scores.append(row)
                    print(json.dumps({k: row[k] for k in ["item_id", "condition", "candidate_name", "total_logprob_nats"]}), flush=True)
                    del prediction, values, inputs, attention
    with torch.inference_mode(), generation_path.open("a", encoding="utf-8") as stream:
        for item in greedy_items:
            for condition in args.conditions:
                if (item["item_id"], condition) in done_greedy:
                    continue
                runtime.reset_caa_layers(wrapper, [14])
                if condition == "C":
                    runtime.apply_caa(application, pipline=wrapper, vector={"layer_14": vector})
                torch.manual_seed(20261027)
                inputs = tokenizer.apply_chat_template(item["messages"], tools=item["tools"], add_generation_prompt=True,
                                                      return_dict=True, return_tensors="pt").to("cuda:0")
                prompt_length = inputs["input_ids"].shape[1]
                assert prompt_length == item["source_input_tokens"]
                begin, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
                torch.cuda.synchronize()
                wall = time.perf_counter()
                begin.record()
                generated = wrapper.model.generate(**inputs, pad_token_id=tokenizer.eos_token_id, **settings["generation"])
                end.record()
                torch.cuda.synchronize()
                ids = generated[0, prompt_length:].cpu().tolist()
                row = {"item_id": item["item_id"], "task_id": item["task_id"], "condition": condition,
                       "alpha": .5 if condition == "C" else 0,
                       "source_turn_index": item["source_turn_index"], "source_call_index": item["source_call_index"],
                       "prompt_tokens": prompt_length, "generated_tokens": len(ids), "generated_token_ids": ids,
                       "raw_completion": tokenizer.decode(ids, skip_special_tokens=True),
                       "cuda_seconds": begin.elapsed_time(end) / 1000, "wall_seconds": time.perf_counter() - wall,
                       "peak_gpu_memory_bytes": torch.cuda.max_memory_allocated(0), "tool_executed": False}
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                stream.flush()
                generations.append(row)
                print(json.dumps({k: row[k] for k in ["item_id", "condition", "generated_tokens", "cuda_seconds"]}), flush=True)
                del generated, inputs
    runtime.reset_caa_layers(wrapper, [14])
    result = summarize(output, scores, generations)
    session.update(status="complete", finished_at_utc=datetime.now(timezone.utc).isoformat(),
                   process_wall_seconds=time.perf_counter() - started,
                   new_scoring_calls=len(scores) - old_scoring, new_generation_calls=len(generations) - old_generation,
                   cuda_seconds_this_session=sum(r["cuda_seconds"] for r in scores[old_scoring:] + generations[old_generation:]))
    with (output / "sessions.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(session, ensure_ascii=False) + "\n")
    write_json(output / "active_session.json", session)
    print(json.dumps(result), flush=True)


def main():
    root = ROOT
    config = json.loads((root / "configs/explorations/decision_diagnostics.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=root)
    parser.add_argument("--model-path", type=Path, default=root / config["model_path"])
    parser.add_argument("--easyedit-dir", type=Path, default=root / config["easyedit_root"])
    parser.add_argument("--vector-dir", type=Path, default=root / config["vector_dir"])
    parser.add_argument("--design", type=Path, default=root / config["design"])
    parser.add_argument("--output", type=Path, default=root / config["output"] / "format_control")
    parser.add_argument("--stage", choices=["format", "greedy", "all"], default="all")
    parser.add_argument("--greedy-items", choices=["new", "all"], default="new")
    parser.add_argument("--conditions", choices=["A", "C"], nargs="+", default=["C"])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    from run_agent import package_path
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, package_path(value))
    args.additional_items = config["new_greedy_items"]
    if args.dry_run:
        design = json.loads(args.design.read_text(encoding="utf-8"))
        spaced = [spaced_tool(t) for i in design["items"] for n, t in i["candidates"].items() if n.endswith("_tool")]
        selected = [i for i in design["items"] if args.greedy_items == "all" or i["item_id"] in args.additional_items]
        print(json.dumps({"format_forward_calls": 2 * len(spaced) if args.stage in ["format", "all"] else 0,
                          "greedy_prefixes": len(selected) if args.stage in ["greedy", "all"] else 0,
                          "generation_calls": len(selected) * len(args.conditions) if args.stage in ["greedy", "all"] else 0,
                          "conditions": args.conditions, "tool_executions": 0}))
        return
    run(args)


if __name__ == "__main__":
    main()
