# -*- coding: utf-8 -*-
"""每线程会话、可取消等待、HTTP/业务验证及风控退避。"""
import json
import random
import time
import requests
from .config import DEFAULTS, USER_AGENTS

INIT_URL = 'https://kyfw.12306.cn/otn/leftTicket/init'
REFERERS = {'queryG': INIT_URL, 'queryByTrainNo': 'https://kyfw.12306.cn/otn/czxx/init',
            'queryTicketPrice': INIT_URL}


class AntiBotError(Exception):
    pass


class FetchError(Exception):
    pass


class Non200Error(FetchError):
    """遇到非 HTTP 200 状态码，按策略立即暂停且不重试。"""


class Cancelled(Exception):
    """用户取消，不是失败。"""


def sleep(seconds, cancel_event=None):
    if cancel_event is not None:
        if cancel_event.wait(max(0, seconds)):
            raise Cancelled('已停止')
    else:
        time.sleep(max(0, seconds))


def _ready(wait_fn, cancel_event):
    if cancel_event and cancel_event.is_set():
        raise Cancelled('已停止')
    if wait_fn and not wait_fn():
        raise Cancelled('已停止')


def _initialize(sess, cfg, wait_fn, cancel_event):
    _ready(wait_fn, cancel_event)
    response = sess.get(INIT_URL, timeout=cfg['timeout'])
    if cfg.get('stop_on_non_200') and response.status_code != 200:
        raise Non200Error(f'初始化会话收到 HTTP {response.status_code}（非200），已立即暂停且不重试')
    response.raise_for_status()


def build_session(cfg=None, wait_fn=None, cancel_event=None):
    cfg = cfg or DEFAULTS
    sess = requests.Session()
    sess.headers.update({'User-Agent': random.choice(USER_AGENTS),
                         'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8'})
    try:
        _initialize(sess, cfg, wait_fn, cancel_event)
    except Exception:
        sess.close()
        raise
    return sess


def reinit_session(sess, cfg=None, wait_fn=None, cancel_event=None):
    sess.cookies.clear()
    _initialize(sess, cfg or DEFAULTS, wait_fn, cancel_event)


def _decode_text(response):
    return response.content.decode('utf-8', errors='replace').lstrip('\ufeff').strip()


def get_json(sess, url, params=None, cfg=None, kind='queryG', on_anti_bot=None,
             wait_fn=None, cancel_event=None):
    cfg = cfg or DEFAULTS
    last_exc = None
    reinitialized = False
    headers = {'Referer': REFERERS.get(kind, INIT_URL),
               'Accept': 'application/json, text/javascript, */*; q=0.01',
               'X-Requested-With': 'XMLHttpRequest'}
    for attempt in range(cfg['max_retries']):
        sleep(random.uniform(*cfg['request_delay']), cancel_event)
        _ready(wait_fn, cancel_event)
        try:
            response = sess.get(url, params=params, headers=headers, timeout=cfg['timeout'])
            if cfg.get('stop_on_non_200') and response.status_code != 200:
                raise Non200Error(f'{kind}: 收到 HTTP {response.status_code}（非200），已立即暂停且不重试')
            text = _decode_text(response)
            if response.status_code in (403, 429) or text.startswith('<') or not text:
                raise AntiBotError(f'风控/非JSON页: HTTP {response.status_code}')
            response.raise_for_status()
            try:
                payload = json.loads(text)
            except ValueError as exc:
                raise AntiBotError('JSON解析失败') from exc
            if not isinstance(payload, dict):
                raise FetchError('JSON顶层结构异常')
            if payload.get('status') is not True or payload.get('httpstatus', 200) != 200:
                raise FetchError(f'{kind}: 业务状态失败: {payload.get("messages", "")}')
            return payload
        except Non200Error:
            raise
        except AntiBotError as exc:
            last_exc = exc
            if on_anti_bot:
                on_anti_bot(str(exc))
            if not reinitialized:
                reinitialized = True
                try:
                    reinit_session(sess, cfg, wait_fn, cancel_event)
                except requests.RequestException:
                    pass
            if attempt + 1 < cfg['max_retries']:
                sleep((2 ** attempt) * 5 + random.uniform(0, 3), cancel_event)
        except (requests.RequestException, FetchError) as exc:
            if cancel_event and cancel_event.is_set():
                raise Cancelled('已停止') from exc
            last_exc = exc
            if attempt + 1 < cfg['max_retries']:
                sleep(2 ** attempt + random.uniform(0, 1), cancel_event)
    if cancel_event and cancel_event.is_set():
        raise Cancelled('已停止')
    raise FetchError(f'请求失败(重试{cfg["max_retries"]}次): {last_exc}')
