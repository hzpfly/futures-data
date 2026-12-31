#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WTI 原油 15 分钟抓取 + 中国交易所关键时点标注
=================================================
数据源 : 东方财富 NYMEX 原油主连 (CL00Y, secid=102.CL00Y)
         - 15 分钟 K 线 (push2his.eastmoney.com)
         - 实时快照    (push2.eastmoney.com)
         备用: 新浪财经 hf_CL (hq.sinajs.cn)
输出   : data/wti_15m.csv            合并后的 15 分钟 K 线（保留 60 天）
         data/latest.json          最近一次快照
         data/fetch_log.csv        每次抓取日志
         data/dashboard_data.json  看板数据
         dashboard.html            自包含看板（数据内嵌）
用法   : python wti_watch.py         抓取一次并重生成看板（自动确保本地静态服务在跑）
         非交易时段（国内交易所未开市）会直接输出 "SKIP market closed" 并跳过抓取
         python wti_watch.py --force 忽略交易时段检查，强制抓取一次
         python wti_watch.py --serve 仅启动本地静态服务 http://127.0.0.1:8765/
"""
from __future__ import annotations

import bisect
import csv
import functools
import http.server
import json
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA_DIR = BASE / "data"
DATA_DIR.mkdir(exist_ok=True)
CSV_PATH = DATA_DIR / "wti_15m.csv"
LOG_PATH = DATA_DIR / "fetch_log.csv"
STATE_PATH = DATA_DIR / "latest.json"
PAYLOAD_PATH = DATA_DIR / "dashboard_data.json"
HOLIDAY_PATH = BASE / "calendar" / "cn_holidays.json"
TEMPLATE_PATH = BASE / "templates" / "dashboard.html"
HTML_PATH = BASE / "dashboard.html"

SERVE_HOST = "127.0.0.1"
SERVE_PORT = 8765
DASHBOARD_URL = "http://%s:%d/dashboard.html" % (SERVE_HOST, SERVE_PORT)

CST = timezone(timedelta(hours=8))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
QUOTE_URL = ("https://push2.eastmoney.com/api/qt/stock/get?secid=102.CL00Y"
             "&fields=f43,f44,f45,f46,f47,f48,f57,f58,f60,f86,f169,f170")
KLINE_URL = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=102.CL00Y"
             "&klt=15&fqt=0&lmt=700&end=20500101"
             "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61")
SINA_URL = "https://hq.sinajs.cn/list=hf_CL"

# 中国期货交易所关键时点（北京时间）
# time, 事件, 分组(day/night/cffex), 图表标注(mark), 表格强调(key), 归属(day=当日日盘 / night=当日夜盘 / prev=前一日夜盘延续)
SCHEDULE = [
    ("01:00", "夜盘收盘 · 有色",          "night", False, False, "prev"),
    ("02:30", "夜盘收盘 · 贵金属/原油",   "night", True,  True,  "prev"),
    ("08:55", "日盘集合竞价",             "day",   False, False, "day"),
    ("09:00", "日盘开盘",                 "day",   True,  True,  "day"),
    ("09:30", "股指期货开盘",             "cffex", False, False, "day"),
    ("10:15", "上午小节休市",             "day",   False, False, "day"),
    ("10:30", "恢复交易",                 "day",   False, False, "day"),
    ("11:30", "上午收盘",                 "day",   False, True,  "day"),
    ("13:00", "股指期货午盘开盘",         "cffex", False, False, "day"),
    ("13:30", "商品午盘开盘",             "day",   False, True,  "day"),
    ("15:00", "日盘收盘 · 商品/股指",     "day",   True,  True,  "day"),
    ("15:15", "国债期货收盘",             "cffex", False, False, "day"),
    ("20:55", "夜盘集合竞价",             "night", False, False, "night"),
    ("21:00", "夜盘开盘",                 "night", True,  True,  "night"),
    ("23:00", "夜盘收盘 · 多数品种",      "night", False, False, "night"),
]
SHORT = {"09:00": "日盘开盘", "15:00": "日盘收盘", "21:00": "夜盘开盘", "02:30": "夜盘收盘"}


# --------------------------------------------------------------------------- #
# 网络
# --------------------------------------------------------------------------- #
def http_get(url: str, referer: str) -> bytes:
    """优先用系统 curl（东方财富 push2 对 Python 的 TLS 指纹不友好），失败回退 urllib。"""
    curl = shutil.which("curl") or shutil.which("curl.exe")
    if curl:
        try:
            p = subprocess.run(
                [curl, "-sS", "-L", "--compressed", "-m", "25",
                 "-A", UA, "-H", "Referer: " + referer, url],
                capture_output=True, timeout=45)
            if p.returncode == 0 and p.stdout:
                return p.stdout
        except Exception:
            pass
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read()


def _px(d: dict, key: str):
    v = d.get(key)
    if v in (None, "-", ""):
        return None
    try:
        return round(float(v) / 100.0, 2)
    except (TypeError, ValueError):
        return None


def _quote_from_sina() -> dict:
    raw = http_get(SINA_URL, "https://finance.sina.com.cn").decode("gbk", "replace")
    m = re.search(r'"([^"]*)"', raw)
    if not m:
        raise RuntimeError("sina: empty payload")
    f = m.group(1).split(",")
    price = float(f[0])
    prev = float(f[7]) if f[7] else None
    dt = datetime.strptime(f[12] + " " + f[6], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
    return {
        "source": "新浪财经", "price": price,
        "high": float(f[4]), "low": float(f[5]), "open": float(f[8]), "prev_settle": prev,
        "change": round(price - prev, 2) if prev else None,
        "pct": round((price - prev) / prev * 100, 2) if prev else None,
        "volume": None, "quote_ts": dt,
    }


def _quote_from_tencent() -> dict:
    raw = http_get("https://qt.gtimg.cn/q=hf_CL", "https://gu.qq.com/").decode("gbk", "replace")
    m = re.search(r'"([^"]*)"', raw)
    if not m:
        raise RuntimeError("tencent: empty payload")
    f = m.group(1).split(",")
    price = float(f[0])
    prev = float(f[7]) if len(f) > 7 and f[7] else None
    dt = datetime.strptime(f[12] + " " + f[6], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
    return {
        "source": "腾讯财经", "price": price,
        "high": float(f[4]), "low": float(f[5]), "open": float(f[8]), "prev_settle": prev,
        "change": round(price - prev, 2) if prev else None,
        "pct": round((price - prev) / prev * 100, 2) if prev else None,
        "volume": None, "quote_ts": dt,
    }


def _quote_from_eastmoney(host: str = "https://push2.eastmoney.com") -> dict:
    raw = http_get(host + "/api/qt/stock/get?secid=102.CL00Y"
                   "&fields=f43,f44,f45,f46,f47,f48,f57,f58,f60,f86,f169,f170",
                   "https://quote.eastmoney.com/").decode("utf-8", "replace")
    d = (json.loads(raw) or {}).get("data") or {}
    if d.get("f43") in (None, "-"):
        raise RuntimeError("eastmoney: no data")
    return {
        "source": "东方财富",
        "price": _px(d, "f43"), "high": _px(d, "f44"), "low": _px(d, "f45"),
        "open": _px(d, "f46"), "prev_settle": _px(d, "f60"),
        "change": _px(d, "f169"), "pct": _px(d, "f170"),
        "volume": int(d["f47"]) if d.get("f47") not in (None, "-") else None,
        "quote_ts": datetime.fromtimestamp(int(d["f86"]), CST),
    }


def fetch_quote() -> dict:
    """依次尝试 新浪 → 腾讯 → 东方财富(主站) → 东方财富(延时)，任一成功即返回。"""
    errs = []
    for name, fn in (("sina", _quote_from_sina), ("tencent", _quote_from_tencent),
                     ("eastmoney", _quote_from_eastmoney),
                     ("eastmoney-delay", lambda: _quote_from_eastmoney("https://push2delay.eastmoney.com"))):
        try:
            q = fn()
            if not q.get("price"):
                raise RuntimeError("no price")
            if q.get("volume") is None:
                try:
                    q["volume"] = _quote_from_eastmoney("https://push2delay.eastmoney.com").get("volume")
                except Exception:  # noqa: BLE001
                    pass
            return q
        except Exception as e:  # noqa: BLE001
            errs.append("%s: %s" % (name, e))
    raise RuntimeError("quote failed: " + "; ".join(errs))


def fetch_kline() -> list:
    raw = http_get(KLINE_URL, "https://quote.eastmoney.com/").decode("utf-8", "replace")
    j = json.loads(raw) or {}
    rows = ((j.get("data") or {}).get("klines")) or []
    bars = []
    for r in rows:
        p = r.split(",")
        try:
            bars.append({"t": p[0], "o": float(p[1]), "h": float(p[3]), "l": float(p[4]),
                         "c": float(p[2]), "v": int(float(p[5]))})
        except (ValueError, IndexError):
            continue
    if not bars:
        raise RuntimeError("kline empty: " + raw[:200])
    return bars


# --------------------------------------------------------------------------- #
# CSV 持久化
# --------------------------------------------------------------------------- #
def load_csv() -> dict:
    out = {}
    if CSV_PATH.exists():
        with CSV_PATH.open("r", encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                try:
                    out[row["time"]] = {
                        "t": row["time"], "o": float(row["open"]), "h": float(row["high"]),
                        "l": float(row["low"]), "c": float(row["close"]),
                        "v": int(float(row["volume"] or 0)),
                    }
                except Exception:  # noqa: BLE001
                    continue
    return out


def save_csv(bars: dict) -> dict:
    if bars:
        latest = max(bars)
        cutoff = (datetime.strptime(latest, "%Y-%m-%d %H:%M") - timedelta(days=60)).strftime("%Y-%m-%d %H:%M")
        bars = {k: v for k, v in bars.items() if k >= cutoff}
    tmp = CSV_PATH.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        for k in sorted(bars):
            b = bars[k]
            w.writerow([b["t"], "%.2f" % b["o"], "%.2f" % b["h"], "%.2f" % b["l"],
                        "%.2f" % b["c"], b["v"]])
    tmp.replace(CSV_PATH)
    return bars


def append_log(row: dict) -> None:
    new = not LOG_PATH.exists()
    with LOG_PATH.open("a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["fetched_at", "quote_time", "price", "bars", "ok", "note"])
        w.writerow(row)


# --------------------------------------------------------------------------- #
# 中国期货交易日历（简化：周一至周五，剔除法定节假日）
# --------------------------------------------------------------------------- #
def load_holidays() -> set:
    try:
        raw = json.loads(HOLIDAY_PATH.read_text(encoding="utf-8"))
        return {date.fromisoformat(s) for s in raw.get("weekday_holidays", [])}
    except Exception:  # noqa: BLE001
        return set()


def is_trading_day(d: date, holidays: set) -> bool:
    return d.weekday() < 5 and d not in holidays


def night_exists(n: date, holidays: set) -> bool:
    """n 日晚间是否有夜盘：n 为交易日，且次日不是法定节假日（周五夜盘照常，延续到周六凌晨）。"""
    if not is_trading_day(n, holidays):
        return False
    nxt = n + timedelta(days=1)
    if nxt.weekday() < 5 and nxt in holidays:
        return False
    return True


def session_open(dt: datetime, holidays: set) -> bool:
    """dt（北京时间）是否处于中国期货交易所交易时段（含集合竞价，不含节假日）。

    - 日盘：交易日 08:55–11:30、13:00–15:15（含中金所股指 13:00 开盘、国债 15:15 收盘）
    - 夜盘：night_exists(d) 的 20:55–23:59，以及次日 00:00–02:30（前一日夜盘延续）
    """
    d, t = dt.date(), dt.time()
    if is_trading_day(d, holidays):
        if dtime(8, 55) <= t <= dtime(11, 30) or dtime(13, 0) <= t <= dtime(15, 15):
            return True
    if night_exists(d, holidays) and t >= dtime(20, 55):
        return True
    if night_exists(d - timedelta(days=1), holidays) and t <= dtime(2, 30):
        return True
    return False


# --------------------------------------------------------------------------- #
# 关键时点
# --------------------------------------------------------------------------- #
def to_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def lookup_price(dt: datetime, bar_times: list, bars: dict):
    """返回 (price, approx)。15 分钟 K 线时间戳为 K 线结束时间，收盘价≈该时点价。"""
    key = dt.strftime("%Y-%m-%d %H:%M")
    if key in bars:
        return bars[key]["c"], False
    i = bisect.bisect_right(bar_times, key) - 1
    if i >= 0:
        try:
            bt = datetime.strptime(bar_times[i], "%Y-%m-%d %H:%M").replace(tzinfo=CST)
        except ValueError:
            return None, False
        if timedelta(0) <= (dt - bt) <= timedelta(minutes=60):
            return bars[bar_times[i]]["c"], True
    return None, False


def build_keypoints(dates, bars, bar_times, holidays, now):
    kps = []
    prev_price = None
    for d in dates:
        for tstr, label, group, mark, key, anchor in SCHEDULE:
            if anchor == "prev":
                valid = night_exists(d - timedelta(days=1), holidays)
            elif anchor == "night":
                valid = night_exists(d, holidays)
            else:
                valid = is_trading_day(d, holidays)
            if not valid:
                continue
            hh, mm = int(tstr[:2]), int(tstr[3:5])
            dt = datetime.combine(d, dtime(hh, mm)).replace(tzinfo=CST)
            price, approx = lookup_price(dt, bar_times, bars)
            delta = pct = None
            if price is not None and prev_price:
                delta = round(price - prev_price, 2)
                pct = round(delta / prev_price * 100, 2)
            kps.append({
                "dt": dt.strftime("%Y-%m-%d %H:%M"),
                "date": d.isoformat(), "time": tstr,
                "label": label, "short": SHORT.get(tstr, ""),
                "group": group, "mark": mark, "key": key,
                "ts": to_ms(dt),
                "price": price, "approx": bool(approx),
                "delta": delta, "pct": pct,
                "status": "past" if dt <= now else "pending",
            })
            if price is not None:
                prev_price = price
    return kps


def build_sessions(dates, holidays):
    out = []

    def add(d1, h1, m1, d2, h2, m2, kind):
        a = datetime.combine(d1, dtime(h1, m1)).replace(tzinfo=CST)
        b = datetime.combine(d2, dtime(h2, m2)).replace(tzinfo=CST)
        out.append({"start": to_ms(a), "end": to_ms(b), "kind": kind})

    for d in dates:
        if is_trading_day(d, holidays):
            add(d, 9, 0, d, 15, 0, "day")
        if night_exists(d, holidays):
            add(d, 21, 0, d + timedelta(days=1), 2, 30, "night")
    out.sort(key=lambda s: s["start"])
    return out


# --------------------------------------------------------------------------- #
# 看板数据
# --------------------------------------------------------------------------- #
def next_fetch_time(now: datetime) -> datetime:
    base = now.replace(minute=0, second=0, microsecond=0)
    for m in (1, 16, 31, 46):
        cand = base + timedelta(minutes=m)
        if cand > now:
            return cand
    return base + timedelta(hours=1, minutes=1)


def build_payload(now, quote, bars, holidays=None) -> dict:
    if holidays is None:
        holidays = load_holidays()
    today = now.date()
    bar_times = sorted(bars)
    bar_dates = sorted({date.fromisoformat(k[:10]) for k in bars if len(k) >= 10})

    dates_all = sorted(set(bar_dates) | {today + timedelta(days=i) for i in range(0, 6)})
    dates_keep = [d for d in dates_all if d >= today - timedelta(days=6)]

    kps = build_keypoints(dates_keep, bars, bar_times, holidays, now)
    sessions = build_sessions(dates_keep, holidays)

    since = (today - timedelta(days=6)).isoformat()
    out_bars = []
    for k in bar_times:
        if k[:10] < since:
            continue
        b = bars[k]
        ts = to_ms(datetime.strptime(k, "%Y-%m-%d %H:%M").replace(tzinfo=CST))
        out_bars.append({"t": b["t"], "ts": ts, "o": b["o"], "h": b["h"],
                         "l": b["l"], "c": b["c"], "v": b["v"]})

    if not is_trading_day(today, holidays):
        notice = "今日（%s）非中国期货交易日，国内休市" % today.strftime("%m-%d")
    elif not night_exists(today, holidays):
        notice = "今晚（%s）无夜盘 —— 下一交易日为法定节假日" % today.strftime("%m-%d")
    else:
        notice = ""

    next_kp = next(({"dt": k["dt"], "label": k["label"]} for k in kps if k["status"] == "pending"), None)

    meta = {
        "name": "WTI 原油（NYMEX 主力连续）",
        "code": "CL00Y",
        "source": quote.get("source", ""),
        "updated": now.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_ts": to_ms(now),
        "quote_time": quote["quote_ts"].strftime("%Y-%m-%d %H:%M:%S") if quote.get("quote_ts") else "",
        "price": quote.get("price"), "change": quote.get("change"), "pct": quote.get("pct"),
        "open": quote.get("open"), "high": quote.get("high"), "low": quote.get("low"),
        "prev_settle": quote.get("prev_settle"), "volume": quote.get("volume"),
        "currency": "美元/桶",
        "today": today.isoformat(),
        "today_trading": is_trading_day(today, holidays),
        "night_exists_today": night_exists(today, holidays),
        "notice": notice,
        "next_kp": next_kp,
        "next_fetch": next_fetch_time(now).strftime("%H:%M"),
        "url": DASHBOARD_URL,
    }
    return {"meta": meta, "bars": out_bars, "keypoints": kps, "sessions": sessions}


def render_html(payload: dict) -> None:
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    html = tpl.replace("__PAYLOAD_JSON__", data)
    tmp = HTML_PATH.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(HTML_PATH)


def atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------- #
# 本地静态服务（让 FtAi 内置浏览器中的看板也能自动刷新）
# --------------------------------------------------------------------------- #
class _NoCacheHandler(http.server.SimpleHTTPRequestHandler):
    """静态文件处理器：禁用缓存，接口请求不打日志。"""

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        super().end_headers()

    def log_message(self, format, *args):  # noqa: A002
        pass


def serve() -> None:
    """前台运行本地静态服务，仅监听 127.0.0.1。"""
    handler = functools.partial(_NoCacheHandler, directory=str(BASE))
    with http.server.ThreadingHTTPServer((SERVE_HOST, SERVE_PORT), handler) as httpd:
        httpd.serve_forever()


def server_alive(timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((SERVE_HOST, SERVE_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_server() -> bool:
    """本地静态服务未运行时，后台启动一个独立进程（脱离当前进程，抓取结束后继续存活）。"""
    if server_alive():
        return True
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--serve"],
            cwd=str(BASE), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags, close_fds=True,
        )
    except Exception:  # noqa: BLE001
        return False
    for _ in range(20):
        time.sleep(0.15)
        if server_alive():
            return True
    return False


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> int:
    if "--serve" in sys.argv:
        serve()
        return 0

    now = datetime.now(CST)
    if "--force" not in sys.argv:
        try:
            if not session_open(now, load_holidays()):
                print("SKIP market closed %s" % now.strftime("%Y-%m-%d %H:%M"))
                return 0
        except Exception:  # noqa: BLE001
            pass

    fetched_at = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        quote = fetch_quote()
        new_bars = fetch_kline()
    except Exception as e:  # noqa: BLE001
        try:
            append_log([fetched_at, "", "", 0, 0, str(e)[:200]])
        except Exception:  # noqa: BLE001
            pass
        sys.stderr.write("fetch failed: %s\n" % e)
        return 1

    merged = load_csv()
    for b in new_bars:
        merged[b["t"]] = b
    merged = save_csv(merged)

    payload = build_payload(now, quote, merged)
    atomic_write_json(PAYLOAD_PATH, payload)
    atomic_write_json(STATE_PATH, {
        "updated": payload["meta"]["updated"],
        "price": payload["meta"]["price"],
        "change": payload["meta"]["change"],
        "pct": payload["meta"]["pct"],
        "quote_time": payload["meta"]["quote_time"],
        "source": payload["meta"]["source"],
        "bars": len(merged),
    })
    render_html(payload)

    try:
        ensure_server()
    except Exception:  # noqa: BLE001
        pass

    append_log([fetched_at, payload["meta"]["quote_time"], payload["meta"]["price"],
                len(merged), 1, quote.get("source", "")])
    return 0


if __name__ == "__main__":
    sys.exit(main())
