"""Modelled from https://github.com/QwenLM/Qwen3-VL/blob/main/cookbooks/video_understanding.ipynb"""

from __future__ import annotations

from pathlib import Path


def output_was_truncated(token_ids: list[int], budget: int, eos_token_id) -> bool:
    eos_ids = eos_token_id if isinstance(eos_token_id, (list, tuple)) else [eos_token_id]
    return bool(token_ids) and len(token_ids) >= budget and token_ids[-1] not in eos_ids


class Qwen:
    """Native timestamped video input; speech must be supplied by the runner as text."""

    def __init__(self, model_id: str, gpu: int, seed: int, max_tokens: int):
        self.model_id, self.gpu, self.seed, self.max_tokens = model_id, gpu, seed, max_tokens
        self.model = None

    def load(self):
        if self.model is not None:
            return
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor
        torch.cuda.set_device(self.gpu)
        torch.manual_seed(self.seed)
        self.model = AutoModelForImageTextToText.from_pretrained(
            self.model_id, torch_dtype="auto", device_map={"": f"cuda:{self.gpu}"}, attn_implementation="sdpa")
        self.model.eval()
        self.processor = AutoProcessor.from_pretrained(self.model_id)

    def generate(self, video: Path, prompt: str, frames: int) -> tuple[str, bool]:
        self.load()
        import av
        import torch
        from qwen_vl_utils import process_vision_info
        with av.open(str(video)) as container:
            stream = container.streams.video[0]
            duration = float(stream.duration * stream.time_base) if stream.duration else float(container.duration / av.time_base)
        messages = [{"role": "user", "content": [
            {"type": "video", "video": str(video), "fps": frames / duration,
             "min_frames": 2, "max_frames": frames,
             "min_pixels": 4 * 32 * 32, "max_pixels": 256 * 32 * 32},
            {"type": "text", "text": prompt}]}]
        text = self.processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        images, videos, kwargs = process_vision_info(
            messages, image_patch_size=16, return_video_kwargs=True, return_video_metadata=True)
        tensors, metadata = zip(*videos)
        inputs = self.processor(text=[text], images=images, videos=list(tensors), video_metadata=list(metadata),
                                return_tensors="pt", do_resize=False, **kwargs).to(self.model.device)
        with torch.inference_mode():
            generated = self.model.generate(**inputs, max_new_tokens=self.max_tokens, do_sample=False)
        generated = generated[:, inputs.input_ids.shape[1]:]
        response = self.processor.batch_decode(generated, skip_special_tokens=True,
                                               clean_up_tokenization_spaces=False)[0]
        eos = getattr(self.model.generation_config, "eos_token_id", None)
        if eos is None:
            eos = self.processor.tokenizer.eos_token_id
        return response, output_was_truncated(generated[0].tolist(), self.max_tokens, eos)
