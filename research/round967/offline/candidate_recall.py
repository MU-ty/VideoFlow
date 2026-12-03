"""Run the offline VideoFlow candidate nomination benchmark on a locked CSV."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import subprocess
from statistics import median
import time


def load(path):
    projects = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            project = row["project"].strip()
            shot = row["shot"].strip()
            role = row["role"].strip()
            if not project or not shot or role not in {"anchor", "direct", "indirect", "unrelated"}:
                raise ValueError(f"Invalid project, shot or role: {row}")
            if row["reads_key"] not in {"0", "1"}:
                raise ValueError(f"{project}/{shot}: reads_key must be 0 or 1")
            clip = (path.parent / row["file"]).resolve()
            if not clip.is_file():
                raise FileNotFoundError(clip)
            rows = projects.setdefault(project, {})
            if shot in rows:
                raise ValueError(f"Duplicate {project}/{shot}")
            rows[shot] = (role, row["reads_key"] == "1", clip)
    if not projects:
        raise ValueError("Empty manifest")
    for name, shots in projects.items():
        if sum(r[0] == "anchor" for r in shots.values()) != 1 or len(shots) < 2:
            raise ValueError(f"{name}: need one anchor and at least one downstream shot")
    return projects


def clip_duration(path):
    return float(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", str(path),
    ], text=True))


def sample_frames(path, start, end):
    from io import BytesIO
    from PIL import Image

    images = []
    for fraction in (.10, .35, .60, .85):
        png = subprocess.check_output([
            "ffmpeg", "-v", "error", "-ss", str(start + (end - start) * fraction), "-i", str(path),
            "-map", "0:v:0", "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png",
            "-threads", "1", "pipe:1",
        ])
        with Image.open(BytesIO(png)) as image:
            images.append(image.convert("RGB"))
    return images


def features(path, model, processor, device, *, span=None):
    import torch
    from torch.nn.functional import normalize

    start, end = span if span is not None else (0.0, clip_duration(path))
    batch = processor(images=sample_frames(path, start, end), return_tensors="pt").to(device)
    with torch.inference_mode():
        embeddings = model(**batch).last_hidden_state[:, 0, :].float()
        vector = normalize(normalize(embeddings, dim=-1).mean(dim=0), dim=0).cpu()
        return vector


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--model", default="facebook/dinov2-small")
    parser.add_argument("--revision", help="Pinned Hugging Face revision for a remote model")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--top-k", type=int, default=2)
    parser.add_argument("--metadata-only", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.top_k < 1:
        parser.error("--top-k must be positive")
    projects = load(args.manifest)
    if args.output.exists():
        parser.error("Output already exists")
    model_id = None
    if not args.metadata_only:
        from transformers import AutoImageProcessor, AutoModel
        if not args.revision and not Path(args.model).is_dir():
            parser.error("Use --revision for a remote model, or --model with a local snapshot")
        processor = AutoImageProcessor.from_pretrained(args.model, revision=args.revision)
        model = AutoModel.from_pretrained(args.model, revision=args.revision).to(args.device).eval()
        model_id = model.config._commit_hash or args.revision or Path(args.model).name

    rows = []
    for project, shots in sorted(projects.items()):
        anchor = next(shot for shot, row in shots.items() if row[0] == "anchor")
        downstream = sorted(set(shots) - {anchor})
        truth = {shot for shot in downstream if shots[shot][0] == "direct"}
        start = time.perf_counter()
        metadata = [shot for shot in downstream if shots[shot][1]]
        arms = [("metadata", metadata, time.perf_counter() - start),
                ("all_downstream", downstream, 0.0)]
        ranking = []
        if not args.metadata_only:
            start = time.perf_counter()
            anchor_vector = features(shots[anchor][2], model, processor, args.device)
            for shot in downstream:
                vector = features(shots[shot][2], model, processor, args.device)
                ranking.append((shot, float(anchor_vector.dot(vector))))
            ranking.sort(key=lambda row: (-row[1], row[0]))
            elapsed = time.perf_counter() - start
            for name, k in ((f"dino_top{args.top_k}", args.top_k),
                            ("dino_metadata_budget", len(metadata))):
                arms.append((name, [shot for shot, score in ranking[:k]], elapsed))
        for method, ids, elapsed in arms:
            selected = set(ids)
            rows.append(dict(project=project, method=method, selected=ids, truth=sorted(truth),
                             missed=sorted(truth-selected), extra=sorted(selected-truth),
                             nomination_vlm_calls=0, candidates_for_verification=len(ids),
                             nomination_s=elapsed if method != "all_downstream" else None,
                             dino_ranking=ranking if method.startswith("dino") else None))
    aggregate = {}
    for method in sorted({r["method"] for r in rows}):
        items = [r for r in rows if r["method"] == method]
        truth = sum(len(r["truth"]) for r in items)
        hits = truth - sum(len(r["missed"]) for r in items)
        times = [r["nomination_s"] for r in items if r["nomination_s"] is not None]
        aggregate[method] = dict(projects=len(items), hits=hits, direct_total=truth,
                                 recall=hits / truth if truth else None,
                                 extra=sum(len(r["extra"]) for r in items),
                                 candidates=sum(r["candidates_for_verification"] for r in items),
                                 nomination_vlm_calls=0, median_nomination_s=median(times) if times else None)
    digests = {p: {s: hashlib.sha256(item[2].read_bytes()).hexdigest() for s, item in shots.items()}
               for p, shots in projects.items()}
    result = dict(manifest_sha256=hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
                  clip_sha256=digests, device=args.device, model=args.model if model_id else None,
                  model_revision=model_id, aggregate=aggregate, per_project=rows)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(json.dumps(aggregate, indent=2))


if __name__ == "__main__":
    main()
