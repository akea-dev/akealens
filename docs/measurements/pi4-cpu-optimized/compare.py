"""Recompute both traces and regenerate the comparison chart using Python 3."""
import csv
import gzip
import math
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
SOURCES = [HERE.parent / 'pi4-beta13', HERE]
COLORS = ['#97500c', '#006c73']


def read(folder, name):
    with (folder / (name + '.csv')).open(encoding='utf-8') as stream:
        return list(csv.DictReader(stream))


def percentile(values, fraction):
    return sorted(values)[math.ceil(fraction * len(values)) - 1]


def trace(folder):
    with gzip.open(folder / 'samples.csv.gz', 'rt') as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 18000
    seconds = sum(float(row['dt_ms']) for row in rows) / 1000
    work = sum(int(row['cpu_us']) for row in rows) / 1e6
    rates = [int(row['cpu_us']) / (40 * float(row['dt_ms'])) for row in rows]
    peaks = read(folder, 'peaks')
    clips = read(folder, 'clips')
    jobs = read(folder, 'processes')
    checks = [row for row in jobs if row['program_role'] == 'health']
    check_cpu = sum(float(row['cpu_s']) for row in checks)
    assert abs(max(rates) - max(float(row['peak_pct']) for row in peaks) / 4) < .01
    print(folder.name)
    print(f'{seconds:.3f} s, {work:.3f} CPU s')
    print('Host share (%)  mean / p50 / p95 / p99 / max')
    print(*(round(x, 3) for x in (25 * work / seconds, median(rates),
          percentile(rates, .95), percentile(rates, .99), max(rates))))
    print(len(peaks), 'periods, seconds', round(sum(float(p['wall_s']) for p in peaks), 2))
    print('Bins at or above 50% of the host', sum(x >= 50 for x in rates))
    print('Health checks, CPU s, CPU s/check', len(checks), round(check_cpu, 4),
          round(check_cpu / len(checks), 5))
    print('Clips, child processes, mean child CPU s, median elapsed s', len(clips),
          len(jobs) - len(checks), round(sum(float(c['child_cpu_s']) for c in clips) / len(clips), 4),
          round(median(float(c['wall_s']) for c in clips), 4))
    return rates


def chart(traces):
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1120 650" role="img">',
           '<title>Two-camera recording on four Raspberry Pi cores</title>',
           '<desc>Aligned time axes show 100 ms peaks and typical load in two-second groups.</desc>',
           '<rect width="1120" height="650" fill="#f7f9fa"/>',
           '<g font-family="Arial, sans-serif" fill="#192e40">']

    def label(x, y, text, size=15, weight=400, anchor='start', color='#192e40'):
        svg.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" '
                   f'text-anchor="{anchor}" fill="{color}">{text}</text>')

    def line(x, y, x2, y2, color, width=1):
        svg.append(f'<path d="M{x:.1f} {y:.1f}L{x2:.1f} {y2:.1f}" stroke="{color}" stroke-width="{width}"/>')

    label(48, 42, 'Two cameras recording continuously', 28, 700)
    label(48, 71, 'Container CPU as a share of four cores   /   Each two-second group shows its maximum and median')
    for j, rates in enumerate(traces):
        base = 308 + j * 264
        color = COLORS[j]
        title = 'Beta 13' if j == 0 else 'Optimized'
        label(88, base - 192, title, 19, 700, color=color)
        label(1078, base - 192, f'Peak   {max(rates):.1f}%', 18, 700, 'end', color)
        for y in range(0, 91, 25):
            level = base - 2 * y
            line(88, level, 1078, level, '#b5c6cf' if y == 50 else '#d9e1e6')
            label(76, level + 5, f'{y}%', 14, anchor='end')
        for minute in range(0, 31, 5):
            x = 88 + 33 * minute
            line(x, base, x, base - 180, '#d9e1e6')
            label(x, base + 22, str(minute), 14, anchor='middle')
        groups = [rates[i:i + 20] for i in range(0, len(rates), 20)]
        for statistic, alpha, width in [(max, .52, 1.25), (median, 1, 1.9)]:
            pts = ' '.join(f'{88 + (i + .5) * 1.1:.1f},{base - 2 * statistic(g):.2f}'
                           for i, g in enumerate(groups))
            svg.append(f'<polyline points="{pts}" stroke="{color}" fill="none" '
                       f'stroke-opacity="{alpha}" stroke-width="{width}"/>')
    label(580, 630, 'Elapsed minutes in each independent run', 15, anchor='middle')
    svg.append('</g></svg>')
    (HERE / 'comparison.svg').write_text('\n'.join(svg) + '\n', encoding='utf-8', newline='\n')


if __name__ == '__main__':
    chart([trace(folder) for folder in SOURCES])
