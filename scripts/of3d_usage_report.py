"""Start once or summarize the shared Houdini OF3D observation. Standard library only."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import json
from math import ceil
from pathlib import Path
import secrets
from statistics import median
import time


ROOT = Path(__file__).resolve().parents[1] / 'cache' / 'of3d_observe'
CN = timezone(timedelta(hours=8))
DAY = 86400
METRICS = ('prompt_tokens', 'completion_tokens', 'reasoning_tokens', 'cache_hit_tokens',
           'cache_write_tokens', 'total_tokens')
COLUMNS = ('请求数', '未知用量', '非完成', '重试', '输入', '输出', '推理', '缓存命中', '缓存写入', '已知总量')


def stamp(t):
    return datetime.fromtimestamp(t, CN).strftime('%Y-%m-%d %H:%M:%S')


def start(root, now):
    root.mkdir(parents=True, exist_ok=True)
    config = dict(start=now, end=now + 14 * DAY, enabled=True, salt=secrets.token_hex(16))
    with (root / 'pilot.json').open('x', encoding='utf-8') as f:
        json.dump(config, f, indent=2)
    return config


def distribution(values):
    if not values:
        return '暂无完整样本'
    ordered = sorted(values)
    n = len(ordered)
    return '样本 {:,}，中位数 {:,.0f}，P90 {:,}，P95 {:,}，最高 {:,}'.format(
        n, median(ordered), ordered[ceil(n * .9) - 1], ordered[ceil(n * .95) - 1], ordered[-1])


def totals(counter, row):
    counter['requests'] += 1
    counter['retries'] += int(row['retry'] > 0)
    counter['errors'] += int(row['status'] != 'completed')
    usage = row['usage']
    if usage is None:
        counter['missing'] += 1
    else:
        counter.update(usage)
        counter['partial'] += int('prompt_tokens' not in usage)


def figures(counter):
    return [counter[k] for k in ('requests', 'missing', 'errors', 'retries') + METRICS]


def summarize(root, config, until):
    groups = {name: defaultdict(Counter) for name in ('daily', 'users', 'user_days', 'models', 'modes', 'tasks')}
    groups['diagnostics'] = defaultdict(Counter)
    all_calls = Counter()
    seen = set()
    bad = 0
    for path in sorted((root / 'events').glob('*.jsonl')):
        with path.open('rb') as file:
            for raw in file:
                try:
                    row = json.loads(raw)
                    if not config['start'] <= row['time'] < until or row['id'] in seen:
                        continue
                    day = stamp(row['time'])[:10]
                    account, mode, model = row['account'], row['mode'], row['model']
                    if not all(isinstance(row[k], str) for k in ('task', 'account', 'id', 'model', 'mode', 'status')):
                        raise ValueError()
                    usage = row['usage']
                    if usage is not None and (not isinstance(usage, dict) or 'total_tokens' not in usage
                            or any(k not in METRICS or type(v) is not int or v < 0 for k, v in usage.items())):
                        raise ValueError()
                    if type(row['retry']) is not int:
                        raise ValueError()
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    bad += 1
                    continue
                seen.add(row['id'])
                totals(all_calls, row)
                # Legacy records have no transport, phase or HTTP status. Never infer one.
                status = row['status']
                if status not in {'completed', 'failed', 'incomplete', 'interrupted', 'stopped', 'http_error',
                                  'timeout', 'connection_error', 'invalid_response', 'stream_eof'}:
                    status = 'other'
                code = row.get('http_status')
                code = str(code) if type(code) is int and 100 <= code <= 599 else '未知'
                transport = row.get('transport')
                stage = row.get('stage')
                key = (transport if transport in ('stream', 'nonstream') else '未知',
                       stage if stage in ('connect', 'http', 'events', 'json', 'response') else '未知',
                       code, status)
                totals(groups['diagnostics'][key], row)
                for group, key in (('daily', day), ('users', account), ('user_days', (day, account)),
                                   ('models', model), ('modes', mode)):
                    totals(groups[group][key], row)
                if row['task']:
                    totals(groups['tasks'][(account, row['task'])], row)
    return groups, all_calls, bad


def safe_cell(value):
    return "'" + value if str(value).lstrip().startswith(('=', '-', '+', '@')) else value


def report(root, config, now, days, output=None):
    start_at = config['start']
    until = min(now, config['end'], start_at + days * DAY)
    groups, stats, invalid = summarize(root, config, until)
    users = [u for u in groups['users'] if u != 'unknown']
    first, last = stamp(start_at)[:10], stamp(until)[:10]
    active_days = [s['total_tokens'] for (d, u), s in groups['user_days'].items()
                   if first < d < last and u != 'unknown' and not s['missing']]
    tasks = [s['total_tokens'] for s in groups['tasks'].values() if not s['missing']]
    lines = [
        '# OF3D 用量观察',
        '', f"北京时间 {stamp(start_at)} 至 {stamp(until)}，结束时间不含在内。",
        f"采集截止 {stamp(config['end'])}，仅统计已更新的 Houdini-Agent。",
        '', f"已观察到 {len(users)} 个具名账号（预期团队 25 人），未归属请求 {groups['users'].get('unknown', Counter())['requests']} 次。",
        f"请求 {stats['requests']:,} 次，其中重试 {stats['retries']:,} 次，未完成 {stats['errors']:,} 次。",
        f"已知总量 {stats['total_tokens']:,} Token，缺失用量 {stats['missing']:,} 次，仅返回总数 {stats['partial']:,} 次，跳过损坏行 {invalid} 条。",
        f"输入 {stats['prompt_tokens']:,}，输出 {stats['completion_tokens']:,}，其中推理 {stats['reasoning_tokens']:,}，缓存命中 {stats['cache_hit_tokens']:,}。",
        '', '## 分布（Token）', '',
        '完整自然日的活跃账号日用量 · ' + distribution(active_days),
        '', '单任务累计用量 · ' + distribution(tasks),
        '', '## 每日趋势', '', '| 日期 | 请求 | 未知用量 | 已知 Token |', '|---|---:|---:|---:|',
    ]
    for day, counts in sorted(groups['daily'].items()):
        lines.append(f"| {day} | {counts['requests']} | {counts['missing']} | {counts['total_tokens']:,} |")
    lines += ['', '## 请求诊断', '',
              '| 方式 | 阶段 | HTTP | 状态 | 尝试 | 其中重试 | 用量缺失 |',
              '|---|---|---|---|---:|---:|---:|']
    for (transport, stage, code, status), counts in sorted(groups['diagnostics'].items()):
        lines.append(f"| {transport} | {stage} | {code} | {status} | {counts['requests']} | "
                     f"{counts['retries']} | {counts['missing']} |")
    if stats['requests'] and stats['requests'] == stats['missing']:
        lines += ['', '**所有尝试均缺少用量，无法估算实际消耗或制定额度。**']
    lines += ['', '旧记录没有保存的字段显示为未知。请求数含重试，不能视为任务数。',
              '遇到 401 或 403 时检查凭据和权限，429 检查限流或额度，5xx 结合网关日志排查。']
    lines += ['', '## 统计口径', '',
              '没有收到用量的请求不计为零，已知总量可能偏低。缓存和推理不重复累加。未计入其他客户端和连接探测。',
              '日分布排除首尾不完整日期、未归属和缺失用量的账号日。任务分布只含观察窗口内有任务编号且无缺失用量的调用，边界任务可能不完整。',
              '账号数不等同于人数。仅凭客户端数据无法核对未上报的调用或公司实际扣费。']
    if not stats['requests']:
        lines += ['', '**尚未收到请求。请确认插件已重新加载、使用 OF3D 且共享目录可写。**']
    text = '\n'.join(lines) + '\n'
    if output is not None:
        output.mkdir(parents=True, exist_ok=True)
        for group, table in groups.items():
            if group in ('tasks', 'diagnostics'):
                continue
            labels = {'daily': ['日期'], 'users': ['账号代号'], 'models': ['模型'],
                      'modes': ['模式'], 'user_days': ['日期', '账号代号']}[group]
            with (output / (group + '.csv')).open('w', newline='', encoding='utf-8-sig') as f:
                writer = csv.writer(f)
                writer.writerow(labels + list(COLUMNS))
                for key, counts in sorted(table.items()):
                    cells = key if isinstance(key, tuple) else (key,)
                    writer.writerow([safe_cell(cell) for cell in cells] + figures(counts))
        (output / 'summary.md').write_text(text, encoding='utf-8')
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', action='store_true', help='start one 14-day campaign, never reset')
    parser.add_argument('--days', type=int, choices=(7, 14), default=14)
    parser.add_argument('--out', type=Path, help='local directory for summary.md and CSV tables')
    args = parser.parse_args()
    now = int(time.time())
    if args.start:
        try:
            start(ROOT, now)
        except FileExistsError:
            parser.error('Existing pilot preserved. Omit --start to report.')
    path = ROOT / 'pilot.json'
    if not path.exists():
        parser.error('No pilot has been started')
    config = json.loads(path.read_text(encoding='utf-8'))
    print(report(ROOT, config, now, args.days, args.out))


if __name__ == '__main__':
    main()
