"""Standalone SAM 3 JSONL worker, executed with the inference environment.

Only JSON events go to stdout. GPU dependencies stay outside the web environment.
"""

import contextlib
import json
import math
import sys
import time

MODEL = "facebook/sam3"
REVISION = "3c879f39826c281e95690f02c7821c4de09afae7"
FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,ogg,flv,asf,h264,hevc,m4v,mjpeg"


def emit(event):
    print(json.dumps(event, allow_nan=False), flush=True)


class Scanner:
    def __init__(self):
        import torch
        from transformers import Sam3Model, Sam3Processor

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is unavailable in the inference environment.")
        torch.set_num_threads(2)
        self.torch = torch
        self.processor = Sam3Processor.from_pretrained(MODEL, revision=REVISION, local_files_only=True)
        self.model = Sam3Model.from_pretrained(
            MODEL, revision=REVISION, dtype=torch.bfloat16, local_files_only=True,
        ).to("cuda").eval()
        self.prompt_features = {}

    def detect(self, image, prompts):
        from transformers.modeling_outputs import BaseModelOutputWithPooling

        torch = self.torch
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
            pixels = self.processor(images=[image], return_tensors="pt").to("cuda")
            vision = self.model.get_vision_features(pixel_values=pixels.pixel_values)
            objects = []
            for prompt in prompts:
                if prompt not in self.prompt_features:
                    words = self.processor(text=prompt, return_tensors="pt").to("cuda")
                    features = self.model.get_text_features(**words).pooler_output
                    self.prompt_features[prompt] = (features, words.attention_mask)
                features, attention_mask = self.prompt_features[prompt]
                output = self.model(
                    vision_embeds=vision,
                    text_embeds=BaseModelOutputWithPooling(pooler_output=features),
                    attention_mask=attention_mask,
                )
                scores = output.pred_logits.sigmoid()
                if output.presence_logits is not None:
                    scores = scores * output.presence_logits.sigmoid()
                keep = scores[0] > 0.5
                values = scores[0][keep].float().cpu().tolist()
                boxes = output.pred_boxes[0][keep].float().cpu().tolist()
                for score, box in zip(values, boxes):
                    # SAM 3 image output uses normalized xyxy coordinates.
                    scaled = [box[0] * image.width, box[1] * image.height,
                              box[2] * image.width, box[3] * image.height]
                    if not all(math.isfinite(value) for value in [score, *scaled]):
                        raise RuntimeError("Non-finite model output.")
                    objects.append({"prompt": prompt, "score": score, "box_xyxy": scaled})
            return objects


def scan(job, scanner):
    import av

    count = int(job["max_frames"])
    start, end = float(job["start_seconds"]), float(job["end_seconds"])
    prompts = job["prompts"]
    if not 1 <= count <= 300 or not 0 <= start < end or not math.isfinite(end):
        raise ValueError("Invalid analysis bounds.")
    if prompts != ["fish", "octopus"]:
        raise ValueError("This foundation worker only supports the configured scan preset.")
    interval = (end - start) / count
    samples = []
    started = time.monotonic()
    with av.open(job["video_path"], options={
        "protocol_whitelist": "file", "format_whitelist": FORMATS, "enable_drefs": "0",
    }) as container:
        if not container.streams.video:
            raise ValueError("Missing video stream.")
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 2
        origin = float((stream.start_time or 0) * stream.time_base)
        width, height = stream.width, stream.height
        if width <= 0 or height <= 0 or width * height > job["max_pixels"]:
            raise ValueError("Video resolution exceeds the supported limit.")
        for frame in container.decode(stream):
            if frame.time is None:
                raise ValueError("A frame is missing its presentation timestamp.")
            timestamp = float(frame.time) - origin
            if timestamp >= end:
                break
            if timestamp + 1e-6 < start + len(samples) * interval:
                continue
            if frame.width != width or frame.height != height:
                raise ValueError("Videos that change resolution are not supported.")
            image = frame.to_image()
            with contextlib.redirect_stdout(sys.stderr):
                objects = scanner.detect(image, prompts)
            samples.append({"timestamp_s": max(0.0, timestamp), "objects": objects})
            emit({
                "type": "progress", "id": job["id"], "phase": "Scanning video",
                "completed": len(samples), "total": count,
            })
            if len(samples) >= count:
                break
    if not samples:
        raise ValueError("No readable frames in the analysis interval.")
    return {
        "model": MODEL, "model_revision": REVISION,
        "video": {"width": width, "height": height, "duration_seconds": end},
        "samples": samples, "sampling_interval_seconds": interval,
        "processing_seconds": time.monotonic() - started,
    }


def main():
    scanner = None
    emit({"type": "ready"})
    for line in sys.stdin:
        job = None
        try:
            job = json.loads(line)
            if scanner is None:
                emit({"type": "progress", "id": job["id"], "phase": "Loading SAM 3",
                      "completed": 0, "total": job["max_frames"]})
                with contextlib.redirect_stdout(sys.stderr):
                    scanner = Scanner()
            result = scan(job, scanner)
            emit({"type": "result", "id": job["id"], "result": result})
        except Exception as exc:
            import traceback
            traceback.print_exc(file=sys.stderr)
            emit({"type": "error", "id": job.get("id") if isinstance(job, dict) else None,
                  "error": str(exc)[:500]})
            # Start clean after model/decoder failures.
            return


if __name__ == "__main__":
    # Linux: an abruptly killed API process must not leave a GPU worker behind.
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
