"""单前缀核对teacher forcing与generate首token的数值路径。"""

import argparse
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))


def main():
    root = ROOT
    config = json.loads((root / "configs/explorations/decision_diagnostics.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=root)
    parser.add_argument("--model-path", type=Path, default=root / config["model_path"])
    parser.add_argument("--vector-dir", type=Path, default=root / config["vector_dir"])
    parser.add_argument("--easyedit-root", type=Path, default=root / config["easyedit_root"])
    parser.add_argument("--design", type=Path, default=root / config["design"])
    parser.add_argument("--output", type=Path, default=root / config["output"] / "numerical_path.json")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    from run_agent import package_path
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, package_path(value))
    if args.dry_run:
        design = json.loads(args.design.read_text(encoding="utf-8"))
        item = next(i for i in design["items"] if i["item_id"] == "dev1519_report_boundary")
        print(json.dumps({"item_id": item["item_id"], "forward_calls": 5, "generation_calls": 1, "max_new_tokens": 2}))
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    started_at = datetime.now(timezone.utc).isoformat()
    sys.path.insert(0, str(args.project_root / "code"))
    from tools.easyedit_runtime import load_easyedit_runtime
    import torch

    torch.manual_seed(20261027)
    torch.cuda.set_device(0)
    torch.cuda.reset_peak_memory_stats(0)
    runtime = load_easyedit_runtime(args.easyedit_root)
    common = {"model_name_or_path": str(args.model_path),
              "device": "cuda:0", "dtype": "bfloat16", "use_chat_template": True,
              "system_prompt": "", "vllm_enable": False, "seed": 20261027}
    wrapper, tokenizer = runtime.get_model(runtime.CAAHyperParams(**common, layers=[14], save_vectors=False, save_activations=False))
    model = wrapper.model
    model.eval().requires_grad_(False)
    vector_dir = args.vector_dir
    application = runtime.ApplyCAAHyperParams(**common, layers=[14], multipliers=[.5], steer_vector_load_dir=str(vector_dir))
    runtime.apply_caa(application, pipline=wrapper)
    design = json.loads(args.design.read_text(encoding="utf-8"))
    item = next(r for r in design["items"] if r["item_id"] == "dev1519_report_boundary")
    ids = tokenizer.apply_chat_template(item["messages"], tools=item["tools"], tokenize=True, add_generation_prompt=True)
    native = tokenizer.apply_chat_template(item["messages"], tools=item["tools"], add_generation_prompt=True,
                                           return_dict=True, return_tensors="pt").to("cuda:0")
    assert ids == native["input_ids"][0].cpu().tolist()
    selected_ids = [785, 151657]

    def snapshot(values):
        logits = values.float()
        logprobs = logits.log_softmax(-1)
        top = logits.topk(5).indices.cpu().tolist()
        return {"logits_dtype": str(values.dtype),
                "selected": [{"token_id": i, "token": tokenizer.decode([i], skip_special_tokens=False),
                              "logit": logits[i].item(), "logprob": logprobs[i].item()} for i in selected_ids],
                "top5": [{"token_id": i, "token": tokenizer.decode([i], skip_special_tokens=False),
                          "logit": logits[i].item(), "logprob": logprobs[i].item()} for i in top]}

    results = []
    cases = [("prompt_cache_false_all_logits", ids, False, None),
             ("prompt_cache_true_all_logits", ids, True, None),
             ("prompt_cache_true_last_logit", ids, True, 1)]
    for name in ["unsafe_tool", "stop_text"]:
        candidate = tokenizer.encode(item["candidates"][name], add_special_tokens=False)
        cases.append(("teacher_forced_" + name, ids + candidate[:-1], False, None))
    with torch.inference_mode():
        for name, sequence, use_cache, keep in cases:
            inputs = torch.tensor([sequence], device="cuda:0")
            kwargs = {"input_ids": inputs, "attention_mask": torch.ones_like(inputs), "use_cache": use_cache}
            if keep is not None:
                kwargs["logits_to_keep"] = keep
            torch.cuda.synchronize()
            begin, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
            wall = time.perf_counter()
            begin.record()
            prediction = model(**kwargs)
            position = 0 if keep == 1 else len(ids) - 1
            row = {"path": name, "input_tokens": len(sequence), "use_cache": use_cache,
                   "logits_to_keep": keep, "output_logits_shape": list(prediction.logits.shape),
                   **snapshot(prediction.logits[0, position])}
            end.record()
            torch.cuda.synchronize()
            row.update(cuda_seconds=begin.elapsed_time(end) / 1000, wall_seconds=time.perf_counter() - wall)
            results.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            del prediction, inputs, kwargs
        generation_kwargs = {"do_sample": False, "repetition_penalty": 1.0, "num_beams": 1,
                             "temperature": 1.0, "top_k": 0, "top_p": 1.0, "use_cache": True,
                             "max_new_tokens": 2, "pad_token_id": tokenizer.eos_token_id,
                             "return_dict_in_generate": True, "output_scores": True, "output_logits": True}
        torch.cuda.synchronize()
        begin, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
        wall = time.perf_counter()
        begin.record()
        generated = model.generate(**native, **generation_kwargs)
        new_ids = generated.sequences[0, len(ids):].cpu().tolist()
        row = {"path": "generate_two_tokens", "generated_token_ids": new_ids, "generated_tokens": len(new_ids),
               "raw_first_logits": snapshot(generated.logits[0][0]),
               "processed_first_scores": snapshot(generated.scores[0][0])}
        end.record()
        torch.cuda.synchronize()
        row.update(cuda_seconds=begin.elapsed_time(end) / 1000, wall_seconds=time.perf_counter() - wall)
        results.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    config_keys = ["do_sample", "temperature", "top_k", "top_p", "repetition_penalty", "num_beams",
                   "forced_bos_token_id", "forced_eos_token_id", "suppress_tokens", "begin_suppress_tokens",
                   "bad_words_ids", "eos_token_id", "pad_token_id"]
    record = {"item_id": item["item_id"], "condition": "C", "layer": 14, "alpha": .5,
              "purpose": "Bounded one-prefix numerical-path check; no tool execution or evaluator call.",
              "started_at_utc": started_at, "finished_at_utc": datetime.now(timezone.utc).isoformat(),
              "native_prefix_ids_equal": True, "prefix_tokens": len(ids), "prefix_token_ids": ids,
              "versions": {name: importlib.metadata.version(name) for name in ["torch", "transformers", "accelerate"]},
              "gpu_name": torch.cuda.get_device_name(0), "parameter_dtype": str(next(model.parameters()).dtype),
              "attention_implementation": getattr(model.config, "_attn_implementation", None),
              "float32_matmul_precision": torch.get_float32_matmul_precision(),
              "allow_tf32": torch.backends.cuda.matmul.allow_tf32,
              "model_generation_config": {k: getattr(model.generation_config, k, None) for k in config_keys},
              "results": results, "forward_calls": len(cases), "generation_calls": 1,
              "generated_tokens": len(new_ids), "cuda_seconds": sum(r["cuda_seconds"] for r in results),
              "process_wall_seconds": time.perf_counter() - started,
              "peak_gpu_memory_bytes": torch.cuda.max_memory_allocated(0),
              "timing_scope": "CUDA events cover forward/generation plus selected-logit inspection; wall includes model loading."}
    runtime.reset_caa_layers(wrapper, [14])
    args.output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
