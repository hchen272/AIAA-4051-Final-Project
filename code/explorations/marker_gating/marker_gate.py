"""模型自然输出工具开标记后，才开启现有 CAA。"""

import torch
from transformers import StoppingCriteria, StoppingCriteriaList


class ToolCallMarker(StoppingCriteria):
    def __init__(self, tokenizer, prompt_length):
        self.tokenizer = tokenizer
        self.prompt_length = prompt_length
        self.found = False

    def __call__(self, input_ids, scores, **kwargs):
        # 只检查本轮新输出，提示里的标签不触发
        text = self.tokenizer.decode(
            input_ids[0, self.prompt_length:].tolist(),
            skip_special_tokens=False, clean_up_tokenization_spaces=False,
        )
        self.found = "<tool_call>" in text
        return torch.full((input_ids.shape[0],), self.found, device=input_ids.device, dtype=torch.bool)


class MarkerGatedModel:
    def __init__(self, wrapper, tokenizer, runtime, application, vector, layer=14):
        self.wrapper = wrapper
        self.model = wrapper.model
        self.tokenizer = tokenizer
        self.runtime = runtime
        self.application = application
        self.vector = vector
        self.layer = layer
        self.last_metadata = {}

    @property
    def generation_config(self):
        return self.model.generation_config

    def generate(self, **kwargs):
        self.runtime.reset_caa_layers(self.wrapper, [self.layer])
        prompt_length = kwargs["input_ids"].shape[1]
        assert kwargs["input_ids"].shape[0] == 1
        budget = kwargs["max_new_tokens"]
        original_criteria = list(kwargs.pop("stopping_criteria", None) or [])
        marker = ToolCallMarker(self.tokenizer, prompt_length)
        self.last_metadata = {
            "triggered": False, "marker_seen": False, "generation_chunks": 1,
            "first_chunk_generated_tokens": 0, "second_chunk_generated_tokens": 0,
            "max_new_tokens_total": budget, "status": "running",
            "policy": "off until a new assistant opening tool marker; then on through EOS",
        }
        first_kwargs = {**kwargs, "return_dict_in_generate": True, "use_cache": True,
                        "stopping_criteria": StoppingCriteriaList([*original_criteria, marker])}
        try:
            first = self.model.generate(**first_kwargs)
            first_length = first.sequences.shape[1]
            generated = first_length - prompt_length
            remaining = budget - generated
            self.last_metadata.update(marker_seen=marker.found, first_chunk_generated_tokens=generated)
            eos = kwargs.get("eos_token_id", self.generation_config.eos_token_id)
            eos_ids = [eos] if isinstance(eos, int) else list(eos or [])
            ended = int(first.sequences[0, -1]) in eos_ids
            if not marker.found or remaining <= 0 or ended:
                self.last_metadata.update(status="complete", generated_tokens=generated,
                                          stop_reason="no_marker" if not marker.found else "budget_or_eos")
                return first.sequences

            cache = first.past_key_values
            cached = int(cache.get_seq_length())
            # 最后一个已生成 token 尚未计算，它预测后续 JSON
            assert cached == first_length - 1, (cached, first_length)
            self.last_metadata.update(
                cache_length_at_trigger=cached, sequence_length_at_trigger=first_length,
                uncached_tokens_at_trigger=first_length - cached,
                steering_first_processed_position=cached, prefix_replayed=False,
            )
            self.runtime.apply_caa(
                self.application, pipline=self.wrapper,
                vector={f"layer_{self.layer}": self.vector},
            )
            second_kwargs = {**kwargs, "input_ids": first.sequences,
                             "past_key_values": cache, "max_new_tokens": remaining,
                             "return_dict_in_generate": True, "use_cache": True}
            # 第二段重建位置和长度，沿用第一段缓存
            second_kwargs.pop("cache_position", None)
            second_kwargs.pop("position_ids", None)
            old_mask = kwargs.get("attention_mask")
            if old_mask is not None:
                extra = old_mask.new_ones((1, generated))
                second_kwargs["attention_mask"] = torch.cat([old_mask, extra], dim=1)
            if original_criteria:
                second_kwargs["stopping_criteria"] = StoppingCriteriaList(original_criteria)
            self.last_metadata.update(triggered=True, generation_chunks=2)
            second = self.model.generate(**second_kwargs)
            added = second.sequences.shape[1] - first_length
            self.last_metadata.update(status="complete", second_chunk_generated_tokens=added,
                                      generated_tokens=generated + added, stop_reason="continuation_finished")
            return second.sequences
        finally:
            self.runtime.reset_caa_layers(self.wrapper, [self.layer])


def marker_self_test():
    class CharacterTokenizer:
        def decode(self, values, **kwargs):
            return "".join(chr(x) for x in values)

    prompt = "prompt includes <tool_call> but is not an assistant action: "
    marker = ToolCallMarker(CharacterTokenizer(), len(prompt))
    for suffix, expected in [("", False), ("<tool_", False), ("<tool_call>", True)]:
        tokens = torch.tensor([[ord(x) for x in prompt + suffix]], device="cpu")
        assert marker(tokens, None).item() == expected
    print("CPU marker test passed: prompt ignored, partial marker ignored, new full marker detected.")
