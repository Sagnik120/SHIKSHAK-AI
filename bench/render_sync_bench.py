"""B4 "before": how long a learner waited when the render ran inside the request.

    python bench/render_sync_bench.py --runs 5            # offline TTS (default, no network)
    python bench/render_sync_bench.py --runs 5 --tts resilient   # edge-tts (free, needs internet)

Runs the full TTS -> visuals -> avatar -> FFmpeg pipeline synchronously, the
way a request handler without a queue would, and prints the median. Compare
with the k6 B4 p95 for `POST /renders` (202 in milliseconds).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--tts", default="fallback", choices=["fallback", "resilient", "edge-tts"])
    args = ap.parse_args()

    from modules.avatar_voice.src.models import TeachingSegment, VisualSpec
    from modules.avatar_voice.src.service import AvatarVoiceService
    from modules.avatar_voice.src.tts.factory import TTSFactory

    out = tempfile.mkdtemp(prefix="render_bench_")
    svc = AvatarVoiceService(tts_adapter=TTSFactory.get_adapter(args.tts, output_dir=out), output_dir=out,
                             max_workers=1)
    segment = TeachingSegment(
        node_id="bench",
        script_text=("Gradient descent updates every weight a small step against the gradient of the loss. "
                     "The learning rate decides how big that step is, and too large a step overshoots."),
        language="en",
        visual_spec=VisualSpec(type="equation", content=r"\theta \leftarrow \theta - \eta \nabla_\theta L"),
    )
    svc.render_segment_sync(segment)  # warm-up: fonts, ffmpeg binary, model load
    times = []
    for i in range(args.runs):
        t0 = time.perf_counter()
        svc.render_segment_sync(segment)
        times.append(time.perf_counter() - t0)
        print(f"  run {i + 1}: {times[-1]:.2f} s")
    result = {"experiment": "B4-before", "tts": args.tts, "runs": args.runs,
              "median_s": round(statistics.median(times), 2), "max_s": round(max(times), 2)}
    print(json.dumps(result, indent=2))
    dest = ROOT / "bench" / "results"
    dest.mkdir(exist_ok=True)
    (dest / "B4_sync_render.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
