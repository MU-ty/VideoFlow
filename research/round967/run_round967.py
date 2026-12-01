"""Run the frozen Round 967 source and live paired edit phases."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "engine"
sys.path[:0] = [str(ROOT / "runner"), str(ENGINE)]

import run_marker_holdout as holdout
import run_online as engine

# Same three challenges as Round 941, with six unused rendering seeds.
holdout.SPECS = tuple(
    (group, seed, host, part, decal)
    for (group, _, host, part, decal), seed in zip(holdout.SPECS, (96701, 96711, 96721))
)


def preflight(server, ollama):
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} is required on PATH")
    encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                              check=True, capture_output=True, text=True).stdout
    if "libx264" not in encoders:
        raise RuntimeError("FFmpeg must expose the libx264 encoder")
    api = engine.live_setup(ENGINE / "runtime")
    backend = api["ComfyUI"](server)
    api["check_backend"](backend)
    verifier = engine.load_json(ENGINE / "verifier_protocol.json")
    identity = holdout.pair.model_info(ollama, verifier["model"])
    if identity["digest"].removeprefix("sha256:") != verifier["model_digest"]:
        raise RuntimeError(f"Unexpected Ollama model digest for {verifier['model']}: {identity['digest']}")
    return {"h3": backend.environment(), "ollama": identity}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("check", "plan", "source", "edit"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-run", type=Path)
    parser.add_argument("--screen", type=Path)
    parser.add_argument("--server", default="http://127.0.0.1:8188")
    parser.add_argument("--ollama", default="http://127.0.0.1:11434")
    parser.add_argument("--timeout", type=float, default=2400)
    args = parser.parse_args()
    if args.phase != "check" and not args.output:
        parser.error("--output is required for plan, source and edit")
    if args.phase == "edit" and not (args.source_run and args.screen):
        parser.error("edit requires --source-run and --screen")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    environment = None
    if args.phase != "plan":
        environment = preflight(args.server.rstrip("/"), args.ollama.rstrip("/"))
    if args.phase == "check":
        print(json.dumps(environment, indent=2))
        return

    command = [
        sys.argv[0], args.phase, "--engine", str(ENGINE), "--output", str(args.output),
        "--server", args.server, "--ollama", args.ollama, "--timeout", str(args.timeout),
    ]
    if args.source_run:
        command += ["--source-run", str(args.source_run)]
    if args.screen:
        command += ["--screen", str(args.screen)]
    sys.argv = command
    try:
        holdout.main()
    finally:
        if environment is not None and (args.output / "holdout-protocol.json").is_file():
            (args.output / "backend-before-run.json").write_text(
                json.dumps(environment, indent=2) + "\n", encoding="utf-8"
            )


if __name__ == "__main__":
    main()
