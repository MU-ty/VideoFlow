"""Export matched metrics and the audit logs from a full or partial live run."""
import argparse
import csv
from pathlib import Path
import json
from zipfile import ZIP_DEFLATED, ZipFile

ARMS = ("direct-worklist", "egdr-split-marker")
FIELDS = (
    "seed", "arm", "status", "coverage", "exact", "missing", "excess",
    "provider_acceptances", "vlm_calls", "vlm_http_wall_s",
    "edit_to_evidence_applied_s", "edit_to_first_manifest_s", "split_minus_checklist_s",
)


def metrics(seed, arm, result):
    row = {"seed": seed, "arm": arm, "status": result.get("status", "not_run")}
    if row["status"] != "completed":
        return row
    manifest = result["first_publication"]
    return dict(
        row,
        coverage=int(manifest["includes_all_targets"]),
        exact=int(manifest["includes_all_targets"] and not manifest["excess"]),
        missing=len(manifest["missing_targets"]),
        excess=len(manifest["excess"]),
        provider_acceptances=result["provider_acceptances"],
        vlm_calls=result["vlm_calls"],
        vlm_http_wall_s=result["cost"]["vlm_http_wall_s"],
        edit_to_evidence_applied_s=result["edit_to_evidence_applied_s"],
        edit_to_first_manifest_s=manifest["edit_to_publish_s"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--edit", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report_path = args.edit / "report.json"
    if not report_path.is_file():
        parser.error(f"No edit report at {report_path}. Keep the terminal log.")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    rows = []
    for seed, pair in report.items():
        policies = pair["policies"]
        checklist, split = [metrics(seed, arm, policies.get(arm, {})) for arm in ARMS]
        if checklist["status"] == split["status"] == "completed":
            split["split_minus_checklist_s"] = (
                split["edit_to_first_manifest_s"] - checklist["edit_to_first_manifest_s"]
            )
        rows.extend((checklist, split))

    table = args.edit / "paired_metrics.csv"
    with table.open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    source_names = ("holdout-protocol.json", "source-report.json", "backend-before-run.json")
    edit_names = (
        "holdout-protocol.json", "report.json", "summary.json", "screen-audit.json",
        "locked-screen.csv", "preparation.json", "backend-before-run.json",
        "paired_metrics.csv", "paired_inputs/index.json",
    )
    arm_names = ("report.json", "events.jsonl", "vlm.jsonl", "evidence.json", "project.db")
    with ZipFile(args.output, "x", ZIP_DEFLATED) as archive:
        for label, root, names in (("source", args.source, source_names), ("edit", args.edit, edit_names)):
            for name in names:
                path = root / name
                if path.is_file():
                    archive.write(path, f"{label}/{name}")
        for seed in report:
            for arm in ARMS:
                for name in arm_names:
                    path = args.edit / seed / arm / name
                    if path.is_file():
                        archive.write(path, f"edit/{seed}/{arm}/{name}")
    print(args.output)


if __name__ == "__main__":
    main()
