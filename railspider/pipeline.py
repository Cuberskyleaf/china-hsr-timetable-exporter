# -*- coding: utf-8 -*-
"""CLI与GUI共用的采集、质量汇总和导出入口。"""
import threading

from . import matrix
from .crawl import Crawler, build_city_tasks

STATUS_TEXT = {'done': '完成', 'partial': '部分完成', 'stopped': '已停止',
               'failed': '失败', 'error': '失败', 'review': '待核查', 'pending': '待办'}


def collect(db, index, cfg, date, from_cities, to_cities, mode='城市对', want_prices=True,
            from_label=None, to_label=None, refresh=False, cancel_event=None,
            on_progress=None, on_status=None):
    event = cancel_event if cancel_event is not None else threading.Event()
    tasks = build_city_tasks(from_cities, to_cities)
    run_id = db.start_run([date], {'mode': mode, 'from_cities': from_cities,
        'to_cities': to_cities, 'tasks': tasks, 'prices_requested': want_prices, 'refresh': refresh})
    crawler = None
    stages = {}
    error = None
    try:
        crawler = Crawler(db, index, cfg)
        common = {'workers': cfg['workers'], 'on_progress': on_progress,
                  'cancel_event': event, 'on_status': on_status, 'refresh': refresh}
        try:
            if on_status:
                on_status('阶段1：城市对班次')
            stages['corridor'] = crawler.crawl_corridors(date, tasks, **common)
            if not event.is_set():
                if on_status:
                    on_status('阶段2：车次时刻表')
                stages['stops'] = crawler.crawl_stops(date, tasks=tasks,
                    train_classes=cfg['train_classes'], **common)
            if want_prices and not event.is_set():
                if on_status:
                    on_status('阶段3：分席别票价')
                stages['prices'] = crawler.crawl_prices(date, tasks=tasks,
                    train_classes=cfg['train_classes'], **common)
        except KeyboardInterrupt:
            event.set()
        quality = db.quality_summary(date, tasks, cfg['train_classes'], want_prices)
        states = db.city_states(date, tasks)
        status = 'stopped' if event.is_set() else quality['status']
        if status == 'partial' and tasks and not any(s['has_success'] for s in states.values()):
            status = 'failed'
        if on_status:
            on_status('正在导出四表Excel')
        path = matrix.export_city_excel(db, date, from_cities, to_cities,
            cfg['train_classes'], cfg['export_dir'], mode, from_label, to_label,
            tasks=tasks, want_prices=want_prices)
        result = {'status': status, 'quality': quality, 'stages': stages, 'path': path, 'run_id': run_id}
        db.finish_run(run_id, status, result)
        return result
    except Exception as exc:
        error = str(exc)
        db.finish_run(run_id, 'error', {'stages': stages}, error)
        raise
    finally:
        if crawler is not None:
            crawler.close()


def describe(result):
    quality = result['quality']
    lines = [f'采集状态：{STATUS_TEXT[result["status"]]}']
    for phase, label in [('corridor', '城市对'), ('stops', '时刻表'), ('prices', '票价')]:
        stats = quality['stages'][phase]
        if phase == 'prices' and not quality['prices_requested']:
            lines.append('票价：未开启')
        else:
            lines.append(label + '：' + '，'.join(f'{STATUS_TEXT.get(k, k)} {v}' for k, v in stats.items()))
    lines.append(f'历史来源未知 {quality["legacy_unknown"]}；质量问题 {quality["quality_issues"]}')
    lines.append('导出：' + result['path'])
    if result['status'] != 'done':
        lines.append('失败和待办可重跑续采；历史来源未知可选择重新采集当前范围。')
    return '\n'.join(lines)
