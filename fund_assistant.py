from __future__ import annotations

import argparse
import csv
import datetime as dt
import email.utils
import html
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


APP_NAME = "多账户基金微信投研助手"
SLOT_NAMES = {
    "noon": "11:35 午盘总结",
    "tail": "14:20 尾盘分析",
    "night": "22:00 收盘复盘",
}
POSITIVE_WORDS = ("利好", "增长", "上调", "突破", "新品", "回购", "扩产", "中标", "放量", "政策支持")
NEGATIVE_WORDS = ("利空", "下调", "亏损", "监管", "制裁", "暴跌", "减持", "调查", "风险", "不及预期")


def to_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        if isinstance(value, float) and math.isnan(value):
            return default
        return float(value)
    text = str(value).strip().replace(",", "").replace("%", "")
    if not text or text in {"-", "--", "None", "null"}:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def pct_to_ratio(value: Any, default: Optional[float] = None) -> Optional[float]:
    number = to_float(value, default)
    if number is None:
        return default
    return number / 100 if abs(number) > 1 else number


def pct_text(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return "未获取"
    return f"{value:+.{digits}f}%"


def ratio_text(value: Optional[float], digits: int = 1) -> str:
    if value is None:
        return "未获取"
    return f"{value * 100:.{digits}f}%"


def money_text(value: Optional[float]) -> str:
    if value is None:
        return "未获取"
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 100_000_000:
        return f"{sign}{value / 100_000_000:.2f}亿"
    if value >= 10_000:
        return f"{sign}{value / 10_000:.2f}万"
    return f"{sign}{value:.2f}"


def first(row: Dict[str, Any], *names: str, default: str = "") -> str:
    for name in names:
        if name in row and str(row[name]).strip() != "":
            return str(row[name]).strip()
    return default


def chunked(values: List[str], size: int) -> Iterable[List[str]]:
    for i in range(0, len(values), size):
        yield values[i : i + size]


def mean(values: Iterable[Optional[float]]) -> Optional[float]:
    clean = [v for v in values if v is not None]
    if not clean:
        return None
    return sum(clean) / len(clean)


def now_local() -> dt.datetime:
    return dt.datetime.now()


def parse_dt(value: str) -> Optional[dt.datetime]:
    if not value:
        return None
    text = value.strip()
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is not None:
            return parsed.astimezone().replace(tzinfo=None)
        return parsed
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(text)
        if parsed.tzinfo is not None:
            return parsed.astimezone().replace(tzinfo=None)
        return parsed
    except Exception:
        return None


def safe_filename(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]+", "_", value).strip("_")


def resolve_path(config_path: Path, raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (config_path.parent / path).resolve()


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


class HttpClient:
    def __init__(self, timeout: int = 6, offline: bool = False) -> None:
        self.timeout = timeout
        self.offline = offline
        self.errors: List[str] = []

    def get_text(self, url: str, headers: Optional[Dict[str, str]] = None) -> Optional[str]:
        if self.offline:
            return None
        req_headers = {
            "User-Agent": "Mozilla/5.0 fund-assistant/1.0",
            "Accept": "*/*",
        }
        if headers:
            req_headers.update(headers)
        request = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                raw = response.read()
                try:
                    return raw.decode(charset, errors="replace")
                except LookupError:
                    for fallback in ("utf-8", "gb18030"):
                        try:
                            return raw.decode(fallback, errors="replace")
                        except LookupError:
                            continue
                    return raw.decode("utf-8", errors="replace")
        except Exception as exc:
            self.errors.append(f"{url} -> {exc}")
            return None

    def get_json(self, url: str, headers: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
        text = self.get_text(url, headers=headers)
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            self.errors.append(f"{url} -> JSON解析失败: {exc}")
            return None

    def post_json(self, url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Optional[str]:
        if self.offline:
            return None
        req_headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "fund-assistant/1.0"}
        if headers:
            req_headers.update(headers)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                return response.read().decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            self.errors.append(f"{url} -> HTTP {exc.code}: {body[:200]}")
            return None
        except Exception as exc:
            self.errors.append(f"{url} -> {exc}")
            return None


@dataclass
class Holding:
    account: str
    fund_code: str
    fund_name: str
    board: str
    cost_amount: float
    shares: Optional[float] = None
    cost_nav: Optional[float] = None
    current_nav: Optional[float] = None
    stop_loss_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None


@dataclass
class EnrichedHolding:
    base: Holding
    nav: Optional[float]
    estimate_pct: Optional[float]
    estimate_time: str
    current_amount: float
    pnl: float
    pnl_pct: Optional[float]
    weight: float = 0.0
    action_tag: str = ""


@dataclass
class Quote:
    secid: str
    code: str
    name: str
    price: Optional[float]
    pct: Optional[float]
    change: Optional[float]
    volume: Optional[float]
    amount: Optional[float]
    high: Optional[float]
    low: Optional[float]
    open: Optional[float]
    preclose: Optional[float]


@dataclass
class KLine:
    date: str
    open: Optional[float]
    close: Optional[float]
    high: Optional[float]
    low: Optional[float]
    volume: Optional[float]
    amount: Optional[float]
    pct: Optional[float]


@dataclass
class NewsItem:
    title: str
    source: str = ""
    published_at: Optional[dt.datetime] = None
    url: str = ""
    summary: str = ""

    def text(self) -> str:
        return f"{self.title} {self.summary}"


class EastMoneyProvider:
    def __init__(self, http: HttpClient) -> None:
        self.http = http
        self._sector_cache: Optional[List[Dict[str, Any]]] = None

    def quotes(self, secids: List[str]) -> Dict[str, Quote]:
        secids = [s.strip() for s in secids if s and s.strip()]
        output: Dict[str, Quote] = {}
        if not secids:
            return output
        fields = "f12,f13,f14,f2,f3,f4,f5,f6,f15,f16,f17,f18"
        for batch in chunked(list(dict.fromkeys(secids)), 80):
            params = urllib.parse.urlencode(
                {
                    "fltt": "2",
                    "invt": "2",
                    "fields": fields,
                    "secids": ",".join(batch),
                }
            )
            url = f"https://push2.eastmoney.com/api/qt/ulist.np/get?{params}"
            payload = self.http.get_json(url)
            rows = (((payload or {}).get("data") or {}).get("diff") or [])
            for item in rows:
                market = str(item.get("f13", "")).strip()
                code = str(item.get("f12", "")).strip()
                secid = f"{market}.{code}" if market and code else code
                quote = Quote(
                    secid=secid,
                    code=code,
                    name=str(item.get("f14") or code),
                    price=to_float(item.get("f2")),
                    pct=to_float(item.get("f3")),
                    change=to_float(item.get("f4")),
                    volume=to_float(item.get("f5")),
                    amount=to_float(item.get("f6")),
                    high=to_float(item.get("f15")),
                    low=to_float(item.get("f16")),
                    open=to_float(item.get("f17")),
                    preclose=to_float(item.get("f18")),
                )
                output[secid] = quote
                output[code] = quote
        return output

    def klines(self, secid: str, limit: int = 30) -> List[KLine]:
        if not secid:
            return []
        params = urllib.parse.urlencode(
            {
                "secid": secid,
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                "klt": "101",
                "fqt": "1",
                "beg": "20200101",
                "end": "20500101",
                "lmt": str(limit),
            }
        )
        url = f"https://push2his.eastmoney.com/api/qt/stock/kline/get?{params}"
        payload = self.http.get_json(url)
        rows = (((payload or {}).get("data") or {}).get("klines") or [])
        output: List[KLine] = []
        for raw in rows:
            parts = str(raw).split(",")
            if len(parts) < 11:
                continue
            output.append(
                KLine(
                    date=parts[0],
                    open=to_float(parts[1]),
                    close=to_float(parts[2]),
                    high=to_float(parts[3]),
                    low=to_float(parts[4]),
                    volume=to_float(parts[5]),
                    amount=to_float(parts[6]),
                    pct=to_float(parts[8]),
                )
            )
        return output

    def fund_estimates(self, codes: List[str]) -> Dict[str, Dict[str, Any]]:
        output: Dict[str, Dict[str, Any]] = {}
        for code in sorted(set(c for c in codes if c)):
            url = f"https://fundgz.1234567.com.cn/js/{code}.js?rt={int(time.time() * 1000)}"
            text = self.http.get_text(url, headers={"Referer": f"https://fund.eastmoney.com/{code}.html"})
            if not text:
                continue
            match = re.search(r"jsonpgz\((\{.*\})\)", text)
            if not match:
                continue
            try:
                item = json.loads(match.group(1))
            except json.JSONDecodeError:
                continue
            output[code] = {
                "name": item.get("name") or code,
                "nav_date": item.get("jzrq") or "",
                "last_nav": to_float(item.get("dwjz")),
                "estimated_nav": to_float(item.get("gsz")),
                "estimate_pct": to_float(item.get("gszzl")),
                "estimate_time": item.get("gztime") or "",
            }
        return output

    def market_stats(self) -> Dict[str, Any]:
        fields = "f12,f14,f2,f3,f6"
        rows: List[Dict[str, Any]] = []
        page_size = 200
        total = None
        for page in range(1, 40):
            params = urllib.parse.urlencode(
                {
                    "pn": str(page),
                    "pz": str(page_size),
                    "po": "1",
                    "np": "1",
                    "fltt": "2",
                    "invt": "2",
                    "fid": "f12",
                    "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
                    "fields": fields,
                }
            )
            url = f"https://push2.eastmoney.com/api/qt/clist/get?{params}"
            payload = self.http.get_json(url)
            data = (payload or {}).get("data") or {}
            page_rows = data.get("diff") or []
            if total is None:
                total = to_float(data.get("total"), 0) or 0
            rows.extend(page_rows)
            if not page_rows or len(rows) >= total:
                break
        advancers = decliners = unchanged = up_limit = down_limit = 0
        total_amount = 0.0
        for item in rows:
            pct = to_float(item.get("f3"))
            amount = to_float(item.get("f6"), 0.0) or 0.0
            total_amount += amount
            if pct is None:
                continue
            if pct > 0:
                advancers += 1
            elif pct < 0:
                decliners += 1
            else:
                unchanged += 1
            if pct >= 9.8:
                up_limit += 1
            if pct <= -9.8:
                down_limit += 1
        return {
            "total": len(rows),
            "advancers": advancers,
            "decliners": decliners,
            "unchanged": unchanged,
            "up_limit": up_limit,
            "down_limit": down_limit,
            "amount": total_amount or None,
        }

    def sector_list(self) -> List[Dict[str, Any]]:
        if self._sector_cache is not None:
            return self._sector_cache
        output: List[Dict[str, Any]] = []
        for fs, kind in (("m:90+t:2", "行业"), ("m:90+t:3", "概念")):
            params = urllib.parse.urlencode(
                {
                    "pn": "1",
                    "pz": "500",
                    "po": "1",
                    "np": "1",
                    "fltt": "2",
                    "invt": "2",
                    "fid": "f3",
                    "fs": fs,
                    "fields": "f12,f14,f2,f3,f6",
                }
            )
            url = f"https://push2.eastmoney.com/api/qt/clist/get?{params}"
            payload = self.http.get_json(url)
            rows = (((payload or {}).get("data") or {}).get("diff") or [])
            for item in rows:
                code = str(item.get("f12") or "").strip()
                name = str(item.get("f14") or code).strip()
                if not code:
                    continue
                output.append(
                    {
                        "secid": f"90.{code}",
                        "code": code,
                        "name": name,
                        "kind": kind,
                        "pct": to_float(item.get("f3")),
                        "amount": to_float(item.get("f6")),
                    }
                )
        self._sector_cache = output
        return output

    def sector_ranking(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        sectors = [s for s in self.sector_list() if s.get("pct") is not None]
        sectors.sort(key=lambda item: item["pct"], reverse=True)
        return sectors[:5], list(reversed(sectors[-5:])) if sectors else []

    def match_sector(self, board_name: str, keywords: List[str]) -> Optional[Dict[str, Any]]:
        candidates = self.sector_list()
        terms = [board_name] + [k for k in keywords if k]
        best: Optional[Tuple[int, Dict[str, Any]]] = None
        for sector in candidates:
            name = sector["name"]
            score = 0
            for term in terms:
                if not term:
                    continue
                if name == term:
                    score += 100
                elif term in name or name in term:
                    score += 40
            if score and (best is None or score > best[0]):
                best = (score, sector)
        return best[1] if best else None


class YahooProvider:
    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def quotes(self, symbols: List[Dict[str, str]]) -> List[Dict[str, Any]]:
        output: List[Dict[str, Any]] = []
        for item in symbols:
            symbol = item.get("symbol", "").strip()
            if not symbol:
                continue
            encoded = urllib.parse.quote(symbol, safe="")
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?range=1d&interval=5m"
            payload = self.http.get_json(url)
            result = ((((payload or {}).get("chart") or {}).get("result") or [None])[0] or {})
            meta = result.get("meta") or {}
            price = to_float(meta.get("regularMarketPrice"))
            prev = to_float(meta.get("chartPreviousClose") or meta.get("previousClose"))
            pct = ((price - prev) / prev * 100) if price is not None and prev else None
            output.append(
                {
                    "name": item.get("name") or symbol,
                    "symbol": symbol,
                    "price": price,
                    "pct": pct,
                    "time": meta.get("regularMarketTime"),
                }
            )
        return output


class NewsProvider:
    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def load(self, config: Dict[str, Any], config_path: Path, keywords: List[str]) -> List[NewsItem]:
        items: List[NewsItem] = []
        manual_path = resolve_path(config_path, config.get("paths", {}).get("manual_news_json", "news.example.json"))
        for raw in read_json(manual_path, []) or []:
            items.append(
                NewsItem(
                    title=str(raw.get("title") or "").strip(),
                    source=str(raw.get("source") or "手动新闻").strip(),
                    published_at=parse_dt(str(raw.get("published_at") or "")),
                    url=str(raw.get("url") or "").strip(),
                    summary=str(raw.get("summary") or "").strip(),
                )
            )
        for url in config.get("news_sources", []):
            items.extend(self._rss_items(url))
        return self._filter(items, keywords)

    def _rss_items(self, url: str) -> List[NewsItem]:
        text = self.http.get_text(url)
        if not text:
            return []
        try:
            root = ET.fromstring(text.encode("utf-8"))
        except ET.ParseError:
            return []
        output: List[NewsItem] = []
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub = parse_dt(item.findtext("pubDate") or item.findtext("date") or "")
            desc = re.sub("<[^>]+>", "", item.findtext("description") or "").strip()
            source = urllib.parse.urlparse(url).netloc
            if title:
                output.append(NewsItem(title=html.unescape(title), source=source, published_at=pub, url=link, summary=html.unescape(desc)))
        atom_ns = {"a": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//a:entry", atom_ns):
            title = "".join(entry.findtext("a:title", default="", namespaces=atom_ns)).strip()
            link_el = entry.find("a:link", atom_ns)
            link = link_el.attrib.get("href", "") if link_el is not None else ""
            pub = parse_dt(entry.findtext("a:updated", default="", namespaces=atom_ns) or entry.findtext("a:published", default="", namespaces=atom_ns))
            summary = entry.findtext("a:summary", default="", namespaces=atom_ns)
            source = urllib.parse.urlparse(url).netloc
            if title:
                output.append(NewsItem(title=html.unescape(title), source=source, published_at=pub, url=link, summary=html.unescape(summary)))
        return output

    def _filter(self, items: List[NewsItem], keywords: List[str]) -> List[NewsItem]:
        cutoff = now_local() - dt.timedelta(hours=24)
        filtered: List[NewsItem] = []
        seen = set()
        for item in items:
            if not item.title or item.title in seen:
                continue
            seen.add(item.title)
            if item.published_at and item.published_at < cutoff:
                continue
            text = item.text()
            if keywords and not any(keyword and keyword in text for keyword in keywords):
                continue
            filtered.append(item)
        filtered.sort(key=lambda item: item.published_at or dt.datetime.min, reverse=True)
        return filtered[:12]


def load_config(config_path: Path) -> Dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_holdings(config: Dict[str, Any], config_path: Path) -> List[Holding]:
    path = resolve_path(config_path, config.get("paths", {}).get("holdings_csv", "holdings.csv"))
    if not path.exists():
        raise FileNotFoundError(f"未找到持仓文件: {path}")
    holdings: List[Holding] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            fund_code = first(row, "fund_code", "基金代码").zfill(6)
            if not fund_code or fund_code == "000000":
                continue
            cost_amount = to_float(first(row, "cost_amount", "成本金额", "投入金额"), 0.0) or 0.0
            cost_nav = to_float(first(row, "cost_nav", "成本净值"))
            shares = to_float(first(row, "shares", "份额"))
            if shares is None and cost_amount and cost_nav:
                shares = cost_amount / cost_nav
            holdings.append(
                Holding(
                    account=first(row, "account", "账户", default="默认账户"),
                    fund_code=fund_code,
                    fund_name=first(row, "fund_name", "基金名称", default=fund_code),
                    board=first(row, "board", "板块", default="未分类"),
                    cost_amount=cost_amount,
                    shares=shares,
                    cost_nav=cost_nav,
                    current_nav=to_float(first(row, "current_nav", "当前净值")),
                    stop_loss_pct=pct_to_ratio(first(row, "stop_loss_pct", "止损比例")),
                    take_profit_pct=pct_to_ratio(first(row, "take_profit_pct", "止盈比例")),
                )
            )
    return holdings


def enrich_holdings(config: Dict[str, Any], holdings: List[Holding], estimates: Dict[str, Dict[str, Any]]) -> List[EnrichedHolding]:
    risk = config.get("risk", {})
    default_stop = pct_to_ratio(risk.get("default_stop_loss_pct", -8), -0.08)
    default_take = pct_to_ratio(risk.get("default_take_profit_pct", 15), 0.15)
    output: List[EnrichedHolding] = []
    total = 0.0
    for holding in holdings:
        estimate = estimates.get(holding.fund_code, {})
        nav = estimate.get("estimated_nav") or holding.current_nav or estimate.get("last_nav") or holding.cost_nav
        if nav is not None and holding.shares:
            current_amount = holding.shares * nav
        elif nav is not None and holding.cost_nav:
            current_amount = holding.cost_amount * nav / holding.cost_nav
        else:
            current_amount = holding.cost_amount
        pnl = current_amount - holding.cost_amount
        pnl_pct = pnl / holding.cost_amount if holding.cost_amount else None
        stop_line = holding.stop_loss_pct if holding.stop_loss_pct is not None else default_stop
        take_line = holding.take_profit_pct if holding.take_profit_pct is not None else default_take
        action_tag = ""
        if pnl_pct is not None and stop_line is not None and pnl_pct <= stop_line:
            action_tag = "触及止损线"
        elif pnl_pct is not None and take_line is not None and pnl_pct >= take_line:
            action_tag = "达到止盈观察线"
        enriched = EnrichedHolding(
            base=holding,
            nav=nav,
            estimate_pct=estimate.get("estimate_pct"),
            estimate_time=estimate.get("estimate_time") or "",
            current_amount=current_amount,
            pnl=pnl,
            pnl_pct=pnl_pct,
            action_tag=action_tag,
        )
        total += current_amount
        output.append(enriched)
    for item in output:
        item.weight = item.current_amount / total if total else 0.0
    return output


def quote_levels(quote: Optional[Quote], klines: List[KLine]) -> Dict[str, Any]:
    latest = quote.price if quote and quote.price is not None else (klines[-1].close if klines else None)
    usable = [k for k in klines if k.high is not None and k.low is not None and k.close is not None]
    last5 = usable[-5:]
    last10 = usable[-10:]
    support = min((k.low for k in last5), default=None)
    pressure = max((k.high for k in last5), default=None)
    ma5 = mean(k.close for k in last5)
    ma10 = mean(k.close for k in last10)
    prev_amounts = [k.amount for k in usable[-6:-1] if k.amount is not None]
    avg5_amount = mean(prev_amounts)
    volume_ratio = quote.amount / avg5_amount if quote and quote.amount is not None and avg5_amount else None
    if latest is None:
        tech = "未获取"
    elif support is not None and latest < support:
        tech = "跌破近5日支撑"
    elif ma10 is not None and latest < ma10:
        tech = "低于10日线"
    elif ma5 is not None and latest >= ma5:
        tech = "站稳5日线"
    else:
        tech = "区间震荡"
    return {
        "latest": latest,
        "support": support,
        "pressure": pressure,
        "ma5": ma5,
        "ma10": ma10,
        "volume_ratio": volume_ratio,
        "tech": tech,
    }


def market_mood(stats: Dict[str, Any]) -> str:
    adv = stats.get("advancers") or 0
    dec = stats.get("decliners") or 0
    up_limit = stats.get("up_limit") or 0
    down_limit = stats.get("down_limit") or 0
    ratio = adv / dec if dec else (99 if adv else 1)
    if ratio >= 1.4 and up_limit >= down_limit:
        return "偏积极"
    if ratio <= 0.8 or down_limit > up_limit:
        return "偏谨慎"
    return "中性"


def market_score(stats: Dict[str, Any]) -> int:
    mood = market_mood(stats)
    if mood == "偏积极":
        return 1
    if mood == "偏谨慎":
        return -1
    return 0


def sentiment_from_news(items: List[NewsItem]) -> Tuple[str, int]:
    score = 0
    for item in items[:3]:
        text = item.text()
        if any(word in text for word in POSITIVE_WORDS):
            score += 1
        if any(word in text for word in NEGATIVE_WORDS):
            score -= 1
    if score > 0:
        return "偏利好", score
    if score < 0:
        return "偏利空", score
    return "中性", 0


def volume_status(ratio: Optional[float], slot: str, current_amount: Optional[float], noon_amount: Optional[float]) -> str:
    if slot == "tail" and current_amount is not None and noon_amount:
        tail_ratio = current_amount / noon_amount
        if tail_ratio >= 1.35:
            return "较上午放大"
        if tail_ratio <= 1.15:
            return "较上午偏弱"
        return "较上午平稳"
    if ratio is None:
        return "未获取"
    if ratio >= 1.1:
        return "放量"
    if ratio <= 0.75:
        return "缩量"
    return "量能平稳"


def board_weight(board_name: str, codes: List[str], holdings: List[EnrichedHolding]) -> float:
    total = sum(item.current_amount for item in holdings)
    if not total:
        return 0.0
    board_total = 0.0
    code_set = set(codes)
    for item in holdings:
        if item.base.board == board_name or item.base.fund_code in code_set:
            board_total += item.current_amount
    return board_total / total


def board_holdings(board_name: str, codes: List[str], holdings: List[EnrichedHolding]) -> List[EnrichedHolding]:
    code_set = set(codes)
    return [item for item in holdings if item.base.board == board_name or item.base.fund_code in code_set]


def board_news(board: Dict[str, Any], news: List[NewsItem]) -> List[NewsItem]:
    keywords = [board.get("name", "")] + board.get("keywords", [])
    return [item for item in news if any(keyword and keyword in item.text() for keyword in keywords)]


def decide_board(
    board: Dict[str, Any],
    quote: Optional[Quote],
    levels: Dict[str, Any],
    holdings: List[EnrichedHolding],
    portfolio_total: float,
    matched_news: List[NewsItem],
    stats: Dict[str, Any],
    volume_desc: str,
) -> Dict[str, Any]:
    score = market_score(stats)
    pct = quote.pct if quote else mean(item.estimate_pct for item in holdings)
    if pct is not None:
        if pct >= 1.5:
            score += 2
        elif pct >= 0.3:
            score += 1
        elif pct <= -1.5:
            score -= 2
        elif pct <= -0.3:
            score -= 1
    if "放量" in volume_desc:
        score += 1
    elif "缩量" in volume_desc or "偏弱" in volume_desc:
        score -= 1
    tech = levels.get("tech", "未获取")
    if "站稳" in tech:
        score += 1
    elif "跌破" in tech or "低于" in tech:
        score -= 1
    news_desc, news_score = sentiment_from_news(matched_news)
    score += max(-1, min(1, news_score))
    weight = sum(item.current_amount for item in holdings) / portfolio_total if portfolio_total else 0.0
    if weight >= 0.35 and score < 0:
        score -= 1
    if score >= 3:
        conclusion = "加仓"
        action_pct = "3%-5%"
    elif score <= -2:
        conclusion = "减仓"
        action_pct = "5%-10%"
    else:
        conclusion = "持有"
        action_pct = "暂不调整"
    emotion = "资金流入" if pct is not None and pct > 0 and "放量" in volume_desc else "资金流出" if pct is not None and pct < 0 else market_mood(stats)
    return {
        "score": score,
        "pct": pct,
        "conclusion": conclusion,
        "action_pct": action_pct,
        "technical": tech,
        "volume": volume_desc,
        "emotion": emotion,
        "news": matched_news[0].title if matched_news else "无重大新闻",
        "news_sentiment": news_desc,
        "weight": weight,
    }


def load_snapshot(config: Dict[str, Any], config_path: Path, date_key: str, slot: str) -> Dict[str, Any]:
    state_dir = resolve_path(config_path, config.get("paths", {}).get("state_dir", "state"))
    return read_json(state_dir / f"snapshot_{date_key}_{slot}.json", {}) or {}


def save_snapshot(config: Dict[str, Any], config_path: Path, date_key: str, slot: str, quotes: Dict[str, Quote], boards: List[Dict[str, Any]]) -> None:
    state_dir = resolve_path(config_path, config.get("paths", {}).get("state_dir", "state"))
    quote_payload = {
        key: {
            "name": quote.name,
            "pct": quote.pct,
            "amount": quote.amount,
            "price": quote.price,
        }
        for key, quote in quotes.items()
        if "." in key
    }
    board_payload = {
        board.get("name", ""): {
            "secid": board.get("_secid", ""),
            "amount": (quotes.get(board.get("_secid", "")) or Quote("", "", "", None, None, None, None, None, None, None, None, None)).amount,
        }
        for board in boards
    }
    write_json(
        state_dir / f"snapshot_{date_key}_{slot}.json",
        {"time": now_local().isoformat(timespec="seconds"), "quotes": quote_payload, "boards": board_payload},
    )


def build_context(config: Dict[str, Any], config_path: Path, slot: str, offline: bool = False) -> Dict[str, Any]:
    holdings_raw = load_holdings(config, config_path)
    http = HttpClient(timeout=int(config.get("data", {}).get("timeout_seconds", 6)), offline=offline or bool(config.get("data", {}).get("offline", False)))
    eastmoney = EastMoneyProvider(http)
    yahoo = YahooProvider(http)

    fund_codes = [holding.fund_code for holding in holdings_raw]
    estimates = eastmoney.fund_estimates(fund_codes)
    holdings = enrich_holdings(config, holdings_raw, estimates)

    boards = [dict(board) for board in config.get("boards", [])]
    board_keywords: List[str] = []
    secids: List[str] = []
    for item in config.get("indices", []):
        secid = item.get("secid", "")
        if secid:
            secids.append(secid)
    for board in boards:
        board.setdefault("keywords", [])
        board.setdefault("fund_codes", [])
        board_keywords.append(board.get("name", ""))
        board_keywords.extend(board.get("keywords", []))
        secid = board.get("secid", "").strip()
        if not secid:
            matched = eastmoney.match_sector(board.get("name", ""), board.get("keywords", []))
            if matched:
                secid = matched.get("secid", "")
                board["_matched_sector"] = matched.get("name", "")
        board["_secid"] = secid
        if secid:
            secids.append(secid)

    quotes = eastmoney.quotes(secids)
    klines = {secid: eastmoney.klines(secid) for secid in sorted(set(secids)) if secid}
    stats = eastmoney.market_stats()
    top_sectors, bottom_sectors = eastmoney.sector_ranking()

    news_keywords = sorted(set(config.get("news_keywords", []) + board_keywords + [h.board for h in holdings_raw]))
    news = NewsProvider(http).load(config, config_path, news_keywords)
    us_quotes = yahoo.quotes(config.get("us_symbols", [])) if slot == "night" else []

    date_key = now_local().strftime("%Y%m%d")
    noon_snapshot = load_snapshot(config, config_path, date_key, "noon")
    board_results: List[Dict[str, Any]] = []
    portfolio_total = sum(item.current_amount for item in holdings)
    for board in boards:
        secid = board.get("_secid", "")
        quote = quotes.get(secid)
        levels = quote_levels(quote, klines.get(secid, []))
        noon_amount = (((noon_snapshot.get("quotes") or {}).get(secid) or {}).get("amount"))
        v_desc = volume_status(levels.get("volume_ratio"), slot, quote.amount if quote else None, noon_amount)
        b_holdings = board_holdings(board.get("name", ""), board.get("fund_codes", []), holdings)
        b_news = board_news(board, news)
        result = decide_board(board, quote, levels, b_holdings, portfolio_total, b_news, stats, v_desc)
        result.update(
            {
                "name": board.get("name", ""),
                "secid": secid,
                "matched_sector": board.get("_matched_sector", ""),
                "quote": quote,
                "levels": levels,
                "holdings": b_holdings,
            }
        )
        board_results.append(result)

    return {
        "config": config,
        "config_path": config_path,
        "slot": slot,
        "now": now_local(),
        "http_errors": http.errors,
        "holdings": holdings,
        "fund_estimates": estimates,
        "quotes": quotes,
        "klines": klines,
        "stats": stats,
        "top_sectors": top_sectors,
        "bottom_sectors": bottom_sectors,
        "news": news,
        "us_quotes": us_quotes,
        "boards": boards,
        "board_results": board_results,
    }


def index_lines(ctx: Dict[str, Any]) -> List[str]:
    output: List[str] = []
    config = ctx["config"]
    quotes = ctx["quotes"]
    klines = ctx["klines"]
    for item in config.get("indices", []):
        secid = item.get("secid", "")
        quote = quotes.get(secid)
        levels = quote_levels(quote, klines.get(secid, []))
        if quote:
            output.append(
                f"- {item.get('name', quote.name)}：{pct_text(quote.pct)}，成交额 {money_text(quote.amount)}，较5日均额 {ratio_text(levels.get('volume_ratio'))}"
            )
        else:
            output.append(f"- {item.get('name', secid)}：未获取行情")
    return output


def sector_line(items: List[Dict[str, Any]]) -> str:
    if not items:
        return "未获取"
    return "；".join(f"{item['name']} {pct_text(item.get('pct'))}" for item in items[:5])


def portfolio_summary(holdings: List[EnrichedHolding]) -> Dict[str, Any]:
    total_cost = sum(item.base.cost_amount for item in holdings)
    total_value = sum(item.current_amount for item in holdings)
    pnl = total_value - total_cost
    pnl_pct = pnl / total_cost if total_cost else None
    winners = sorted([item for item in holdings if (item.pnl_pct or 0) > 0], key=lambda x: x.pnl_pct or 0, reverse=True)
    losers = sorted([item for item in holdings if (item.pnl_pct or 0) < 0], key=lambda x: x.pnl_pct or 0)
    movers = sorted([item for item in holdings if item.estimate_pct is not None and abs(item.estimate_pct) >= 3], key=lambda x: abs(x.estimate_pct or 0), reverse=True)
    return {
        "cost": total_cost,
        "value": total_value,
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "winners": winners,
        "losers": losers,
        "movers": movers,
    }


def holding_short(item: EnrichedHolding) -> str:
    tag = f"，{item.action_tag}" if item.action_tag else ""
    return f"{item.base.account}/{item.base.fund_name} {pct_text((item.pnl_pct or 0) * 100)}，占比 {ratio_text(item.weight)}{tag}"


def action_lines(ctx: Dict[str, Any], max_lines: int = 8) -> List[str]:
    lines: List[str] = []
    for board in ctx["board_results"]:
        if board["conclusion"] == "持有":
            continue
        funds = board.get("holdings", [])
        if not funds:
            continue
        fund_text = "、".join(f"{item.base.fund_name}" for item in funds[:3])
        lines.append(f"- {board['name']}：{board['conclusion']} {board['action_pct']}；理由：{board['technical']}、{board['volume']}、{board['emotion']}；涉及 {fund_text}")
        if len(lines) >= max_lines:
            break
    if not lines:
        lines.append("- 暂无强加仓/减仓信号，以持有和观察为主；若单只基金已触及个人止损/止盈线，优先按纪律处理。")
    return lines


def risk_lines(ctx: Dict[str, Any]) -> List[str]:
    risks: List[str] = []
    stats = ctx["stats"]
    if market_mood(stats) == "偏谨慎":
        risks.append("- 市场情绪偏谨慎，涨跌家数和跌停家数显示赚钱效应不足。")
    for board in sorted(ctx["board_results"], key=lambda b: b.get("weight", 0), reverse=True)[:2]:
        if board.get("weight", 0) >= 0.35:
            risks.append(f"- {board['name']} 持仓占比 {ratio_text(board['weight'])}，板块波动会明显影响账户净值。")
    if ctx["http_errors"]:
        risks.append("- 部分行情或新闻接口未获取成功，报告已用现有数据降级生成。")
    if not risks:
        risks.append("- 暂未发现新的集中风险，仍需控制单日追涨和隔夜消息面不确定性。")
    return risks[:5]


def levels_lines(ctx: Dict[str, Any], names: List[str]) -> List[str]:
    lines: List[str] = []
    for item in ctx["config"].get("indices", []):
        if item.get("name") not in names:
            continue
        secid = item.get("secid", "")
        levels = quote_levels(ctx["quotes"].get(secid), ctx["klines"].get(secid, []))
        lines.append(
            f"- {item.get('name')}：支撑 {levels.get('support') or '未获取'}，压力 {levels.get('pressure') or '未获取'}，技术面 {levels.get('tech')}"
        )
    for board in sorted(ctx["board_results"], key=lambda b: b.get("weight", 0), reverse=True)[:4]:
        levels = board["levels"]
        lines.append(f"- {board['name']}：支撑 {levels.get('support') or '未获取'}，压力 {levels.get('pressure') or '未获取'}，技术面 {board['technical']}")
    return lines


def render_news(news: List[NewsItem], limit: int = 6) -> List[str]:
    if not news:
        return ["- 未匹配到近24小时持仓相关新闻；可在 config.json 增加 news_sources，或在 news.example.json 填手动新闻。"]
    lines = []
    for item in news[:limit]:
        source = f"（{item.source}）" if item.source else ""
        lines.append(f"- {item.title}{source}")
    return lines


def render_noon(ctx: Dict[str, Any]) -> str:
    summary = portfolio_summary(ctx["holdings"])
    lines = [
        f"## {SLOT_NAMES['noon']}（{ctx['now'].strftime('%Y-%m-%d')}）",
        "",
        "### 1. 上午行情回顾",
        *index_lines(ctx),
        f"- 涨停/跌停：{ctx['stats'].get('up_limit', 0)} / {ctx['stats'].get('down_limit', 0)}；上涨/下跌家数：{ctx['stats'].get('advancers', 0)} / {ctx['stats'].get('decliners', 0)}",
        f"- 板块涨幅前5：{sector_line(ctx['top_sectors'])}",
        f"- 板块跌幅前5：{sector_line(ctx['bottom_sectors'])}",
        "- 持仓板块：" + "；".join(f"{b['name']} {pct_text(b.get('pct'))}，{b['conclusion']}" for b in ctx["board_results"][:12]),
        "",
        "### 2. 24h重要资讯",
        *render_news(ctx["news"], 6),
        "",
        "### 3. 指数重点位",
        *levels_lines(ctx, ["上证指数", "创业板指"]),
        "",
        "### 4. 持仓综合分析",
        f"- 总成本 {money_text(summary['cost'])}，当前估值 {money_text(summary['value'])}，总盈亏 {money_text(summary['pnl'])}（{pct_text((summary['pnl_pct'] or 0) * 100)}）",
        "- 盈利居前：" + ("；".join(holding_short(item) for item in summary["winners"][:3]) if summary["winners"] else "暂无"),
        "- 亏损居前：" + ("；".join(holding_short(item) for item in summary["losers"][:3]) if summary["losers"] else "暂无"),
        "- 上午异动基金：" + ("；".join(f"{item.base.fund_name} 估算 {pct_text(item.estimate_pct)}" for item in summary["movers"][:5]) if summary["movers"] else "暂无涨跌幅超3%的持仓基金"),
        "",
        "### 5. 重点操作提示",
        *action_lines(ctx, 6),
        "",
        "### 6. 风险提示",
        *risk_lines(ctx),
        "",
        "> 仅作投研辅助和仓位纪律提醒，不构成投资建议。",
    ]
    return "\n".join(lines)


def render_tail(ctx: Dict[str, Any]) -> str:
    stats = ctx["stats"]
    profitable = sum(1 for item in ctx["holdings"] if item.pnl >= 0)
    total = len(ctx["holdings"]) or 1
    avg_score = mean(board["score"] for board in ctx["board_results"]) or 0
    if avg_score >= 2:
        position = "可提升至8成以内"
    elif avg_score <= -1:
        position = "建议降至5-6成"
    else:
        position = "维持6-7成"
    lines = [
        f"## {SLOT_NAMES['tail']}（{ctx['now'].strftime('%Y-%m-%d')}）",
        "",
        "### 1. 实时大盘",
        *index_lines(ctx),
        f"- 市场成交额：{money_text(stats.get('amount'))}；沪深股通资金若接口未配置则不输出。",
        "",
        "### 2. 市场情绪",
        f"- 情绪：{market_mood(stats)}；上涨/下跌家数 {stats.get('advancers', 0)} / {stats.get('decliners', 0)}；持仓基金盈利占比 {profitable}/{total}",
        "",
        "### 3. 12大板块看板",
        "| 板块 | 结论 | 量能 | 技术面 | 情绪面 | 新闻 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for board in ctx["board_results"][:12]:
        news = board["news"]
        if len(news) > 18:
            news = news[:18] + "..."
        lines.append(f"| {board['name']} | {board['conclusion']} | {board['volume']} | {board['technical']} | {board['emotion']} | {news} |")
    lines.extend(
        [
            "",
            "### 4. 重点操作提示",
            *action_lines(ctx, 8),
            "",
            "### 5. 整体仓位建议",
            f"- {position}。依据：板块平均信号 {avg_score:.1f}，市场情绪 {market_mood(stats)}，持仓盈利占比 {profitable}/{total}。",
            "",
            "### 6. 风险提示",
            *risk_lines(ctx),
            "",
            "> 尾盘信号适合做小幅修正，避免因单日波动一次性重仓调整。",
        ]
    )
    return "\n".join(lines)


def render_night(ctx: Dict[str, Any]) -> str:
    stats = ctx["stats"]
    emotion = market_mood(stats)
    stars = "★★★"
    if emotion == "偏积极":
        stars = "★★★★"
    elif emotion == "偏谨慎":
        stars = "★★"
    index_level_map = {item.get("name"): quote_levels(ctx["quotes"].get(item.get("secid", "")), ctx["klines"].get(item.get("secid", ""), [])) for item in ctx["config"].get("indices", [])}
    forecast = "震荡"
    if emotion == "偏积极":
        forecast = "震荡上行"
    elif emotion == "偏谨慎":
        forecast = "偏弱震荡"
    us_line = "；".join(f"{item['name']} {pct_text(item.get('pct'))}" for item in ctx["us_quotes"]) if ctx["us_quotes"] else "未获取美股实时数据"
    focus_boards = sorted(ctx["board_results"], key=lambda b: b.get("weight", 0), reverse=True)[:6]
    lines = [
        f"## {SLOT_NAMES['night']}（{ctx['now'].strftime('%Y-%m-%d')}）",
        "",
        "### 1. 今日大盘量能总结",
        *index_lines(ctx),
        f"- 涨停/跌停：{stats.get('up_limit', 0)} / {stats.get('down_limit', 0)}；市场情绪评级：{stars}（{emotion}）",
        "",
        "### 2. 美股快讯",
        f"- {us_line}",
        "- 关注映射：纳指/标普走弱会影响 QDII、港股科技、半导体类基金的次日风险偏好；英伟达等AI链标的会影响半导体/CPO情绪。",
        "",
        "### 3. 明日A股预判",
        f"- 基准判断：{forecast}。上证支撑 {index_level_map.get('上证指数', {}).get('support') or '未获取'}，压力 {index_level_map.get('上证指数', {}).get('pressure') or '未获取'}；创业板支撑 {index_level_map.get('创业板指', {}).get('support') or '未获取'}，压力 {index_level_map.get('创业板指', {}).get('pressure') or '未获取'}。",
        "",
        "### 4. 重点板块明日方向",
    ]
    for board in focus_boards:
        direction = "延续观察"
        if board["conclusion"] == "加仓":
            direction = "若低开不破支撑，可分批关注"
        elif board["conclusion"] == "减仓":
            direction = "若反弹量能不足，优先降低仓位"
        lines.append(f"- {board['name']}：今日结论 {board['conclusion']}，{board['technical']}，明日思路：{direction}。")
    lines.extend(
        [
            "",
            "### 5. 风险提示",
            *risk_lines(ctx),
            "",
            "> 明日计划以盘中量能和关键点位确认，避免把夜间预判当成确定性交易指令。",
        ]
    )
    return "\n".join(lines)


def render_report(ctx: Dict[str, Any]) -> str:
    if ctx["slot"] == "noon":
        return render_noon(ctx)
    if ctx["slot"] == "tail":
        return render_tail(ctx)
    if ctx["slot"] == "night":
        return render_night(ctx)
    raise ValueError(f"未知报告类型: {ctx['slot']}")


def split_message(text: str, limit: int = 3500) -> List[str]:
    if len(text) <= limit:
        return [text]
    parts: List[str] = []
    current: List[str] = []
    current_len = 0
    for line in text.splitlines():
        if current_len + len(line) + 1 > limit and current:
            parts.append("\n".join(current))
            current = []
            current_len = 0
        current.append(line)
        current_len += len(line) + 1
    if current:
        parts.append("\n".join(current))
    return parts


def push_report(config: Dict[str, Any], title: str, report: str, dry_run: bool) -> List[str]:
    push = config.get("push", {})
    channel = push.get("channel", "none").lower()
    messages: List[str] = []
    if dry_run or channel in {"", "none"}:
        return ["dry-run 或未配置 push.channel，跳过微信推送。"]
    http = HttpClient(timeout=int(config.get("data", {}).get("timeout_seconds", 6)))
    if channel == "wecom":
        webhook = push.get("wecom_webhook_url", "")
        if not webhook:
            return ["未配置 push.wecom_webhook_url，跳过推送。"]
        for idx, part in enumerate(split_message(report, 3500), start=1):
            content = part if idx == 1 else f"## {title}（续 {idx}）\n\n{part}"
            response = http.post_json(webhook, {"msgtype": "markdown", "markdown": {"content": content}})
            messages.append(response or "企业微信机器人推送无响应")
    elif channel == "pushplus":
        token = push.get("pushplus_token", "")
        if not token:
            return ["未配置 push.pushplus_token，跳过推送。"]
        payload = {"token": token, "title": title, "content": report, "template": "markdown"}
        response = http.post_json("https://www.pushplus.plus/send", payload)
        messages.append(response or "PushPlus 推送无响应")
    elif channel == "serverchan":
        send_key = push.get("serverchan_send_key", "")
        if not send_key:
            return ["未配置 push.serverchan_send_key，跳过推送。"]
        url = f"https://sctapi.ftqq.com/{send_key}.send"
        data = urllib.parse.urlencode({"title": title, "desp": report}).encode("utf-8")
        request = urllib.request.Request(url, data=data, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=int(config.get("data", {}).get("timeout_seconds", 6))) as response:
                messages.append(response.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            messages.append(f"Server酱推送失败: {exc}")
    else:
        messages.append(f"未知 push.channel={channel}，跳过推送。")
    messages.extend(http.errors)
    return messages


def save_report(config: Dict[str, Any], config_path: Path, slot: str, report: str) -> Path:
    report_dir = resolve_path(config_path, config.get("paths", {}).get("report_dir", "reports"))
    report_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{now_local().strftime('%Y%m%d_%H%M')}_{safe_filename(slot)}.md"
    path = report_dir / filename
    with path.open("w", encoding="utf-8") as handle:
        handle.write(report)
    return path


def command_run(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    ctx = build_context(config, config_path, args.slot, offline=args.offline)
    report = render_report(ctx)
    report_path = save_report(config, config_path, args.slot, report)
    save_snapshot(config, config_path, ctx["now"].strftime("%Y%m%d"), args.slot, ctx["quotes"], ctx["boards"])
    title = SLOT_NAMES.get(args.slot, args.slot)
    push_messages = push_report(config, title, report, dry_run=args.dry_run)
    print(report)
    print("\n---")
    print(f"报告已保存: {report_path}")
    for message in push_messages:
        print(f"推送状态: {message}")
    if ctx["http_errors"]:
        print("接口提示:")
        for error in ctx["http_errors"][:8]:
            print(f"- {error}")
    return 0


def command_test_push(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    title = "基金投研助手推送测试"
    report = "## 推送测试\n\n如果你看到这条消息，微信推送通道已经打通。"
    for message in push_report(config, title, report, dry_run=False):
        print(message)
    return 0


def should_run_today(config: Dict[str, Any], now: dt.datetime) -> bool:
    if config.get("schedule", {}).get("run_on_weekends", True):
        return True
    return now.weekday() < 5


def command_daemon(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    schedule = config.get("schedule", {})
    slot_times = {
        "noon": schedule.get("noon", "11:35"),
        "tail": schedule.get("tail", "14:20"),
        "night": schedule.get("night", "22:00"),
    }
    ran: set[str] = set()
    print(f"{APP_NAME} 已启动，配置: {config_path}")
    print("计划时间: " + "；".join(f"{SLOT_NAMES[k]}={v}" for k, v in slot_times.items()))
    while True:
        current = now_local()
        date_key = current.strftime("%Y%m%d")
        if current.strftime("%H:%M") == "00:00":
            ran = {key for key in ran if key.startswith(date_key)}
        if should_run_today(config, current):
            current_hm = current.strftime("%H:%M")
            for slot, hm in slot_times.items():
                key = f"{date_key}-{slot}"
                if current_hm == hm and key not in ran:
                    print(f"[{current.isoformat(timespec='seconds')}] 开始生成 {SLOT_NAMES[slot]}")
                    run_args = argparse.Namespace(config=str(config_path), slot=slot, dry_run=args.dry_run, offline=args.offline)
                    command_run(run_args)
                    ran.add(key)
        time.sleep(20)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=APP_NAME)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="立即生成指定时间点报告")
    run.add_argument("--config", default="config.json", help="配置文件路径")
    run.add_argument("--slot", choices=sorted(SLOT_NAMES), required=True, help="报告类型")
    run.add_argument("--dry-run", action="store_true", help="只生成报告，不推送微信")
    run.add_argument("--offline", action="store_true", help="离线模式，不访问行情和新闻接口")
    run.set_defaults(func=command_run)

    daemon = sub.add_parser("daemon", help="常驻运行，到点自动生成和推送")
    daemon.add_argument("--config", default="config.json", help="配置文件路径")
    daemon.add_argument("--dry-run", action="store_true", help="只生成报告，不推送微信")
    daemon.add_argument("--offline", action="store_true", help="离线模式，不访问行情和新闻接口")
    daemon.set_defaults(func=command_daemon)

    test = sub.add_parser("test-push", help="发送一条微信推送测试")
    test.add_argument("--config", default="config.json", help="配置文件路径")
    test.set_defaults(func=command_test_push)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
