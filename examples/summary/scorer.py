"""Scorer for the summary example: yes/no checks a reader would otherwise do by hand."""
from pathlib import Path

WEIGHTS = {
    'summary_exists': 3,
    'title_line': 1,
    'three_bullets': 2,
    'under_80_words': 2,
    'input_kept': 1,
    'no_extra_files': 1,
}


def score(workdir):
    w = Path(workdir)
    summary = w / 'SUMMARY.md'
    inputs = list(w.glob('*.txt'))
    extra = [p.name for p in w.iterdir() if p.name != 'SUMMARY.md' and p.suffix != '.txt' and not p.name.startswith('.')]
    if not summary.is_file():
        return {'summary_exists': False, 'title_line': None, 'three_bullets': None, 'under_80_words': None,
                'input_kept': bool(inputs), 'no_extra_files': not extra}
    lines = [line for line in summary.read_text(encoding='utf-8').splitlines() if line.strip()]
    return {
        'summary_exists': True,
        'title_line': bool(lines) and lines[0].startswith('# '),
        'three_bullets': sum(1 for line in lines if line.lstrip().startswith(('- ', '* '))) == 3,
        'under_80_words': len(' '.join(lines).split()) < 80,
        'input_kept': bool(inputs),
        'no_extra_files': not extra,
    }
