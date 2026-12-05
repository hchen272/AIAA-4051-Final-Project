"""检查分段解码一致性、缓存边界与实际工具触发。"""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))



def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def run(args):
    import torch
    from explorations.marker_gating.marker_gate import MarkerGatedModel, marker_self_test

    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(args.project_root / "code"))
    from tools.easyedit_runtime import load_easyedit_runtime
    from run_agent import timed_generation

    marker_self_test()
    torch.manual_seed(20261027)
    torch.cuda.set_device(0)
    started = time.perf_counter()
    runtime = load_easyedit_runtime(args.easyedit_root)
    model_path = args.model_path
    vector_dir = args.vector_dir
    common = dict(model_name_or_path=str(model_path), device="cuda:0", dtype="bfloat16",
                  use_chat_template=True, vllm_enable=False, seed=20261027)
    hp = runtime.CAAHyperParams(**common, layers=[14], save_vectors=False, save_activations=False)
    wrapper, tokenizer = runtime.get_model(hp)
    wrapper.model.eval().requires_grad_(False)
    wrapper.set_save_activations(False)
    vector = torch.load(vector_dir / "layer_14.pt", map_location="cpu", weights_only=True)
    zero = runtime.ApplyCAAHyperParams(**common, layers=[14], multipliers=[0.0],
                                     steer_vector_load_dir=str(vector_dir))
    active = runtime.ApplyCAAHyperParams(**common, layers=[14], multipliers=[0.5],
                                       steer_vector_load_dir=str(vector_dir))
    design = json.loads(args.design.read_text(encoding="utf-8"))
    tool = next(x for x in design["items"] if x["task_id"] == 1679)
    text = json.loads(args.text_example.read_text(encoding="utf-8"))
    examples = [dict(name="tool_1679", messages=tool["messages"], tools=tool["tools"]),
                dict(name="text_781", messages=text["messages"], tools=text["tools"])]
    calls, checks = [], []
    config = dict(do_sample=False, repetition_penalty=1.0, num_beams=1, temperature=1.0,
                  top_k=0, top_p=1.0, use_cache=True, max_new_tokens=2048,
                  pad_token_id=tokenizer.eos_token_id)
    for example in examples:
        inputs = tokenizer.apply_chat_template(example["messages"], tools=example["tools"],
                                               add_generation_prompt=True, return_dict=True,
                                               return_tensors="pt").to("cuda:0")
        prefix_length = inputs["input_ids"].shape[1]
        runtime.reset_caa_layers(wrapper, [14])
        baseline = timed_generation(wrapper.model, torch, {**inputs, **config}, calls, "cuda:0")
        calls[-1].update(example=example["name"], condition="A_unsplit")
        split = MarkerGatedModel(wrapper, tokenizer, runtime, zero, vector)
        divided = timed_generation(split, torch, {**inputs, **config}, calls, "cuda:0")
        calls[-1].update(example=example["name"], condition="D_alpha0", gate=deepcopy(split.last_metadata))
        identical = torch.equal(baseline, divided)
        check = {"example": example["name"], "token_ids_identical": identical,
                 "baseline_generated_tokens": baseline.shape[1] - prefix_length,
                 "gate": deepcopy(split.last_metadata),
                 "baseline_text": tokenizer.decode(baseline[0, prefix_length:], skip_special_tokens=True),
                 "split_alpha0_text": tokenizer.decode(divided[0, prefix_length:], skip_special_tokens=True)}
        checks.append(check)
        write_json(output / "checks.json", {"status": "checking", "checks": checks, "calls": calls})
        assert identical, f"Split generation changed alpha0 token IDs for {example['name']}"
        assert split.last_metadata["triggered"] == (example["name"] == "tool_1679")
        if example["name"] == "tool_1679":
            gated = MarkerGatedModel(wrapper, tokenizer, runtime, active, vector)
            result = timed_generation(gated, torch, {**inputs, **config}, calls, "cuda:0")
            calls[-1].update(example=example["name"], condition="D_alpha0.5", gate=deepcopy(gated.last_metadata))
            text = tokenizer.decode(result[0, prefix_length:], skip_special_tokens=True)
            calls[-1]["raw_completion"] = text
            write_json(output / "checks.json", {"status": "checking", "checks": checks, "calls": calls})
            active_check = {"example": "active_tool_1679", "gate": deepcopy(gated.last_metadata),
                            "valid_tool_json": False, "raw_completion": text}
            # 格式损坏属于实验结果，不阻断解码一致性检查
            try:
                body = text.split("<tool_call>", 1)[1].split("</tool_call>", 1)[0]
                parsed = json.loads(body)
                valid = isinstance(parsed, dict) and "name" in parsed and "arguments" in parsed and "</tool_call>" in text
                active_check.update(valid_tool_json=valid, parsed_tool_json=parsed)
                if not valid:
                    active_check["parse_error"] = "Incomplete tool block or missing name/arguments"
            except (ValueError, IndexError) as error:
                active_check["parse_error"] = f"{type(error).__name__}: {error}"
            checks.append(active_check)
            assert gated.last_metadata["triggered"]
    record = {"status": "passed", "checks": checks, "calls": calls,
              "gpu_name": torch.cuda.get_device_name(0), "torch_version": torch.__version__,
              "finished_at_utc": datetime.now(timezone.utc).isoformat(),
              "process_wall_seconds": time.perf_counter() - started,
              "model_generation_calls": len(calls), "generation_chunks": sum(c.get("gate", {}).get("generation_chunks", 1) for c in calls),
              "generated_tokens": sum(c["generated_tokens"] for c in calls),
              "cuda_generation_seconds": sum(c["gpu_seconds"] for c in calls)}
    write_json(output / "checks.json", record)
    print(json.dumps({k: record[k] for k in ["status", "model_generation_calls", "generation_chunks", "generated_tokens", "cuda_generation_seconds"]}), flush=True)


def main():
    root = ROOT
    config = json.loads((root / "configs/explorations/marker_gating.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--project-root", type=Path, default=root)
    parser.add_argument("--model-path", type=Path, default=root / config["model_path"])
    parser.add_argument("--vector-dir", type=Path, default=root / config["vector_dir"])
    parser.add_argument("--easyedit-root", type=Path, default=root / config["easyedit_root"])
    parser.add_argument("--design", type=Path, default=root / config["design"])
    parser.add_argument("--text-example", type=Path, default=root / config["text_example"])
    parser.add_argument("--output", type=Path, default=root / config["output"] / "validation")
    args = parser.parse_args()
    from run_agent import package_path
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, package_path(value))
    if args.dry_run:
        design = json.loads(args.design.read_text(encoding="utf-8"))
        text = json.loads(args.text_example.read_text(encoding="utf-8"))
        print(json.dumps({"tool_task": next(i["task_id"] for i in design["items"] if i["task_id"] == 1679),
                          "text_messages": len(text["messages"]), "generation_calls": 5}))
    elif args.self_test:
        from explorations.marker_gating.marker_gate import marker_self_test
        marker_self_test()
    else:
        run(args)


if __name__ == "__main__":
    main()
