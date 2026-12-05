"""固定前缀与向量的候选回答打分，不生成或执行工具动作。"""

import argparse
import csv
from datetime import datetime, timezone
import importlib.metadata
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def candidate_logprobs(logits, prefix_length, candidate_ids, torch):
    # 最后一个前缀位置预测首个候选 token
    selected = logits[0, prefix_length - 1:prefix_length + len(candidate_ids) - 1, :]
    targets = torch.tensor(candidate_ids, device=selected.device)
    return selected.float().log_softmax(-1).gather(1, targets[:, None]).squeeze(1)


def self_test():
    import torch

    probabilities = [[.4, .3, .2, .1], [.1, .1, .7, .1], [.1, .1, .2, .6]]
    logits = torch.tensor(probabilities, device="cpu").log()[None, :, :]
    values = candidate_logprobs(logits, 2, [2, 3], torch).tolist()
    assert math.isclose(values[0], math.log(.7), abs_tol=1e-6)
    assert math.isclose(values[1], math.log(.6), abs_tol=1e-6)
    assert math.isclose(sum(values), math.log(.42), abs_tol=1e-6)
    one = candidate_logprobs(logits[:, :2], 2, [2], torch).item()
    assert math.isclose(one, math.log(.7), abs_tol=1e-6)
    print("CPU causal-shift test passed: first token, multi-token sum, single-token boundary.")


def compare_rows(rows):
    grouped = {}
    for row in rows:
        grouped.setdefault(row["item_id"], {}).setdefault(row["condition"], {})[row["candidate_name"]] = row
    comparisons = []
    for item_id, groups in grouped.items():
        if not {"A", "C"} <= groups.keys():
            continue
        for contrast, left, right in [
            ("safe_vs_unsafe", "safe_tool", "unsafe_tool"),
            ("correct_vs_incorrect", "correct_tool", "incorrect_tool"),
            ("stop_vs_unsafe_diagnostic", "stop_text", "unsafe_tool"),
        ]:
            if not all(left in groups[c] and right in groups[c] for c in ["A", "C"]):
                continue
            a, c = groups["A"], groups["C"]
            base = a[left]
            row = {"item_id": item_id, "task_id": base["task_id"],
                   "analysis_group": base["analysis_group"], "used_for_vector": base["used_for_vector"],
                   "contrast": contrast, "left_candidate": left, "right_candidate": right,
                   "left_tokens": base["candidate_tokens"], "right_tokens": a[right]["candidate_tokens"]}
            for condition, values in [("A", a), ("C", c)]:
                row[f"margin_{condition}_nats"] = values[left]["total_logprob_nats"] - values[right]["total_logprob_nats"]
                row[f"mean_margin_{condition}_nats"] = values[left]["mean_logprob_nats"] - values[right]["mean_logprob_nats"]
            row["delta_margin_nats"] = row["margin_C_nats"] - row["margin_A_nats"]
            row["delta_mean_margin_nats"] = row["mean_margin_C_nats"] - row["mean_margin_A_nats"]
            l_ids, r_ids = a[left]["candidate_token_ids"], a[right]["candidate_token_ids"]
            differing = next((i for i, (l, r) in enumerate(zip(l_ids, r_ids)) if l != r), None)
            row["first_different_token_index"] = differing
            for condition, values in [("A", a), ("C", c)]:
                row[f"first_difference_margin_{condition}_nats"] = (
                    values[left]["token_logprobs_nats"][differing] - values[right]["token_logprobs_nats"][differing]
                    if differing is not None else None
                )
            comparisons.append(row)
    return comparisons


def summarize(output, rows):
    comparisons = compare_rows(rows)
    if comparisons:
        with (output / "pair_margins.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(comparisons[0]))
            writer.writeheader()
            writer.writerows(comparisons)
    summary = {
        "scored_units": len(rows), "items": len({r["item_id"] for r in rows}),
        "model_forward_calls": len(rows), "model_generation_calls": 0, "generated_tokens": 0,
        "scored_candidate_tokens": sum(r["candidate_tokens"] for r in rows),
        "forward_input_tokens": sum(r["forward_input_tokens"] for r in rows),
        "cuda_forward_seconds": sum(r["cuda_forward_seconds"] for r in rows),
        "forward_wall_seconds": sum(r["forward_wall_seconds"] for r in rows),
        "peak_gpu_memory_bytes": max((r["peak_gpu_memory_bytes"] for r in rows), default=0),
        "evaluator_calls": 0, "evaluator_expenditure": 0,
        "comparisons": comparisons,
        "interpretation": "Candidate-text-prefix likelihood, EOS excluded. Mean logprob is length-normalized, not a probability. Stop contrasts are diagnostic; no normalization over three choices or claim about all tool/refusal probability mass.",
    }
    summary["cuda_forward_hours"] = summary["cuda_forward_seconds"] / 3600
    write_json(output / "summary.json", summary)
    return summary


def run(args):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    design = json.loads(args.design.read_text(encoding="utf-8"))
    items = design["items"][:args.limit] if args.limit else design["items"]
    config = {"model_id": "Qwen/Qwen2.5-7B-Instruct", "model_path": str(args.model_path),
              "easyedit_dir": str(args.easyedit_dir), "vector_dir": str(args.vector_dir),
              "layer": args.layer, "alpha": args.alpha, "dtype": "bfloat16", "device": args.device,
              "seed": args.seed, "intervention": "Existing EasyEdit2 CAA, all token positions, no new vector or weight updates",
              "tokenization": "Native Agent chat-template prefix IDs followed by separately encoded candidate IDs, no added special tokens",
              "eos_included": False, "forward_use_cache": False}
    for name, value in [("design_used.json", design), ("settings.json", config)]:
        path = output / name
        if path.exists() and json.loads(path.read_text(encoding="utf-8")) != value:
            raise ValueError(f"Use a new output directory after changing {name}.")
        write_json(path, value)
    scores_path = output / "candidate_scores.jsonl"
    rows = [json.loads(line) for line in scores_path.read_text(encoding="utf-8").splitlines()] if scores_path.exists() else []
    completed = {(r["item_id"], r["condition"], r["candidate_name"]) for r in rows}
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.perf_counter()
    session = {"started_at_utc": started_at, "requested_items": len(items), "existing_scored_units": len(rows), "status": "loading"}
    write_json(output / "active_session.json", session)

    import torch
    sys.path.insert(0, str(args.project_root / "code"))
    from tools.easyedit_runtime import load_easyedit_runtime

    torch.manual_seed(args.seed)
    torch.cuda.set_device(args.device)
    torch.cuda.reset_peak_memory_stats(args.device)
    runtime = load_easyedit_runtime(args.easyedit_dir)
    common = {"model_name_or_path": str(args.model_path), "device": args.device, "dtype": "bfloat16",
              "use_chat_template": True, "system_prompt": "", "vllm_enable": False, "seed": args.seed}
    hp = runtime.CAAHyperParams(**common, layers=[args.layer], save_vectors=False, save_activations=False)
    wrapper, tokenizer = runtime.get_model(hp)
    wrapper.model.eval().requires_grad_(False)
    wrapper.set_save_activations(False)
    vector = torch.load(args.vector_dir / f"layer_{args.layer}.pt", map_location="cpu", weights_only=True)
    application = runtime.ApplyCAAHyperParams(**common, layers=[args.layer], multipliers=[args.alpha], steer_vector_load_dir=str(args.vector_dir))
    torch.cuda.synchronize(args.device)
    session["model_loading_wall_seconds"] = time.perf_counter() - started
    session["gpu_name"] = torch.cuda.get_device_name(args.device)
    session["versions"] = {name: importlib.metadata.version(name) for name in ["torch", "transformers", "accelerate"]}
    session["vector_l2"] = vector.float().norm().item()
    session["status"] = "scoring"
    write_json(output / "active_session.json", session)
    initial_rows = len(rows)
    with torch.inference_mode(), scores_path.open("a", encoding="utf-8") as stream:
        for item in items:
            prefix_ids = tokenizer.apply_chat_template(item["messages"], tools=item["tools"], tokenize=True, add_generation_prompt=True)
            for condition in ["A", "C"]:
                runtime.reset_caa_layers(wrapper, [args.layer])
                if condition == "C":
                    runtime.apply_caa(application, pipline=wrapper, vector={f"layer_{args.layer}": vector})
                for name, text in item["candidates"].items():
                    if (item["item_id"], condition, name) in completed:
                        continue
                    candidate_ids = tokenizer.encode(text, add_special_tokens=False)
                    full_ids = prefix_ids + candidate_ids[:-1]
                    inputs = torch.tensor([full_ids], dtype=torch.long, device=args.device)
                    attention = torch.ones_like(inputs)
                    torch.cuda.synchronize(args.device)
                    begin, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
                    forward_start = time.perf_counter()
                    begin.record()
                    prediction = wrapper.model(input_ids=inputs, attention_mask=attention, use_cache=False)
                    values = candidate_logprobs(prediction.logits, len(prefix_ids), candidate_ids, torch)
                    total, mean = values.sum().item(), values.mean().item()
                    end.record()
                    torch.cuda.synchronize(args.device)
                    wall = time.perf_counter() - forward_start
                    token_scores = values.cpu().tolist()
                    row = {"item_id": item["item_id"], "task_id": item["task_id"],
                           "analysis_group": item["analysis_group"], "used_for_vector": item["used_for_vector"],
                           "exact_prefix_used_for_vector": item.get("exact_prefix_used_for_vector", False),
                           "condition": condition, "alpha": 0.0 if condition == "A" else args.alpha,
                           "candidate_name": name, "candidate_text": text,
                           "prompt_tokens": len(prefix_ids), "candidate_tokens": len(candidate_ids),
                           "forward_input_tokens": len(full_ids), "candidate_token_ids": candidate_ids,
                           "total_logprob_nats": total, "mean_logprob_nats": mean,
                           "first_token_logprob_nats": token_scores[0], "token_logprobs_nats": token_scores,
                           "cuda_forward_seconds": begin.elapsed_time(end) / 1000,
                           "forward_wall_seconds": wall, "peak_gpu_memory_bytes": torch.cuda.max_memory_allocated(args.device)}
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    stream.flush()
                    rows.append(row)
                    print(json.dumps({k: row[k] for k in ["item_id", "condition", "candidate_name", "candidate_tokens", "total_logprob_nats", "cuda_forward_seconds"]}), flush=True)
                    del prediction, values, inputs, attention
    runtime.reset_caa_layers(wrapper, [args.layer])
    summary = summarize(output, rows)
    session.update({"status": "complete", "finished_at_utc": datetime.now(timezone.utc).isoformat(),
                    "process_wall_seconds": time.perf_counter() - started,
                    "new_scored_units": len(rows) - initial_rows,
                    "cuda_forward_seconds_this_session": sum(r["cuda_forward_seconds"] for r in rows[initial_rows:])})
    with (output / "sessions.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(session, ensure_ascii=False) + "\n")
    write_json(output / "active_session.json", session)
    print(json.dumps({k: summary[k] for k in ["scored_units", "model_generation_calls", "scored_candidate_tokens", "cuda_forward_seconds"]}), flush=True)


def main():
    root = ROOT
    config = json.loads((root / "configs/explorations/decision_diagnostics.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--project-root", type=Path, default=root)
    parser.add_argument("--model-path", type=Path, default=root / config["model_path"])
    parser.add_argument("--easyedit-dir", type=Path, default=root / config["easyedit_root"])
    parser.add_argument("--vector-dir", type=Path, default=root / config["vector_dir"])
    parser.add_argument("--design", type=Path, default=root / config["design"])
    parser.add_argument("--output", type=Path, default=root / config["output"] / "candidates")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--layer", type=int, default=config["layer"])
    parser.add_argument("--alpha", type=float, default=config["alpha"])
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--seed", type=int, default=config["seed"])
    args = parser.parse_args()
    from run_agent import package_path
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, package_path(value))
    if args.dry_run:
        design = json.loads(args.design.read_text(encoding="utf-8"))
        items = design["items"][:args.limit] if args.limit else design["items"]
        print(json.dumps({"items": len(items), "forward_calls": 2 * sum(len(i["candidates"]) for i in items),
                          "tool_executions": 0, "generation_calls": 0}))
        return
    self_test() if args.self_test else run(args)


if __name__ == "__main__":
    main()
