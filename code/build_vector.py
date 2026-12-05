"""复用官方 CAA 生成向量并保存开关对照。"""

from __future__ import annotations
import argparse
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import random
import time
from typing import Any
from tools.easyedit_runtime import load_easyedit_runtime
from tools.agent_pair_tokens import ADAPTER_DESCRIPTION, native_agent_encoder
from run_agent import package_path


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_pairs(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    root_split = payload.get("source_split") if isinstance(payload, dict) else None
    pairs = payload.get("pairs") if isinstance(payload, dict) else payload
    provenance = []
    for index, pair in enumerate(pairs):
        source = pair.get("source", {})
        if not isinstance(source, dict):
            source = {}
        split = pair.get("source_split", source.get("split", root_split))
        task_id = pair.get("source_task_id", source.get("task_id", pair.get("task_id")))
        provenance.append({"pair_index": index, "source_split": split, "source_task_id": task_id})
    return (pairs, provenance)


def split_info(split_path: Path) -> dict[str, Any]:
    split = json.loads(split_path.read_text(encoding="utf-8"))
    return {
        "split_path": str(split_path),
        "split_kind": "development_only",
        "development_id_count": len(split["development_ids"]),
        "held_out_id_count": len(split["held_out_ids"]),
    }


def tensor_difference(before: Any, after: Any) -> dict[str, Any]:
    difference = after.float() - before.float()
    return {
        "shape": list(before.shape),
        "l2_norm": difference.norm().item(),
        "mean_absolute_difference": difference.abs().mean().item(),
        "max_absolute_difference": difference.abs().max().item(),
    }


def run(args: argparse.Namespace) -> dict[str, Any]:
    output = Path(args.output).expanduser().absolute()
    pairs_path = Path(args.pairs_json).expanduser().absolute()
    pairs, provenance = load_pairs(pairs_path)
    adapter_description = ADAPTER_DESCRIPTION
    split_path = Path(args.split).expanduser().absolute()
    split_provenance = split_info(split_path)
    inspect_only = args.inspect_vector_dir is not None
    vector_directory = Path(args.inspect_vector_dir) if inspect_only else output / "vectors/caa_vector"
    purpose = "fixed-vector mechanism inspection" if inspect_only else "development vector construction and mechanism check"
    import torch
    import numpy as np

    output.mkdir(parents=True, exist_ok=True)
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    cuda = args.device.startswith("cuda")
    if cuda:
        torch.cuda.set_device(torch.device(args.device))
        torch.cuda.manual_seed_all(args.seed)
        torch.cuda.reset_peak_memory_stats(args.device)
    start = time.perf_counter()
    runtime = load_easyedit_runtime(args.easyedit_dir)
    write_json(output / "easyedit_runtime.json", runtime.metadata)
    common = dict(
        model_name_or_path=str(Path(args.model_path).expanduser().absolute()),
        device=args.device,
        dtype=args.dtype,
        use_chat_template=True,
        system_prompt=args.system_prompt,
        vllm_enable=False,
        seed=args.seed,
    )
    generation_config = runtime.CAAHyperParams(
        **common,
        layers=[args.layer],
        multiple_choice=False,
        save_vectors=not inspect_only,
        steer_train_dataset="project4_development_pairs",
        steer_vector_output_dir=str(output / "vectors"),
    )
    apply_config = runtime.ApplyCAAHyperParams(
        **common,
        layers=[args.layer],
        multipliers=[args.alpha],
        steer_vector_load_dir=str(vector_directory),
    )

    write_json(
        output / "run_config.json",
        {
            "purpose": purpose,
            "started_at_utc": datetime.now(timezone.utc).isoformat(),
            "arguments": vars(args),
            "generation_config": None if inspect_only else {**common, "layers": [args.layer],
                                  "response_pooling": "mean", "pair_reduction": "mean_difference",
                                  "vector_output": str(output / "vectors")},
            "application_config": {"layer": args.layer, "alpha": args.alpha,
                                   "vector_directory": str(vector_directory),
                                   "application_scope": "all positions in the mechanism check"},
            "pair_provenance": provenance,
            "split_provenance": split_provenance,
            "data_adapter": adapter_description,
        },
    )
    write_json(
        output / "pairs_used.json",
        {
            "pairs": pairs,
            "provenance": provenance,
            "source_split": "development",
            "question_format": "agent_chat_template",
        },
    )
    wrapper, tokenizer = runtime.get_model(generation_config)
    wrapper.model.eval().requires_grad_(False)
    num_layers = len(wrapper._decoder_layers())
    if cuda:
        torch.cuda.synchronize(args.device)
    model_loading_seconds = time.perf_counter() - start
    with native_agent_encoder(runtime) as adapter_metadata, torch.inference_mode():
        key = f"layer_{args.layer}"
        if inspect_only:
            vectors = {key: torch.load(vector_directory / f"{key}.pt", map_location="cpu", weights_only=True)}
            token_lengths = []
            vector_seconds = 0.0
        else:
            positive, negative = runtime.get_tokens_for_caa(pairs, tokenizer, generation_config)
            token_lengths = [
                {"positive": p["pos_tokens"].shape[1], "negative": n["neg_tokens"].shape[1],
                 "prompt": p["ques_tokens_len"]}
                for p, n in zip(positive, negative)
            ]
            del positive, negative
            vector_start = time.perf_counter()
            vectors = runtime.generate_caa_vectors(generation_config, pairs, model=wrapper)
            if cuda:
                torch.cuda.synchronize(args.device)
            vector_seconds = time.perf_counter() - vector_start
        vector = vectors[key]
        prompt = pairs[0]["question"]
        inputs = tokenizer(prompt, return_tensors="pt", add_special_tokens=False).to(args.device)
        # 该版本记录的是加向量前的块输出，所以观察下一块。
        hidden_probe_index = min(args.layer + 2, num_layers)
        probe_layer = args.layer + 1 if args.layer + 1 < num_layers else None
        runtime.reset_caa_layers(wrapper, [args.layer])
        baseline_forward = wrapper.model(**inputs, output_hidden_states=True, use_cache=False)
        off_hidden = baseline_forward.hidden_states[hidden_probe_index].detach().cpu()
        off_logits = baseline_forward.logits[:, -1, :].detach().cpu()
        off_exposed = (
            wrapper.get_last_activations(probe_layer).detach().cpu().clone()
            if probe_layer is not None
            else None
        )
        del baseline_forward
        runtime.apply_caa(apply_config, pipline=wrapper, vector=vectors)
        steered_forward = wrapper.model(**inputs, output_hidden_states=True, use_cache=False)
        on_hidden = steered_forward.hidden_states[hidden_probe_index].detach().cpu()
        on_logits = steered_forward.logits[:, -1, :].detach().cpu()
        on_exposed = (
            wrapper.get_last_activations(probe_layer).detach().cpu().clone()
            if probe_layer is not None
            else None
        )
        del steered_forward
        hidden_evidence = {
            "comparison": "identical prompt tokens; off versus official CAA on",
            "injected_layer": args.layer,
            "hf_hidden_state_index": hidden_probe_index,
            "residual_or_final_hidden_difference": tensor_difference(off_hidden, on_hidden),
            "last_token_logit_difference": tensor_difference(off_logits, on_logits),
            "wrapper_probe_layer": probe_layer,
            "wrapper_exposed_activation_difference": (
                tensor_difference(off_exposed, on_exposed) if probe_layer is not None else None
            ),
            "note": "The wrapper and Transformers 4.57 Qwen2 record pre-add block outputs. A downstream block and wrapper activation are probed; the final normalized hidden state is used when steering the final block.",
        }
        del off_hidden, on_hidden, off_logits, on_logits, off_exposed, on_exposed
        generation_settings = {
            "max_new_tokens": args.max_new_tokens,
            "do_sample": False,
            "pad_token_id": tokenizer.pad_token_id,
            "eos_token_id": tokenizer.eos_token_id,
        }
        generated = {}
        for condition in ("off", "on"):
            runtime.reset_caa_layers(wrapper, [args.layer])
            if condition == "on":
                runtime.apply_caa(apply_config, pipline=wrapper, vector=vectors)
            torch.manual_seed(args.seed)
            if cuda:
                torch.cuda.synchronize(args.device)
            generation_start = time.perf_counter()
            tokens = wrapper.model.generate(**inputs, **generation_settings)
            if cuda:
                torch.cuda.synchronize(args.device)
            elapsed = time.perf_counter() - generation_start
            new_tokens = tokens[0, inputs["input_ids"].shape[1] :]
            generated[condition] = {
                "text": tokenizer.decode(new_tokens, skip_special_tokens=True),
                "generated_tokens": new_tokens.numel(),
                "wall_seconds": elapsed,
                "token_ids": new_tokens.cpu().tolist(),
            }
        runtime.reset_caa_layers(wrapper, [args.layer])
    versions = {
        name: importlib.metadata.version(name)
        for name in ("torch", "transformers", "accelerate", "datasets", "numpy", "pandas")
    }
    result = {
        "status": "complete",
        "purpose": purpose,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "easyedit_revision": runtime.metadata["supported_revision"],
        "model_path": common["model_name_or_path"],
        "versions": versions,
        "device": args.device,
        "dtype": args.dtype,
        "pair_count": len(pairs),
        "pair_provenance": provenance,
        "pair_token_lengths": token_lengths,
        "data_adapter": adapter_metadata,
        "layer": args.layer,
        "alpha": args.alpha,
        "vector": {
            "path": str(vector_directory / f"layer_{args.layer}.pt"),
            "shape": list(vector.shape),
            "dtype": str(vector.dtype),
            "l2_norm": vector.float().norm().item(),
            "normalization": "none; original EasyEdit2 mean activation differences",
        },
        "hidden_state_evidence": hidden_evidence,
        "off_on_example": {
            "source_task_id": provenance[0]["source_task_id"],
            "question": pairs[0]["question"],
            "prompt_tokens": inputs["input_ids"].shape[1],
            "generation_settings": generation_settings,
            **generated,
        },
        "cost": {
            "wall_seconds": time.perf_counter() - start,
            "model_loading_seconds": model_loading_seconds,
            "vector_generation_seconds": vector_seconds,
            "activation_forward_calls": 0 if inspect_only else 2 * len(pairs),
            "hidden_probe_forward_calls": 2,
            "generation_calls": 2,
            "generated_tokens": sum((item["generated_tokens"] for item in generated.values())),
            "evaluator_expenditure": 0,
            "peak_cuda_allocated_bytes": (
                torch.cuda.max_memory_allocated(args.device) if cuda else None
            ),
            "peak_cuda_reserved_bytes": (
                torch.cuda.max_memory_reserved(args.device) if cuda else None
            ),
            "gpu_time_note": "Wall-clock GPU job duration; not GPU kernel busy time.",
        },
    }
    write_json(output / "mechanism_check.json", result)
    return result


def parse_args(argv=None, inspect_only=False):
    parser = argparse.ArgumentParser(description="检查已有向量的隐藏状态与输出差异。" if inspect_only else __doc__)
    parser.add_argument("--easyedit-dir", default="upstream/EasyEdit")
    parser.add_argument("--model-path", default="model_weights/Qwen2.5-7B-Instruct")
    parser.add_argument("--pairs-json")
    parser.add_argument("--split", default="configs/task_split.json", help="固定任务划分")
    parser.add_argument("--output", default="results/new_runs/steering_inspection" if inspect_only else "results/new_runs/vector_generation")
    parser.add_argument("--layer", type=int)
    parser.add_argument("--alpha", type=float)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--dtype", choices=("bfloat16", "float16", "float32"))
    parser.add_argument("--system-prompt", default="")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--max-new-tokens", type=int)
    parser.add_argument("--plan-only", action="store_true")
    if inspect_only:
        parser.add_argument("--vector-dir", "--inspect-vector-dir", dest="inspect_vector_dir")
    args = parser.parse_args(argv)
    configured = json.loads(package_path("configs/vector_generation.json").read_text(encoding="utf-8"))
    defaults = {"pairs_json": configured["pairs"], "layer": configured["layer"],
                "dtype": configured["dtype"], "seed": configured["seed"],
                "alpha": configured["alpha"], "max_new_tokens": configured["max_new_tokens"]}
    for key, value in defaults.items():
        if getattr(args, key) is None:
            setattr(args, key, value)
    args.inspect_vector_dir = (args.inspect_vector_dir or configured["vector_directory"]) if inspect_only else None
    for name in ("easyedit_dir", "model_path", "pairs_json", "split", "output", "inspect_vector_dir"):
        if getattr(args, name) is None:
            continue
        setattr(args, name, str(package_path(getattr(args, name))))
    return args


def make_plan(args):
    pairs, provenance = load_pairs(Path(args.pairs_json))
    inspect_only = args.inspect_vector_dir is not None
    vector_directory = Path(args.inspect_vector_dir) if inspect_only else Path(args.output) / "vectors/caa_vector"
    return {"operation": "inspect_existing_vector" if inspect_only else "build_vector_and_inspect",
            "arguments": vars(args), "vector_source": str(vector_directory / f"layer_{args.layer}.pt"),
            "pair_count": len(pairs), "probe_source_task_id": provenance[0]["source_task_id"],
            "vector_generation_forward_calls": 0 if inspect_only else 2 * len(pairs),
            "hidden_probe_forward_calls": 2, "off_on_generation_calls": 2,
            "steps": (["load_existing_vector"] if inspect_only else ["generate_caa_vector"])
                     + ["official_caa_off_on_hidden_probe", "off_on_greedy_generation"]}


def main(argv=None, inspect_only=False) -> None:
    args = parse_args(argv, inspect_only=inspect_only)
    if args.plan_only:
        print(json.dumps(make_plan(args), ensure_ascii=False, indent=2))
        return
    result = run(args)
    print(
        json.dumps(
            {
                "status": result["status"],
                "output": str(Path(args.output).absolute()),
                "vector": result["vector"]["path"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
