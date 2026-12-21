"""Seconds per image for the incident description model, on the CPU.

Sends each image to the local Ollama server with num_gpu=0 (processor only, as on a
mini PC without a graphics card) and prints the time, the raw answer and what Vigilo
keeps after clean_description().

Usage, from backend/ with the venv active and Ollama running with the model pulled:
    python scripts/bench_describe.py --model gemma3:4b photo1.jpg photo2.jpg

Each photo is asked about once: a repeated question is answered from Ollama's cache.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.describe import DEFAULT_MODEL, DEFAULT_OLLAMA_URL, OllamaDescriber, clean_description  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("images", nargs="+", type=Path)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--gpu", action="store_true", help="let Ollama use a graphics card if it has one")
    args = parser.parse_args()

    describer = OllamaDescriber(args.model, args.url, cpu_only=not args.gpu)
    # Load the model outside the timing, on an image that is not measured: Ollama caches a
    # prompt it has just seen, so asking twice about the same photo answers in about a second.
    describer.describe(cv2.imencode(".jpg", np.full((480, 640, 3), 90, np.uint8))[1].tobytes())

    times: list[float] = []
    for image in args.images:
        jpeg = image.read_bytes()
        start = time.perf_counter()
        answer = describer.describe(jpeg)
        took = time.perf_counter() - start
        times.append(took)
        print(f"{image.name}: {took:.1f} s")
        print(f"  raw:  {answer.strip()!r}")
        print(f"  kept: {clean_description(answer)!r}")
    print(
        f"{args.model}, {'GPU allowed' if args.gpu else 'CPU only'}: median {statistics.median(times):.1f} s per image, "
        f"min {min(times):.1f} s, max {max(times):.1f} s, {len(times)} images"
    )


if __name__ == "__main__":
    main()
