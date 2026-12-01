"""Fixed image-to-JSON inference. No tools, conversation, or agent loop."""
import contextlib
import json
import math
import sys
import time

MODEL = "Qwen/Qwen3-VL-4B-Instruct"
REVISION = "ebb281ec70b05090aa6165b016eac8ec08e71b17"
PROMPT = """Inspect the main animal in this underwater crop and suggest a short differential identification for a biologist to review. A differential is a list of plausible alternatives, not a confirmed identification. No location is known. The image can also contain no fish.
Return only JSON with keys:
"fish_visible": true, false, or null;
"visible_features": up to 4 short descriptions of features actually seen;
"candidate_species": up to 3 objects, each with "scientific_name", "common_name", "supporting_feature", and "feature_needed_to_distinguish";
"broader_group": a plausible family/group if species is unresolved, otherwise null;
"uncertainties": a short list.
Use an empty candidate list when no fish is visible or you cannot suggest meaningful alternatives. Do not invent numerical probabilities. Keep the whole answer concise."""


def emit(event):
    print(json.dumps(event, allow_nan=False), flush=True)


class Estimator:
    def __init__(self):
        import torch
        from transformers import AutoProcessor, Qwen3VLForConditionalGeneration

        torch.set_num_threads(8)
        self.torch = torch
        self.processor = AutoProcessor.from_pretrained(MODEL, revision=REVISION, local_files_only=True)
        self.processor.image_processor.size = {"shortest_edge": 128 * 128, "longest_edge": 448 * 448}
        self.model = Qwen3VLForConditionalGeneration.from_pretrained(
            MODEL, revision=REVISION, local_files_only=True,
            dtype=torch.bfloat16, attn_implementation="sdpa",
        ).to("cuda").eval()

    def estimate(self, job):
        from PIL import Image

        with Image.open(job["frame_path"]) as source:
            if source.width * source.height > job["max_pixels"]:
                raise ValueError("Frame exceeds the image limit.")
            x1, y1, x2, y2 = job["box_xyxy"]
            if not all(math.isfinite(x) for x in [x1, y1, x2, y2]) or x2 <= x1 or y2 <= y1:
                raise ValueError("Invalid proposal crop.")
            dx, dy = (x2 - x1) * 0.08, (y2 - y1) * 0.08
            box = [max(0, math.floor(x1 - dx)), max(0, math.floor(y1 - dy)),
                   min(source.width, math.ceil(x2 + dx)), min(source.height, math.ceil(y2 + dy))]
            if box[2] <= box[0] or box[3] <= box[1]:
                raise ValueError("The proposal is outside the saved frame.")
            crop = source.crop(box).convert("RGB")
        messages = [{"role": "user", "content": [
            {"type": "image", "image": crop}, {"type": "text", "text": PROMPT},
        ]}]
        torch = self.torch
        torch.cuda.synchronize()
        started = time.monotonic()
        with torch.inference_mode():
            inputs = self.processor.apply_chat_template(
                messages, tokenize=True, add_generation_prompt=True,
                return_dict=True, return_tensors="pt",
            ).to("cuda")
            ids = self.model.generate(**inputs, max_new_tokens=384, do_sample=False)
            raw = self.processor.decode(ids[0, inputs["input_ids"].shape[1]:], skip_special_tokens=True)
        torch.cuda.synchronize()
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0].strip()
        return {
            "observation": json.loads(cleaned), "raw_model_output": raw,
            "model": MODEL, "model_revision": REVISION, "crop_box_xyxy": box,
            "processing_seconds": time.monotonic() - started,
        }


def main():
    estimator = None
    emit({"type": "ready"})
    for line in sys.stdin:
        job = None
        try:
            job = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                if estimator is None:
                    estimator = Estimator()
                result = estimator.estimate(job)
            emit({"type": "result", "id": job["id"], "result": result})
        except Exception:
            import traceback
            traceback.print_exc(file=sys.stderr)
            emit({"type": "error", "id": job.get("id") if isinstance(job, dict) else None,
                  "error": "The experimental estimate failed or returned incomplete JSON."})
            return


if __name__ == "__main__":
    import ctypes
    import os
    import signal
    parent = os.getppid()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Unable to bind worker lifetime to the API")
    if parent == 1 or os.getppid() != parent:
        sys.exit(1)
    main()
