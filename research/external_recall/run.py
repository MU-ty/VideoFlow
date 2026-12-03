"""Nominate and score downstream shot candidates on independently sourced videos."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "round967" / "offline"))
from candidate_recall import clip_duration, features


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def scan(args):
    """Generate draft shot boundaries from FFmpeg's scene scores."""
    duration = clip_duration(args.video)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid video duration")
    proc = subprocess.run([
        "ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info", "-i", str(args.video),
        "-map", "0:v:0", "-an", "-vf",
        f"setpts=PTS-STARTPTS,select='gt(scene,{args.threshold})',showinfo",
        "-f", "null", "-",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-4000:])
    cuts = [0.0]
    for match in re.finditer(r"pts_time:([-+\d.eE]+)", proc.stderr):
        timestamp = float(match.group(1))
        if cuts[-1] + args.min_shot_s <= timestamp <= duration - args.min_shot_s:
            cuts.append(timestamp)
    cuts.append(duration)
    shots = [
        {"id": f"S{index}", "start_s": start, "end_s": end}
        for index, (start, end) in enumerate(zip(cuts, cuts[1:]), 1)
    ]
    write_json(args.output, shots)
    print(f"Detected {len(shots)} draft shots")


def load_inventory(path, split):
    manifest = json.loads(path.read_bytes())
    if manifest["schema"] != 1:
        raise ValueError("Expected inventory schema 1")
    videos = manifest["videos"]
    seen_ids, seen_sources, seen_digests, seen_edits = set(), set(), set(), set()
    selected = []
    for video in videos:
        video_id, source = video["video_id"], video["source_id"]
        if not all((video_id, source, video["source_group"], video["source_url"], video["rights"])):
            raise ValueError("Every video needs an ID, source ID, group, URL and rights note")
        if video_id in seen_ids or source in seen_sources:
            raise ValueError(f"Duplicate video or original source: {video_id}/{source}")
        if video["split"] not in {"dev", "eval"}:
            raise ValueError(f"{video_id}: split must be dev or eval")
        seen_ids.add(video_id)
        seen_sources.add(source)
        for edit in video["edits"]:
            edit_id = edit["edit_id"]
            if not edit_id or edit_id in seen_edits:
                raise ValueError(f"Empty or duplicate edit ID: {edit_id}")
            seen_edits.add(edit_id)
        if video["split"] != split:
            continue
        media = (path.parent / video["file"]).resolve()
        digest = sha256(media)
        if digest in seen_digests:
            raise ValueError(f"{video_id}: duplicate video bytes")
        seen_digests.add(digest)
        duration = clip_duration(media)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"{video_id}: invalid video duration")
        shots = {}
        previous_end = 0.0
        for shot in video["shots"]:
            shot_id = shot["id"]
            start, end = shot["start_s"], shot["end_s"]
            if not shot_id or shot_id in shots or not (previous_end <= start < end <= duration):
                raise ValueError(f"{video_id}/{shot_id}: invalid, unordered or overlapping shot")
            shots[shot_id] = shot
            previous_end = end
        if len(shots) < 2 or not video["edits"]:
            raise ValueError(f"{video_id}: need at least two shots and one edit")
        ordered = list(shots)
        for edit in video["edits"]:
            if edit["anchor"] not in ordered[:-1] or not edit["key"]:
                raise ValueError(f"{edit['edit_id']}: invalid anchor or empty edit key")
        selected.append((video, shots, media, digest))
    if not selected:
        raise ValueError(f"No videos in split {split}")
    metadata_coverage = [("reads" in shot) for _, shots, _, _ in selected for shot in shots.values()]
    if any(metadata_coverage) and not all(metadata_coverage):
        raise ValueError("Provide reads on every shot in the split or omit it on every shot")
    for _, shots, _, _ in selected:
        for shot in shots.values():
            if "reads" in shot and (
                not isinstance(shot["reads"], list)
                or any(not isinstance(key, str) or not key for key in shot["reads"])
            ):
                raise ValueError(f"{shot['id']}: reads must be a list of nonempty attribute keys")
    return selected


def nominate(args):
    inventory_digest = sha256(args.inventory)
    videos = load_inventory(args.inventory, args.split)
    if sha256(args.inventory) != inventory_digest:
        raise ValueError("Inventory changed while reading")
    model_info = None
    if not args.metadata_only:
        from transformers import AutoImageProcessor, AutoModel

        local = Path(args.model).is_dir()
        if not local and not args.revision:
            raise ValueError("Use a local model snapshot or supply --revision")
        model = AutoModel.from_pretrained(args.model, revision=args.revision).to(args.device).eval()
        processor = AutoImageProcessor.from_pretrained(args.model, revision=args.revision)
        model_info = {
            "model": args.model, "device": args.device,
            "revision": getattr(model.config, "_commit_hash", None) or args.revision
            or Path(args.model).resolve().name,
        }

    result = {"schema": 1, "split": args.split, "inventory_sha256": inventory_digest,
              "model": model_info, "videos": [], "edits": []}
    for video, shots, media, digest in videos:
        print(f"Processing {video['video_id']} ({len(shots)} shots)", flush=True)
        timing_start = perf_counter()
        ordered = list(shots)
        required = ordered[min(ordered.index(edit["anchor"]) for edit in video["edits"]):]
        vectors = {}
        if model_info:
            for shot_id in required:
                shot = shots[shot_id]
                vectors[shot_id] = features(
                    media, model, processor, args.device, span=(shot["start_s"], shot["end_s"]),
                )
        result["videos"].append({
            "video_id": video["video_id"], "source_id": video["source_id"],
            "source_group": video["source_group"], "source_url": video["source_url"],
            "rights": video["rights"], "media_sha256": digest, "shots": len(shots),
            "encode_s": perf_counter() - timing_start if model_info else None,
        })
        for edit in video["edits"]:
            anchor = edit["anchor"]
            pool = ordered[ordered.index(anchor) + 1:]
            methods = {"all_downstream": pool}
            metadata_s = None
            if "reads" in shots[anchor]:
                start = perf_counter()
                methods["metadata"] = [shot for shot in pool if edit["key"] in shots[shot]["reads"]]
                metadata_s = perf_counter() - start
            for k in args.top_k:
                methods[f"temporal_top{k}"] = pool[:k]
            ranking, rank_s = [], None
            if model_info:
                start = perf_counter()
                ranking = sorted(
                    ((shot, float(vectors[anchor].dot(vectors[shot]))) for shot in pool),
                    key=lambda item: -item[1],
                )
                rank_s = perf_counter() - start
                for k in args.top_k:
                    methods[f"dino_top{k}"] = [shot for shot, _ in ranking[:k]]
                if "metadata" in methods:
                    k = len(methods["metadata"])
                    methods["dino_metadata_budget"] = [shot for shot, _ in ranking[:k]]
            result["edits"].append({
                "edit_id": edit["edit_id"], "video_id": video["video_id"], "anchor": anchor,
                "pool": pool, "methods": methods, "dino_ranking": ranking,
                "rank_s": rank_s, "metadata_s": metadata_s,
            })
    write_json(args.output, result)


def summarize(rows):
    direct = sum(row["direct_total"] for row in rows)
    hits = sum(row["hits"] for row in rows)
    return {
        "videos": len({row["video_id"] for row in rows}),
        "edits": len(rows), "positive_edits": sum(row["direct_total"] > 0 for row in rows),
        "pool_shots": sum(row["pool_size"] for row in rows),
        "direct_total": direct, "hits": hits, "recall": hits / direct if direct else None,
        "extra": sum(row["extra_count"] for row in rows),
        "proposed": sum(len(row["selected"]) for row in rows),
        "exact_edits": sum(not row["missed"] and not row["extra_count"] for row in rows),
    }


def score(args):
    predictions = json.loads(args.predictions.read_bytes())
    truth = json.loads(args.truth.read_bytes())
    if predictions["schema"] != 1 or truth["schema"] != 1:
        raise ValueError("Expected predictions and truth schema 1")
    if truth["inventory_sha256"] != predictions["inventory_sha256"]:
        raise ValueError("Truth and predictions refer to different inventories")
    expected = {edit["edit_id"] for edit in predictions["edits"]}
    groups = {video["video_id"]: video["source_group"] for video in predictions["videos"]}
    if expected != set(truth["direct"]):
        raise ValueError("Truth must cover exactly the predicted edits, including negative edits")
    rows = []
    for edit in predictions["edits"]:
        edit_id = edit["edit_id"]
        labels = truth["direct"][edit_id]
        if not isinstance(labels, list) or len(labels) != len(set(labels)):
            raise ValueError(f"{edit_id}: expected a list of unique direct shot IDs")
        direct = set(labels)
        if not direct <= set(edit["pool"]):
            raise ValueError(f"{edit_id}: direct truth outside downstream pool")
        for method, selected in edit["methods"].items():
            chosen = set(selected)
            extra = chosen - direct
            rows.append({
                "edit_id": edit_id, "video_id": edit["video_id"], "method": method,
                "pool_size": len(edit["pool"]), "selected": selected,
                "direct_total": len(direct), "hits": len(direct & chosen),
                "missed": sorted(direct - chosen), "extra": sorted(extra), "extra_count": len(extra),
            })
    aggregate, by_source = {}, {}
    for method in sorted({row["method"] for row in rows}):
        items = [row for row in rows if row["method"] == method]
        aggregate[method] = summarize(items)
        by_source[method] = {
            group: summarize([row for row in items if groups[row["video_id"]] == group])
            for group in sorted(set(groups.values()))
        }
    runtime = {}
    for field, records in (("encode_s", predictions["videos"]), ("rank_s", predictions["edits"]),
                           ("metadata_s", predictions["edits"])):
        times = [record[field] for record in records if record[field] is not None]
        runtime[field] = {"median": median(times), "total": sum(times)} if times else None
    result = {
        "split": predictions["split"], "inventory_sha256": predictions["inventory_sha256"],
        "truth_sha256": sha256(args.truth), "predictions_sha256": sha256(args.predictions),
        "model": predictions["model"], "nomination_vlm_calls": 0, "runtime": runtime,
        "aggregate": aggregate, "by_source_group": by_source, "per_edit": rows,
    }
    write_json(args.output, result)
    print(json.dumps(aggregate, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scanning = commands.add_parser("scan")
    scanning.add_argument("video", type=Path)
    scanning.add_argument("--threshold", type=float, default=0.35)
    scanning.add_argument("--min-shot-s", type=float, default=0.5)
    scanning.add_argument("--output", type=Path, required=True)
    nomination = commands.add_parser("nominate")
    nomination.add_argument("inventory", type=Path)
    nomination.add_argument("--split", choices=("dev", "eval"), required=True)
    nomination.add_argument("--top-k", type=int, nargs="+", default=[1, 2, 4])
    nomination.add_argument("--metadata-only", action="store_true",
                            help="Preflight the inventory and score non-visual baselines only")
    nomination.add_argument("--model", default="facebook/dinov2-small")
    nomination.add_argument("--revision")
    nomination.add_argument("--device", default="cpu")
    nomination.add_argument("--output", type=Path, required=True)
    scoring = commands.add_parser("score")
    scoring.add_argument("predictions", type=Path)
    scoring.add_argument("truth", type=Path)
    scoring.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"Output already exists: {args.output}")
    if args.command == "scan":
        if not (0 < args.threshold < 1 and 0 < args.min_shot_s < math.inf):
            parser.error("Expected 0 < --threshold < 1 and positive finite --min-shot-s")
        scan(args)
    elif args.command == "nominate":
        if min(args.top_k) <= 0 or len(set(args.top_k)) != len(args.top_k):
            parser.error("--top-k must contain unique positive integers")
        nominate(args)
    else:
        score(args)


if __name__ == "__main__":
    main()
