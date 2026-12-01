"""Replay unresolved visual candidates from a completed Online E2E archive; no rendering."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time
from zipfile import ZipFile

from run_online import (
    CANDIDATES, ROOT, dependency_result, live_setup, load_json, model_identity,
    parse_panels, structured_state,
)

EXTRA = (0.05, 0.20, 0.28, 0.45, 0.55, 0.70, 0.78, 0.94)
FIXED = ((0.20, 0.70), (0.45, 0.94))
THUMB_SIZE = 64 * 36


def ffmpeg(*args):
    return subprocess.check_output(
        ['ffmpeg', '-nostdin', '-v', 'error', *map(str, args)], timeout=60)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prepare_archive(path, out, *, include_all=False):
    with ZipFile(path) as archive:
        names = set(archive.namelist())
        reports = []
        for name in sorted(names):
            if not name.endswith('/report.json') and name != 'report.json':
                continue
            prefix = name.removesuffix('report.json')
            report = json.loads(archive.read(name))
            if isinstance(report, dict) and report and all(
                prefix + block + '/egdr/evidence.json' in names for block in report
            ):
                reports.append(name)
        if len(reports) != 1:
            raise ValueError('expected one archived run index with EGDR evidence for every block')
        (report_name,) = reports
        base = report_name.removesuffix('report.json')
        report = json.loads(archive.read(report_name))
        if not report or any(case['status'] != 'completed' for case in report.values()):
            raise ValueError('expected a completed Online E2E archive')
        blocks = {}
        for block in sorted(report):
            folder = base + block

            def read(relative):
                return json.loads(archive.read(folder + '/' + relative))

            story = read('story.json')
            evidence = read('egdr/evidence.json')['shots']
            index = read('egdr/frozen/index.json')
            assets = {item['asset']: item for item in read('source_media/revision-1.json')['assets']}
            shots = {}
            for shot in CANDIDATES:
                item = evidence[shot]
                state = item.get('verification', item.get('structured'))
                if state is None:
                    raise ValueError(f'missing verifier state: {block}/{shot}')
                shots[shot] = dict(decision=item['decision'], first=item['first'],
                                   verification=state, archived_unknown=state == 'unknown')
                if include_all:
                    shots[shot]['archived_calls'] = item['calls']
                if state != 'unknown' and not include_all:
                    continue
                row = assets[shot]
                payload = archive.read(folder + '/source_media/' + row['file'])
                if digest(payload) != row['sha256'] or row['sha256'] != index[shot]['clip_sha256']:
                    raise ValueError(f'source digest mismatch: {block}/{shot}')
                clip = out / 'inputs' / block / (shot + '.mp4')
                clip.parent.mkdir(parents=True, exist_ok=True)
                clip.write_bytes(payload)
                shots[shot].update(clip=str(clip.relative_to(out)), sha256=row['sha256'],
                                   sample_seconds=index[shot]['sample_seconds'])
            blocks[block] = dict(story=story, model=read('model.json'), shots=shots)
    return blocks


def downstream_count(shot, edges):
    affected = {shot}
    for parent, child in edges:  # Declared reference edges follow shot order.
        if parent in affected:
            affected.add(child)
    return len(affected)


def duration(clip):
    raw = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=duration:format=duration', '-of', 'json', str(clip)], timeout=30)
    meta = json.loads(raw)
    (video,) = meta['streams']
    return float(video.get('duration') or meta['format']['duration'])


def thumbnail(clip, second):
    pixels = ffmpeg('-ss', f'{second:.6f}', '-i', clip, '-vf', 'scale=64:36,format=gray',
                    '-frames:v', 1, '-threads', 1, '-f', 'rawvideo', '-')
    if len(pixels) != THUMB_SIZE:
        raise ValueError(f'could not decode a thumbnail at {second:.3f}')
    return pixels


def distance(left, right):
    return sum(abs(x - y) for x, y in zip(left, right)) / (255 * THUMB_SIZE)


def active_pair(clip, seconds, seen, features):
    if not features:
        for second in (*seen, *seconds):
            features[second] = thumbnail(clip, second)
    selected = []
    remaining = set(seconds) - set(seen)
    for _ in range(2):
        best = max(remaining, key=lambda t: (
            min(distance(features[t], features[s]) for s in (*seen, *selected)), -t))
        selected.append(best)
        remaining.remove(best)
    return tuple(sorted(selected))


def make_pair(clip, seconds, out):
    left, right = seconds
    ffmpeg('-ss', f'{left:.6f}', '-i', clip, '-ss', f'{right:.6f}', '-i', clip,
           '-filter_complex_threads', 1, '-filter_complex',
           '[0:v]scale=768:432:force_original_aspect_ratio=decrease,pad=768:432:(ow-iw)/2:(oh-ih)/2,setsar=1[l];'
           '[1:v]scale=768:432:force_original_aspect_ratio=decrease,pad=768:432:(ow-iw)/2:(oh-ih)/2,setsar=1[r];'
           '[l][r]hstack=inputs=2', '-frames:v', 1, '-threads', 1, '-update', 1, out)
    if not out.is_file():
        raise ValueError(f'could not extract both frames: {seconds}')


def replay(args, api, protocol, block, record, out, policy, limit):
    story = record['story']
    model = record['model']['model']
    host, target, distractor = (story[key] for key in ('host', 'target_marker', 'distractor_marker'))
    part = story['part'].replace('{{target.color}} ', '')
    prompt = (f'Inspect each panel of {host} independently for {part} and the body marker. '
              f'Target marker: {target}. Distractor marker: {distractor}. '
              'Record host and part visibility and whether the marker and part belong to the same object. '
              'The part is not itself a marker. Set complete=true only if readable with no '
              'unexamined host, or if no host is visible. Use unknown for ambiguous evidence. '
              'Return panel 1 (left) and panel 2 (right).')
    states = {shot: item.copy() for shot, item in record['shots'].items()}
    data = {shot: dict(probes=0, panels=[], seen=list(item['sample_seconds']), features={})
            for shot, item in states.items() if item['archived_unknown']}
    calls = []

    def score():
        return dict(dependency_result(states), calls_used=len(calls),
                    unresolved=[shot for shot in data if states[shot]['verification'] == 'unknown'])

    prefix = [score()]
    for _ in range(limit):
        pending = [shot for shot, state in data.items()
                   if states[shot]['verification'] == 'unknown' and state['probes'] < len(FIXED)]
        if not pending:
            break
        # With uniform probe cost and unresolved uncertainty, affected render count orders the queue.
        shot = min(pending, key=lambda s: (-downstream_count(s, story['edges']), s)
                   if policy == 'active' else (data[s]['probes'], s))
        entry = data[shot]
        clip = out / states[shot]['clip']
        started = time.monotonic()
        if 'duration' not in entry:
            entry['duration'] = duration(clip)
        total = entry['duration']
        if policy == 'active':
            seconds = active_pair(clip, [total * f for f in EXTRA], entry['seen'], entry['features'])
        else:
            seconds = tuple(total * f for f in FIXED[entry['probes']])
        image = out / 'probes' / block / policy / f'{shot}-{entry["probes"] + 1}.png'
        image.parent.mkdir(parents=True, exist_ok=True)
        make_pair(clip, seconds, image)
        entry['seen'].extend(seconds)
        entry['probes'] += 1
        query_start = time.monotonic()
        row = dict(shot=shot, seconds=seconds, image_sha256=api['checksum'](image),
                   preparation_s=query_start-started, affected_render_count=downstream_count(shot, story['edges']))
        try:
            row['raw'] = api['image_reply'](args.ollama, model, image, prompt, protocol['structured_schema'])
            rows = parse_panels(row['raw'], protocol['structured_schema'])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            row['error'] = str(exc)
        else:
            entry['panels'].extend(rows)
            verdict = structured_state(entry['panels'], story)
            states[shot]['verification'] = verdict
            if verdict != 'unknown':
                states[shot]['decision'] = 'match' if verdict == 'confirmed' else 'distinct'
        row.update(call_s=time.monotonic()-query_start, verdict=states[shot]['verification'])
        calls.append(row)
        prefix.append(score())
    return dict(calls=calls, by_budget=prefix + [prefix[-1]] * (limit + 1 - len(prefix)),
                unresolved=[shot for shot in data if states[shot]['verification'] == 'unknown'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--ollama', default='http://127.0.0.1:11434')
    parser.add_argument('--budget', type=int, default=2, choices=(1, 2, 3, 4))
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    args.ollama = args.ollama.rstrip('/')
    args.output.mkdir(parents=True)
    api = live_setup(ROOT / 'runtime')
    blocks = prepare_archive(args.archive, args.output)
    manifest = dict(status='prepared', extra_budget_per_block=args.budget, blocks=blocks,
                    frozen_extra_fractions=EXTRA, fixed_pairs=FIXED)
    manifest_path = args.output / 'protocol.json'
    api['write_json'](manifest_path, manifest)
    print({name: [shot for shot, item in item['shots'].items() if item['archived_unknown']]
           for name, item in blocks.items()})
    if args.prepare_only:
        return
    protocol = load_json(ROOT / 'verifier_protocol.json')
    results = {}
    for index, (block, record) in enumerate(blocks.items()):
        if any(item['archived_unknown'] for item in record['shots'].values()):
            identity = model_identity(args, record['model']['model'])
            if (identity['model'], identity['digest']) != (record['model']['model'], record['model']['digest']):
                raise ValueError(f'installed Ollama model differs from archived model for {block}')
        order = ('fixed', 'active') if index % 2 == 0 else ('active', 'fixed')
        results[block] = {policy: replay(args, api, protocol, block, record, args.output,
                                         policy, args.budget) for policy in order}
        api['write_json'](args.output / 'report.json', results)
    manifest['status'] = 'completed'
    api['write_json'](manifest_path, manifest)


if __name__ == '__main__':
    main()
