"""Counterbalanced selection-by-pairing ablation on frozen Rev.1 clips."""
import argparse
import json
from pathlib import Path
import time
from statistics import median

from replay_active import EXTRA, FIXED, active_pair, duration, ffmpeg, make_pair, prepare_archive
from run_online import (
    ROOT, dependency_result, live_setup, load_json, model_identity, parse_panels, structured_state,
)

PAIRINGS = {
    'adjacent': ((0, 1), (2, 3)),
    'interleaved': ((0, 2), (1, 3)),
}
BALANCED_FOUR = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
BALANCED_TWO = ((0, 1), (1, 0))


def shot_prompt(story):
    host, target, distractor = (story[key] for key in ('host', 'target_marker', 'distractor_marker'))
    part = story['part'].replace('{{target.color}} ', '')
    return (
        f'Inspect each panel of {host} independently for {part} and the body marker. '
        f'Target marker: {target}. Distractor marker: {distractor}. '
        'Record host and part visibility and whether the marker and part belong to the same object. '
        'The part is not itself a marker. Set complete=true only if readable with no '
        'unexamined host, or if no host is visible. Use unknown for ambiguous evidence. '
        'Return panel 1 (left) and panel 2 (right).'
    )


def freeze_shot(api, out, block, shot, item, story, offset):
    clip = out / item['clip']
    observed = list(item['sample_seconds'])
    total = duration(clip)
    fixed = sorted(total * fraction for pair in FIXED for fraction in pair)
    pool = [total * fraction for fraction in EXTRA]
    features = {}
    selection_start = time.monotonic()
    first = active_pair(clip, pool, observed, features)
    second = active_pair(clip, pool, [*observed, *first], features)
    selection_s = time.monotonic() - selection_start
    active = sorted((*first, *second))
    sets = {'fixed': fixed, 'active': active}
    conditions = {}
    # When timestamps coincide, both selection labels refer to the same images and calls.
    names = ['fixed'] if fixed == active else list(sets)
    cache = {}
    directory = out / 'probes' / block / shot
    directory.mkdir(parents=True, exist_ok=True)
    for selector in names:
        frames = sets[selector]
        for pairing, pairs in PAIRINGS.items():
            arm = f'{selector}-{pairing}'
            images = []
            for left, right in pairs:
                seconds = (frames[left], frames[right])
                if seconds not in cache:
                    image = directory / f'{len(cache) + 1:02}.png'
                    make_pair(clip, seconds, image)
                    cache[seconds] = dict(seconds=seconds, path=str(image.relative_to(out)),
                                          sha256=api['checksum'](image))
                images.append(cache[seconds])
            conditions[arm] = images
    labels = list(conditions)
    schedule = BALANCED_TWO if len(labels) == 2 else BALANCED_FOUR
    rounds = []
    for index in range(4):
        order = schedule[(offset + index) % len(schedule)]
        # Cross whole-condition order with pair presentation order.
        flip = (index // 2 + offset) % 2 if len(labels) == 2 else (index + offset) % 2
        rounds.append([dict(condition=labels[item], pair_order=[1, 0] if flip else [0, 1])
                       for item in order])
    return dict(frame_sets_s=sets, same_frame_set=fixed == active, conditions=conditions,
                prompt=shot_prompt(story), rounds=rounds, active_frame_selection_s=selection_s)


def infer(args, api, model, out, item, prompt, schema):
    image = out / item['path']
    if api['checksum'](image) != item['sha256']:
        raise ValueError(f'changed frozen image {image}')
    row = dict(item)
    parsed = None
    started = time.monotonic()
    try:
        row['raw'] = api['image_reply'](args.ollama, model, image, prompt, schema)
        parsed = parse_panels(row['raw'], schema)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        row['error'] = str(exc)
    row['call_s'] = time.monotonic() - started
    return row, parsed


def run_condition(args, api, protocol, out, record, shot, plan, entry):
    schema = protocol['structured_schema']
    model = record['model']['model']
    states = {name: info.copy() for name, info in record['shots'].items()}
    original = states[shot]
    prefix = [dict(dependency_result(states), resolved=False, valid_panels=0)]
    panels, calls = [], []
    for pair in entry['pair_order']:
        row, parsed = infer(args, api, model, out, plan['conditions'][entry['condition']][pair],
                            plan['prompt'], schema)
        calls.append(row)
        if parsed is not None:
            panels.extend(parsed)
        verdict = structured_state(panels, record['story'])
        original['verification'] = verdict
        original['decision'] = {'confirmed': 'match', 'rejected': 'distinct'}.get(
            verdict, record['shots'][shot]['decision'])
        prefix.append(dict(dependency_result(states), resolved=verdict != 'unknown',
                           valid_panels=len(panels)))
    return dict(entry, calls=calls, by_budget=prefix)


def summarize(trials):
    conditions = {}
    for arm in sorted({trial['condition'] for trial in trials}):
        group = [trial for trial in trials if trial['condition'] == arm]
        readings = [row for trial in group for row in trial['calls'] if 'error' not in row]
        conditions[arm] = dict(
            repeats=len(group),
            resolved=sum(trial['by_budget'][-1]['resolved'] for trial in group),
            exact_selection=sum(not (trial['by_budget'][-1]['excess']
                                     or trial['by_budget'][-1]['missed']) for trial in group),
            error_calls=sum('error' in row for trial in group for row in trial['calls']),
            median_call_s=median(row['call_s'] for row in readings) if readings else None,
        )
    return conditions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archives', type=Path, nargs='+')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--ollama', default='http://127.0.0.1:11434')
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    args.ollama = args.ollama.rstrip('/')
    args.output.mkdir(parents=True)
    api = live_setup(ROOT / 'runtime')
    protocol = load_json(ROOT / 'verifier_protocol.json')
    blocks, plans = {}, {}
    offset = 0
    for index, archive in enumerate(args.archives, 1):
        group = args.output / f'archive-{index:02}'
        for block, record in prepare_archive(archive, group).items():
            if block in blocks:
                raise ValueError(f'duplicate seed: {block}')
            blocks[block] = dict(record, archive_directory=group.name)
            plans[block] = {}
            for shot, item in record['shots'].items():
                if item['archived_unknown']:
                    plans[block][shot] = freeze_shot(api, group, block, shot, item, record['story'], offset)
                    offset += 1
    api['write_json'](args.output / 'protocol.json', {
        'status': 'prepared', 'archives': [path.name for path in args.archives],
        'rounds_per_shot': 4, 'calls_per_condition': 2,
        'decode_options': protocol['options'], 'response_schema': protocol['structured_schema'],
        'blocks': blocks, 'plans': plans,
    })
    print({block: {shot: plan['same_frame_set'] for shot, plan in shots.items()}
           for block, shots in plans.items()})
    if args.prepare_only:
        return
    results = {'status': 'running', 'warmups': {}, 'blocks': {block: {} for block in blocks},
               'summary': {block: {} for block in blocks}}
    warm_image = args.output / 'warmup.png'
    if offset:
        ffmpeg('-f', 'lavfi', '-i', 'color=c=gray:s=1536x432', '-frames:v', 1,
               '-threads', 1, '-update', 1, warm_image)
    verified_models = {}
    for block, record in blocks.items():
        if not plans[block]:
            continue
        old = record['model']
        model = old['model']
        if model not in verified_models:
            verified_models[model] = model_identity(args, model)
        if verified_models[model]['digest'] != old['digest']:
            raise ValueError(f'installed Ollama model differs from archived model for {block}')
        if model not in results['warmups']:
            warm = {'path': warm_image.name, 'sha256': api['checksum'](warm_image)}
            row, _ = infer(args, api, model, args.output, warm,
                                'Both panels are blank. Describe the two panels without inventing objects.',
                                protocol['structured_schema'])
            results['warmups'][model] = dict(row, model_identity=verified_models[model])
            api['write_json'](args.output / 'report.json', results)
            if 'raw' not in row:
                raise RuntimeError(f'warm-up request failed for {model}; see report.json')
        for shot, plan in plans[block].items():
            trials = []
            results['blocks'][block][shot] = trials
            group = args.output / record['archive_directory']
            for round_number, entries in enumerate(plan['rounds'], 1):
                for entry in entries:
                    trial = run_condition(args, api, protocol, group, record, shot, plan, entry)
                    trials.append(dict(trial, round=round_number))
                    results['summary'][block][shot] = summarize(trials)
                    api['write_json'](args.output / 'report.json', results)
    results['status'] = 'completed'
    api['write_json'](args.output / 'report.json', results)


if __name__ == '__main__':
    main()
