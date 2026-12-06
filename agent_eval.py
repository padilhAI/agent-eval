#!/usr/bin/env python3
"""Compare two versions of an agent's instructions the way you would run a unit test.

Control (the instructions you use today) and candidate (the change you want to make) run on the same fixed
cases, k attempts each, through Claude Code in headless mode (`claude -p`). Every run happens in a folder with a
neutral name, the arms are drawn as "a" and "b", and the order alternates between attempts, so neither the agent
nor the person reading the logs knows which arm is which. A scorer you write grades each folder with yes/no
criteria; the candidate is adopted only if its mean goes up and no criterion gets worse.

Usage:
  agent_eval.py run EVAL_DIR [--k 2] [--dry-run] [--seed N]
  agent_eval.py report RUN_DIR

EVAL_DIR holds eval.json, the two instruction files, the scorer and the case files (see examples/summary).
"""
import argparse
import importlib.util
import json
import math
import random
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

ARMS = ('control', 'candidate')


# ---------------------------------------------------------------- configuration
def load_eval(eval_dir):
    """Read eval.json and fill the defaults. Paths in it are relative to EVAL_DIR."""
    eval_dir = Path(eval_dir).resolve()
    cfg = json.loads((eval_dir / 'eval.json').read_text(encoding='utf-8'))
    cfg.setdefault('k', 2)
    cfg.setdefault('timeout_min', 30)
    cfg.setdefault('permission_mode', 'acceptEdits')
    cfg.setdefault('claude_args', [])
    cfg.setdefault('min_gain', 0.0)
    for key in ('control', 'candidate', 'scorer'):
        if key not in cfg:
            raise ValueError(f'eval.json is missing "{key}"')
        cfg[key] = str(eval_dir / cfg[key])
    if not cfg.get('cases'):
        raise ValueError('eval.json has no cases')
    for case in cfg['cases']:
        if 'id' not in case or 'prompt' not in case:
            raise ValueError(f'every case needs "id" and "prompt": {case}')
        if case.get('files'):
            case['files'] = str(eval_dir / case['files'])
    cfg['dir'] = str(eval_dir)
    return cfg


def load_scorer(path):
    """The scorer is a Python file with WEIGHTS = {criterion: weight} and score(workdir) -> {criterion: bool|None}."""
    spec = importlib.util.spec_from_file_location('eval_scorer', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not isinstance(getattr(mod, 'WEIGHTS', None), dict) or not mod.WEIGHTS:
        raise ValueError(f'{path}: define WEIGHTS = {{"criterion": weight, ...}}')
    if not callable(getattr(mod, 'score', None)):
        raise ValueError(f'{path}: define score(workdir) returning {{criterion: True/False/None}}')
    return mod


def grade(criteria, weights):
    """0-10. A criterion that could not be measured (None) counts half, so it neither helps nor sinks a run."""
    unknown = set(criteria) - set(weights)
    if unknown:
        raise ValueError(f'scorer returned criteria without a weight: {sorted(unknown)}')
    total = sum(weights.values())
    points = 0.0
    for name, weight in weights.items():
        value = criteria.get(name)
        if value is None:
            points += weight * 0.5
        elif value:
            points += weight
    return round(10 * points / total, 2)


# ---------------------------------------------------------------- plan: blind folders, alternating order
def plan(cases, k, root, rng):
    """List of runs in execution order. Arms are drawn as a/b; folder names say nothing about the arm."""
    letters = ['a', 'b']
    rng.shuffle(letters)
    labels = dict(zip(ARMS, letters))
    runs = []
    for case in cases:
        for attempt in range(1, k + 1):
            pair = [{'arm': arm, 'label': labels[arm], 'case': case['id'], 'attempt': attempt,
                     'workdir': str(Path(root) / labels[arm] / f'run-{uuid.UUID(int=rng.getrandbits(128)).hex[:8]}')}
                    for arm in ARMS]
            runs += pair if attempt % 2 else pair[::-1]   # who goes first alternates, so drift hits both arms
    return labels, runs


# ---------------------------------------------------------------- running the agent
def claude_command(prompt, instructions, cfg):
    return ['claude', '-p', prompt, '--append-system-prompt', instructions,
            '--permission-mode', cfg['permission_mode'], '--output-format', 'stream-json', '--verbose',
            *cfg['claude_args']]


def run_claude(prompt, instructions, workdir, log_path, cfg):
    t0 = time.time()
    with open(log_path, 'w', encoding='utf-8') as fh:
        try:
            r = subprocess.run(claude_command(prompt, instructions, cfg), cwd=workdir, stdout=fh,
                               stderr=subprocess.STDOUT, timeout=cfg['timeout_min'] * 60)
            code = r.returncode
        except subprocess.TimeoutExpired:
            code = 'timeout'
    return {'exit': code, 'seconds': round(time.time() - t0)}


def dry_run(prompt, instructions, workdir, log_path, cfg):
    """No model call: writes the final stream-json line a real run ends with. Checks the plumbing at no cost."""
    Path(log_path).write_text(json.dumps({'type': 'result', 'result': '(dry run)', 'num_turns': 0,
                                          'is_error': False, 'permission_denials': []}) + '\n', encoding='utf-8')
    return {'exit': 0, 'seconds': 0}


def parse_stream(log_path):
    """From Claude Code's stream-json: final answer, turns, cost, denied permissions and Bash commands run."""
    out = {'result': '', 'turns': None, 'cost_usd': None, 'is_error': None, 'denied': 0, 'bash': []}
    path = Path(log_path)
    if not path.exists():
        return out
    for line in path.read_text(encoding='utf-8', errors='ignore').splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get('type') == 'result':
            out.update(result=event.get('result') or '', turns=event.get('num_turns'),
                       cost_usd=event.get('total_cost_usd'), is_error=event.get('is_error'),
                       denied=len(event.get('permission_denials') or []))
        elif event.get('type') == 'assistant':
            for block in (event.get('message') or {}).get('content', []):
                if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('name') == 'Bash':
                    out['bash'].append((block.get('input') or {}).get('command', ''))
    return out


def execute(cfg, run_dir, k, runner, rng, work_root=None):
    """Prepare the folders, run every attempt and save run.json after each one (a crash keeps what finished)."""
    run_dir = Path(run_dir)
    (run_dir / 'logs').mkdir(parents=True, exist_ok=True)
    work_root = Path(work_root or tempfile.mkdtemp(prefix='agent-eval-'))
    labels, runs = plan(cfg['cases'], k, work_root, rng)
    cases = {c['id']: c for c in cfg['cases']}
    instructions = {arm: Path(cfg[arm]).read_text(encoding='utf-8') for arm in ARMS}
    meta = {'started': datetime.now().isoformat(timespec='seconds'), 'labels': labels, 'k': k,
            'work_root': str(work_root), 'scorer': cfg['scorer'], 'runs': []}
    for n, item in enumerate(runs, 1):
        workdir = Path(item['workdir'])
        case = cases[item['case']]
        if case.get('files'):
            shutil.copytree(case['files'], workdir)
        else:
            workdir.mkdir(parents=True)
        log_path = run_dir / 'logs' / f'{workdir.name}.jsonl'
        print(f'[{n}/{len(runs)}] {item["label"]} {workdir.name} case {item["case"]}', flush=True)
        item.update(runner(case['prompt'], instructions[item['arm']], str(workdir), str(log_path), cfg))
        item['log'] = str(log_path)
        meta['runs'].append(item)
        (run_dir / 'run.json').write_text(json.dumps(meta, indent=1), encoding='utf-8')
    meta['finished'] = datetime.now().isoformat(timespec='seconds')
    (run_dir / 'run.json').write_text(json.dumps(meta, indent=1), encoding='utf-8')
    return meta


# ---------------------------------------------------------------- scoring, decision, report
def mean(values):
    values = list(values)
    return sum(values) / len(values) if values else float('nan')


def summarize(rows):
    """rows: one dict per run with grade, criteria, minutes, denied, exit. Returns the arm's totals."""
    rates = {}
    for row in rows:
        for name, value in row['criteria'].items():
            if value is not None:
                rates.setdefault(name, []).append(1 if value else 0)
    return {'runs': len(rows), 'ok': sum(1 for r in rows if r['exit'] == 0), 'grade': mean(r['grade'] for r in rows),
            'criteria': {name: mean(v) for name, v in rates.items()},
            'minutes': mean(r['minutes'] for r in rows), 'denied': sum(r['denied'] for r in rows)}


def decide(control, candidate, min_gain=0.0):
    """Adopt only if the mean goes up by more than min_gain and no criterion passes less often."""
    reasons = []
    gain = candidate['grade'] - control['grade']
    if math.isnan(gain) or gain <= min_gain:
        reasons.append(f'mean did not go up enough ({control["grade"]:.2f} -> {candidate["grade"]:.2f})')
    for name in sorted(set(control['criteria']) | set(candidate['criteria'])):
        before, after = control['criteria'].get(name), candidate['criteria'].get(name)
        if before is not None and (after is None or after < before):
            reasons.append(f'"{name}" got worse ({before:.0%} -> {"n/a" if after is None else f"{after:.0%}"})')
    return ('adopt' if not reasons else 'keep control'), reasons


def score_runs(meta):
    scorer = load_scorer(meta['scorer'])
    rows = {arm: [] for arm in ARMS}
    for item in meta['runs']:
        criteria = scorer.score(item['workdir']) if Path(item['workdir']).exists() else {}
        log = parse_stream(item['log'])
        rows[item['arm']].append({'label': item['label'], 'case': item['case'], 'workdir': Path(item['workdir']).name,
                                  'criteria': criteria, 'grade': grade(criteria, scorer.WEIGHTS),
                                  'minutes': item['seconds'] / 60, 'denied': log['denied'], 'exit': item['exit'],
                                  'cost_usd': log['cost_usd'] or 0.0})
    return rows


def report(run_dir, min_gain=0.0):
    run_dir = Path(run_dir)
    meta = json.loads((run_dir / 'run.json').read_text(encoding='utf-8'))
    rows = score_runs(meta)
    arms = {arm: summarize(rows[arm]) for arm in ARMS}
    verdict, reasons = decide(arms['control'], arms['candidate'], min_gain)

    def pct(v):
        return 'n/a' if v is None or math.isnan(v) else f'{v:.0%}'

    out = [f'# Result: {run_dir.name}', '', f'Arms were blind as {meta["labels"]["control"]} (control) and '
           f'{meta["labels"]["candidate"]} (candidate). Read the logs before adopting: a higher grade can come from luck.',
           '', '| | control | candidate |', '|---|---|---|']
    c, d = arms['control'], arms['candidate']
    out.append(f'| runs ok / total | {c["ok"]} / {c["runs"]} | {d["ok"]} / {d["runs"]} |')
    out.append(f'| **mean grade (0-10)** | {c["grade"]:.2f} | {d["grade"]:.2f} |')
    for name in sorted(set(c['criteria']) | set(d['criteria'])):
        out.append(f'| {name} | {pct(c["criteria"].get(name))} | {pct(d["criteria"].get(name))} |')
    out.append(f'| minutes per run | {c["minutes"]:.1f} | {d["minutes"]:.1f} |')
    out.append(f'| permissions denied | {c["denied"]} | {d["denied"]} |')
    out += ['', '## Runs', '', '| arm | folder | case | grade | minutes | denied | exit |', '|---|---|---|---|---|---|---|']
    for arm in ARMS:
        for r in rows[arm]:
            out.append(f'| {r["label"]} | {r["workdir"]} | {r["case"]} | {r["grade"]:.2f} | {r["minutes"]:.1f} | '
                       f'{r["denied"]} | {r["exit"]} |')
    out += ['', f'## Decision: {verdict}', '']
    out += [f'- {r}' for r in reasons] or ['- mean went up and no criterion got worse']
    (run_dir / 'RESULT.md').write_text('\n'.join(out) + '\n', encoding='utf-8')
    return verdict, reasons


# ---------------------------------------------------------------- command line
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run', help='run control and candidate on every case, then write RESULT.md')
    r.add_argument('eval_dir')
    r.add_argument('--k', type=int, help='attempts per case and arm (default: eval.json, else 2)')
    r.add_argument('--dry-run', action='store_true', help='do not call the model; check folders, logs and scorer')
    r.add_argument('--seed', type=int, help='fix the a/b draw (for reproducing a run)')
    r.add_argument('--out', help='where logs, run.json and RESULT.md go (default: EVAL_DIR/runs/DATE-TIME)')
    r.add_argument('--workdirs', help='where the agent works, outside EVAL_DIR (default: a new temporary folder)')
    p = sub.add_parser('report', help='score a finished run again and rewrite RESULT.md')
    p.add_argument('run_dir')
    p.add_argument('--min-gain', type=float, default=0.0)
    a = ap.parse_args(argv)

    if a.cmd == 'report':
        verdict, _ = report(a.run_dir, a.min_gain)
        print(f'{verdict}: {Path(a.run_dir) / "RESULT.md"}')
        return 0
    cfg = load_eval(a.eval_dir)
    load_scorer(cfg['scorer'])   # fail before spending anything
    if not a.dry_run and shutil.which('claude') is None:
        sys.exit('the claude command was not found; install Claude Code or use --dry-run')
    run_dir = Path(a.out or Path(cfg['dir']) / 'runs' / datetime.now().strftime('%Y-%m-%d-%H%M%S'))
    execute(cfg, run_dir, a.k or cfg['k'], dry_run if a.dry_run else run_claude, random.Random(a.seed), a.workdirs)
    verdict, _ = report(run_dir, cfg['min_gain'])
    print(f'{verdict}: {run_dir / "RESULT.md"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
