#!/usr/bin/env python3
"""무료 자동판 브리핑 생성기 (GitHub Actions에서 매일 실행).

AI 없이 공개 데이터만으로 free/data/days.json 에 오늘 문서를 추가한다.
- 시세·52주 범위: Yahoo Finance 차트 API (실패 시 Stooq CSV)
- 뉴스: 한국경제 RSS, 네이버 블로그 RSS (메르의 블로그, 경제뉴스)
표준 라이브러리만 사용한다.
"""
import csv
import datetime as dt
import email.utils
import html
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "free", "data", "days.json")
KST = dt.timezone(dt.timedelta(hours=9))
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
NOTES = []
DEBUG = []

# label, yahoo, stooq, kind(price|yield|fx), unit prefix
ASSETS = [
    ("S&P 500", "^GSPC", "^spx", "price", ""),
    ("TQQQ", "TQQQ", "tqqq.us", "price", "$"),
    ("미 국채 30년물", "^TYX", "30usy.b", "yield", ""),
    ("TMF", "TMF", "tmf.us", "price", "$"),
    ("SCHD", "SCHD", "schd.us", "price", "$"),
    ("나스닥 100", "^NDX", "^ndx", "price", ""),
    ("코스피", "^KS11", "^kospi", "price", ""),
    ("원/달러", "KRW=X", "usdkrw", "fx", ""),
]
EXTRA = [("TLT", "TLT", "tlt.us"), ("미 국채 10년물", "^TNX", "10usy.b")]

GN = "https://news.google.com/rss/search?hl=ko&gl=KR&ceid=KR:ko&q="
HK_QUERIES = ["국채 금리", "연준 OR FOMC OR 기준금리", "CPI OR 물가", "뉴욕증시 OR 나스닥 OR S&P500", "건설주 OR 건설사", "코스피 OR 환율", "잭슨홀"]
FEEDS = [("한국경제", GN + urllib.parse.quote("site:hankyung.com " + q + " when:2d")) for q in HK_QUERIES] + [
    ("메르의 블로그", "https://rss.blog.naver.com/ranto28.xml"),
    ("경제뉴스 블로그", "https://rss.blog.naver.com/knewspaper.xml"),
]
SECTION_RULES = [
    ("bonds", "미국채 · TMF", r"국채|채권|TMF|TLT|장기물|10년물|30년물|수익률 곡선"),
    ("fed", "미국 기준금리 · FOMC", r"연준|Fed|FOMC|기준금리|파월|워시|금리 인상|금리 인하|페드워치"),
    ("inflation", "CPI · 물가", r"CPI|소비자물가|물가|PCE|인플레"),
    ("jackson", "잭슨홀 · 연준 인사", r"잭슨홀"),
    ("us_stocks", None, r"S&P|나스닥|뉴욕증시|뉴욕 증시|TQQQ|SCHD|배당|다우|미 증시|미국 증시|엔비디아|빅테크"),
    ("kr_construction", "국내 건설주", r"건설|현대건설|GS건설|대우건설|DL이앤씨|삼성물산|HDC|수주|분양|재건축"),
    ("kr_market", "국내 증시 · 환율", r"코스피|코스닥|환율|원·달러|원달러|외국인 순매"),
]


def get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def series_yahoo(sym):
    q = urllib.parse.quote(sym)
    last = None
    for host in ("query1", "query2"):
        try:
            raw = get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{q}?range=1y&interval=1d")
            res = json.loads(raw)["chart"]["result"][0]
            ts = res["timestamp"]
            cl = res["indicators"]["quote"][0]["close"]
            out = [(dt.datetime.fromtimestamp(t, dt.timezone.utc), c) for t, c in zip(ts, cl) if c is not None]
            if len(out) > 20:
                return out
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"yahoo {sym}: {last}")


def series_stooq(sym):
    raw = get(f"https://stooq.com/q/d/l/?s={urllib.parse.quote(sym)}&i=d").decode("utf-8", "replace")
    rows = list(csv.DictReader(io.StringIO(raw)))
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=372)
    out = []
    for r in rows:
        try:
            d = dt.datetime.strptime(r["Date"], "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
            if d >= cutoff:
                out.append((d, float(r["Close"])))
        except Exception:  # noqa: BLE001
            pass
    if len(out) < 20:
        raise RuntimeError(f"stooq {sym}: no data")
    return out


def series_yf(sym):
    import yfinance as yf  # GitHub Actions에서 pip로 설치
    h = yf.Ticker(sym).history(period="1y", interval="1d", auto_adjust=False)
    out = [(idx.to_pydatetime().astimezone(dt.timezone.utc), float(c)) for idx, c in zip(h.index, h["Close"]) if c == c]
    if len(out) < 20:
        raise RuntimeError(f"yfinance {sym}: {len(out)} rows")
    return out


def series(label, ysym, ssym):
    try:
        return series_yf(ysym), "Yahoo"
    except Exception as e0:  # noqa: BLE001
        DEBUG.append(f"{label} yfinance: {str(e0)[:200]}")
    try:
        return series_yahoo(ysym), "Yahoo"
    except Exception as e:  # noqa: BLE001
        try:
            s = series_stooq(ssym)
            NOTES.append(f"{label}: Yahoo 실패, Stooq 사용")
            return s, "Stooq"
        except Exception as e2:  # noqa: BLE001
            DEBUG.append(f"{label} yahoo: {str(e)[:200]} | stooq: {str(e2)[:200]}")
            NOTES.append(f"{label}: 시세 수집 실패")
            return None, None


def fmt_num(v, kind, unit):
    if kind == "yield":
        return f"{v:.3f}%"
    if kind == "fx":
        return f"{v:,.1f}원"
    if unit == "$":
        return f"${v:,.2f}"
    return f"{v:,.2f}"


def short(v, kind, unit):
    if kind == "yield":
        return f"{v:.2f}%"
    if kind == "fx":
        return f"{v:,.0f}"
    return (unit or "") + (f"{v:,.2f}" if v < 1000 else f"{v:,.0f}")


def build_kpi(label, s, kind, unit, src):
    (d1, c1), (_, c0) = s[-1], s[-2]
    vals = [c for _, c in s]
    lo, hi, avg = min(vals), max(vals), sum(vals) / len(vals)
    if kind == "yield":
        diff = (c1 - c0) * 100
        change = f"{diff:+.1f}bp"
        dir_ = "up" if diff > 0.05 else "down" if diff < -0.05 else "flat"
        tone = "bad" if dir_ == "up" else "good" if dir_ == "down" else "neutral"
    else:
        p = (c1 / c0 - 1) * 100
        change = f"{p:+.2f}%" if kind != "fx" else f"{c1 - c0:+.1f}원 ({p:+.2f}%)"
        dir_ = "up" if p > 0.005 else "down" if p < -0.005 else "flat"
        if kind == "fx":
            tone = "neutral"
        else:
            tone = "good" if dir_ == "up" else "bad" if dir_ == "down" else "neutral"
    k = {
        "label": label,
        "value": fmt_num(c1, kind, unit),
        "change": change,
        "dir": dir_,
        "tone": tone,
        "sub": f"{d1.strftime('%m/%d')} 종가 · {src}",
        "range52": {
            "low": round(lo, 4), "high": round(hi, 4), "avg": round(avg, 4), "current": round(c1, 4),
            "lowLabel": short(lo, kind, unit), "highLabel": short(hi, kind, unit),
            "avgLabel": short(avg, kind, unit), "currentLabel": short(c1, kind, unit),
        },
        "_pct": (c1 / c0 - 1) * 100 if kind != "yield" else None,
        "_bp": (c1 - c0) * 100 if kind == "yield" else None,
        "_v": c1,
    }
    return k


def clean(t):
    t = html.unescape(re.sub(r"<[^>]+>", " ", t or ""))
    return re.sub(r"\s+", " ", t).strip()


def fetch_news():
    now = dt.datetime.now(dt.timezone.utc)
    items = []
    for src, url in FEEDS:
        try:
            root = ET.fromstring(get(url))
            n = 0
            for it in root.iter("item"):
                title = clean(it.findtext("title"))
                if src == "한국경제":
                    title = re.sub(r"\s+-\s+(한국경제|한경[^-]*|hankyung\.com)\s*$", "", title)
                link = (it.findtext("link") or it.findtext("guid") or "").strip()
                if link.startswith("http://"):
                    link = "https://" + link[len("http://"):]
                desc = clean(it.findtext("description"))
                pd = it.findtext("pubDate")
                try:
                    when = email.utils.parsedate_to_datetime(pd)
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=KST)
                except Exception:  # noqa: BLE001
                    when = now
                if not title or not link.startswith("https://"):
                    continue
                items.append({"src": src, "title": title, "url": link, "desc": desc, "when": when})
                n += 1
            if src != "한국경제":
                NOTES.append(f"{src} RSS {n}건")
        except Exception as e:  # noqa: BLE001
            DEBUG.append(f"RSS {url}: {str(e)[:200]}")
            NOTES.append(f"{src} RSS 실패 ({type(e).__name__})")
    seen, uniq = set(), []
    for i in items:
        if i["title"] in seen:
            continue
        seen.add(i["title"])
        uniq.append(i)
    items[:] = uniq
    hk = sum(1 for i in items if i["src"] == "한국경제")
    NOTES.append(f"한국경제 RSS {hk}건")
    return items


def summarize(desc, title):
    s = desc.replace(title, "").strip()
    return (s[:90] + "…") if len(s) > 90 else s


def build_sections(items):
    now = dt.datetime.now(dt.timezone.utc)
    recent = [i for i in items if (now - i["when"]).total_seconds() < 48 * 3600 and i["src"] == "한국경제"]
    recent.sort(key=lambda i: i["when"], reverse=True)
    used = set()
    secs = []
    for key, title, rx in SECTION_RULES:
        pick = []
        for it in recent:
            if it["url"] in used:
                continue
            if re.search(rx, it["title"], re.I):
                pick.append(it)
                used.add(it["url"])
            if len(pick) >= 3:
                break
        s = {"key": key, "items": [
            {"title": i["title"], "summary": summarize(i["desc"], i["title"]), "source": i["src"],
             "date": i["when"].astimezone(KST).strftime("%m/%d"), "url": i["url"]} for i in pick]}
        if title:
            s["title"] = title
        if not pick:
            s["empty"] = "최근 48시간 한국경제 RSS에서 관련 기사를 찾지 못했습니다."
        secs.append(s)
    blogs = []
    for src, n in (("메르의 블로그", 3), ("경제뉴스 블로그", 2)):
        b = sorted([i for i in items if i["src"] == src], key=lambda i: i["when"], reverse=True)[:n]
        blogs += [{"title": i["title"], "summary": summarize(i["desc"], i["title"]), "source": src,
                   "date": i["when"].astimezone(KST).strftime("%m/%d"), "url": i["url"]} for i in b]
    secs.append({"key": "blogs", "title": "블로그 (메르 · 경제뉴스)", "items": blogs,
                 **({} if blogs else {"empty": "블로그 RSS를 가져오지 못했습니다."})})
    return secs, [i for i in items if i["src"] == "메르의 블로그"]


# ── 월간 거시지표: 미국 기준금리 · 근원 CPI (FRED 공개 CSV, 키 불필요) ──────────────
MACRO_CACHE = os.path.join(ROOT, "free", "data", "macro.json")
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july",
                                      "august", "september", "october", "november", "december"], 1)}


def fred(series_id, start):
    # 브라우저 UA를 보내면 FRED가 막는 경우가 있어 단순 UA를 쓴다
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start}"
    last = None
    for _ in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "briefing-bot/1.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read().decode("utf-8", "replace")
            out = []
            for row in list(csv.reader(io.StringIO(raw)))[1:]:
                try:
                    out.append((row[0], float(row[1])))
                except Exception:  # noqa: BLE001  ('.' = 결측)
                    pass
            if out:
                return out
            last = "empty"
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"FRED {series_id}: {str(last)[:150]}")


def bls_core_cpi():
    # FRED 실패 시 예비: BLS 공개 API v1 (계절조정 근원 CPI 지수)
    raw = get("https://api.bls.gov/publicAPI/v1/timeseries/data/CUSR0000SA0L1E")
    data = json.loads(raw)["Results"]["series"][0]["data"]
    out = [(f"{d['year']}-{d['period'][1:]}-01", float(d["value"])) for d in data if d["period"].startswith("M") and d["period"] != "M13"]
    out.sort()
    if len(out) < 14:
        raise RuntimeError("BLS: data too short")
    return out


def yoy(series, i=-1):
    """(전년비 %, 추정 여부). 1년 전 달 값이 없으면(예: 2025년 10월 셧다운으로 미발표)
    앞뒤 달 값의 기하평균으로 기준값을 추정하고 추정=True 로 돌려준다."""
    d, v = series[i]
    y, m = int(d[:4]), int(d[5:7])
    vals = dict(series)
    key = lambda yy, mm: f"{yy + (mm - 1) // 12}-{(mm - 1) % 12 + 1:02d}-01"  # noqa: E731
    prev = vals.get(key(y - 1, m))
    if prev is not None:
        return (v / prev - 1) * 100, False
    a, b = vals.get(key(y - 1, m - 1)), vals.get(key(y - 1, m + 1))
    if a is None or b is None:
        return None, False
    return (v / (a * b) ** 0.5 - 1) * 100, True


def next_fomc(today):
    raw = get(FOMC_URL).decode("utf-8", "replace")
    meetings = []
    for block in re.split(r"<h4><a[^>]*>", raw)[1:]:
        ym = re.match(r"(\d{4}) FOMC Meetings", block)
        if not ym:
            continue
        year = int(ym.group(1))
        for mon, days in re.findall(r"fomc-meeting__month[^>]*><strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<", block, re.S):
            mons = [MONTHS.get(x.strip().lower()) for x in re.split(r"[/-]", mon)]
            nums = re.findall(r"\d+", days)
            if not mons or not mons[0] or not nums:
                continue
            try:
                start = dt.date(year, mons[0], int(nums[0]))
                end_m = mons[-1] if (len(mons) > 1 and mons[-1]) else mons[0]
                end = dt.date(year, end_m, int(nums[-1]))
            except ValueError:
                continue
            meetings.append((start, end, "*" in days))
    meetings.sort()
    up = [m for m in meetings if m[1] >= today]
    past = [m for m in meetings if m[1] < today]
    months = {(a.year, a.month) for a, b, _ in meetings} | {(b.year, b.month) for a, b, _ in meetings}
    return (up[0] if up else None), (past[-1] if past else None), months


ZQ_CODES = "FGHJKMNQUVXZ"


def zq_implied(year, month):
    """30일 연방기금 선물(ZQ) 가격 → 그 달 평균 실효금리 예상(%) = 100 - 가격."""
    raw_sym = f"ZQ{ZQ_CODES[month - 1]}{year % 100:02d}.CBT"
    try:
        import yfinance as yf  # GitHub Actions에서 pip로 설치
        c = [x for x in yf.Ticker(raw_sym).history(period="5d")["Close"].tolist() if x == x]
        if c:
            return 100 - float(c[-1])
    except Exception as e0:  # noqa: BLE001
        DEBUG.append(f"ZQ yfinance {raw_sym}: {str(e0)[:120]}")
    sym = urllib.parse.quote(raw_sym)
    last = None
    for host in ("query1", "query2"):
        try:
            req = urllib.request.Request(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d",
                                         headers={"User-Agent": "Mozilla/5.0"})  # 긴 브라우저 UA는 429가 잦음
            with urllib.request.urlopen(req, timeout=25) as r:
                res = json.loads(r.read())["chart"]["result"][0]
            px = res["meta"].get("regularMarketPrice")
            if not px:
                px = [c for c in res["indicators"]["quote"][0]["close"] if c][-1]
            return 100 - float(px)
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"ZQ {year}-{month}: {str(last)[:120]}")


def fomc_expectation(meeting_end, meeting_months):
    """CME FedWatch와 같은 방식: 회의 달 선물과 앞/뒤 달(회의 없는 달) 선물로
    회의 직전·직후 금리를 구해 예상 변화폭(bp)을 계산한다."""
    import calendar
    y, m = meeting_end.year, meeting_end.month
    n = calendar.monthrange(y, m)[1]
    d = meeting_end.day  # 결정은 회의 다음 날부터 적용 → d일은 이전 금리
    nxt = (y + (m == 12), m % 12 + 1)
    prv = (y - (m == 1), (m - 2) % 12 + 1)
    avg = zq_implied(y, m)
    if d >= n:
        pre, post = avg, zq_implied(*nxt)
    elif d / n >= 0.5 and nxt not in meeting_months:
        post = zq_implied(*nxt)
        pre = (avg - post * (n - d) / n) / (d / n)
    elif prv not in meeting_months:
        pre = zq_implied(*prv)
        post = (avg - pre * d / n) / ((n - d) / n)
    elif nxt not in meeting_months:
        post = zq_implied(*nxt)
        pre = (avg - post * (n - d) / n) / (d / n)
    else:
        raise RuntimeError("앞뒤 달 모두 회의")
    bp = (post - pre) * 100
    k = int(abs(bp) // 25)
    p = (abs(bp) - 25 * k) / 25  # 25bp 한 단계 더 움직일 확률
    sign = 1 if bp >= 0 else -1
    likely = sign * 25 * (k + 1) if p >= 0.5 else sign * 25 * k
    prob = p if p >= 0.5 else 1 - p
    return {"bp": round(bp, 1), "likelyBp": likely, "prob": round(prob * 100), "pre": round(pre, 3), "post": round(post, 3)}


# ── 미 국채 입찰 (10년·20년): 스탑스루 / 테일 ─────────────────────────────────────
# 낙찰금리(High Yield, TreasuryDirect)와 마감 시각(오후 1시 ET) 시장금리를 비교한다.
#  - 10년: Yahoo ^TNX(10년물 금리 지수) 오후 1시 값 (신규 발행 달은 근사)
#  - 20년: 무료 실시간 시세가 없어 재무부 20년 종가(CMT) + (10년·30년의 1시→종가 변화 평균)으로 추정
AUCTION_TERMS = (("10-Year", "10년물", "^TNX", 0.25), ("20-Year", "20년물", None, 1.0))


def ny_intraday(sym, day):
    import yfinance as yf
    nxt = (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
    for iv in ("1m", "5m", "15m"):
        try:
            h = yf.Ticker(sym).history(start=day, end=nxt, interval=iv)
            if len(h):
                c = h["Close"].tz_convert("America/New_York")
                at1 = c.between_time("09:00", "13:00")
                if len(at1):
                    return float(at1.iloc[-1]), float(c.iloc[-1]), iv
        except Exception as e:  # noqa: BLE001
            DEBUG.append(f"intraday {sym} {day} {iv}: {str(e)[:100]}")
    return None


PAR_CACHE = {}


def par_curve(year):
    if year not in PAR_CACHE:
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
               f"{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=40) as r:
            rows = list(csv.DictReader(io.StringIO(r.read().decode("utf-8", "replace"))))
        out = {}
        for row in rows:
            m, d, y = row["Date"].split("/")
            out[f"{y}-{m}-{d}"] = row
        PAR_CACHE[year] = out
    return PAR_CACHE[year]


def treasury_auctions():
    out = []
    for t in ("Note", "Bond"):
        req = urllib.request.Request(f"https://www.treasurydirect.gov/TA_WS/securities/auctioned?format=json&type={t}&days=400",
                                     headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=40) as r:
            out += json.loads(r.read())
    res = []
    for x in out:
        if x.get("originalSecurityTerm") not in ("10-Year", "20-Year") or x.get("inflationProtected") == "Yes" \
                or x.get("floatingRate") == "Yes" or not x.get("highYield"):
            continue
        tot = float(x.get("subtotalCompetitiveParAwardedInsideOfOfferingAmount") or 0) or None
        ind = float(x.get("indirectBiddersCompetitiveParAwarded") or 0)
        pdl = float(x.get("primaryDealersCompetitiveParAwarded") or 0)
        res.append({"term": x["originalSecurityTerm"], "date": x["competitiveAuctionCloseDate"][:10],
                    "cusip": x["cusip"], "reopening": x.get("reopening") == "Yes",
                    "high": float(x["highYield"]), "btc": float(x.get("bidToCoverRatio") or 0) or None,
                    "indirect": round(ind / tot * 100, 1) if tot else None,
                    "dealer": round(pdl / tot * 100, 1) if tot else None})
    res.sort(key=lambda a: a["date"], reverse=True)
    return res


def evaluate_auction(a, term_cfg):
    _, _, sym, _ = term_cfg
    day = a["date"]
    if sym:
        r = ny_intraday(sym, day)
        if not r:
            return None
        return {"wi": round(r[0], 3), "method": "^TNX 오후 1시" + ("" if a["reopening"] else " (신규물, 근사)"), "estimated": not a["reopening"]}
    row = par_curve(int(day[:4])).get(day)
    tn, ty = ny_intraday("^TNX", day), ny_intraday("^TYX", day)
    if not row or not row.get("20 Yr") or not tn or not ty:
        return None
    adj = ((tn[0] - tn[1]) + (ty[0] - ty[1])) / 2
    return {"wi": round(float(row["20 Yr"]) + adj, 3), "method": "재무부 20년 종가 + 10·30년 장중 변화로 추정", "estimated": True}


def build_auctions(today, cache):
    store = cache.setdefault("auctions", {})
    try:
        aucs = treasury_auctions()
    except Exception as e:  # noqa: BLE001
        DEBUG.append(f"treasurydirect: {str(e)[:200]}")
        NOTES.append("국채 입찰: TreasuryDirect 수집 실패, 이전 값 사용")
        aucs = store.get("_list", [])
    else:
        store["_list"] = aucs[:20]
    rows, head, kw = [], [], []
    cur = {}
    try:
        pc = par_curve(today.year)
        if not pc and today.month == 1:
            pc = par_curve(today.year - 1)
        last = max(pc)
        cur = {"10년물": float(pc[last]["10 Yr"]), "20년물": float(pc[last]["20 Yr"]), "asOf": last}
    except Exception as e:  # noqa: BLE001
        DEBUG.append(f"par curve: {str(e)[:150]}")
    for cfg in AUCTION_TERMS:
        term, name, _, thr = cfg
        lst = [a for a in aucs if a["term"] == term][:7]
        if not lst:
            continue
        hist_btc = [a["btc"] for a in lst[1:7] if a["btc"]]
        avg_btc = sum(hist_btc) / len(hist_btc) if hist_btc else None
        for i, a in enumerate(lst[:4]):
            key = f"{a['cusip']}_{a['date']}"
            ev = store.get(key)
            if not ev:
                try:
                    ev = evaluate_auction(a, cfg)
                except Exception as e:  # noqa: BLE001
                    DEBUG.append(f"auction {key}: {str(e)[:150]}")
                    ev = None
                if ev:
                    store[key] = ev
            r = {"term": name, "date": a["date"], "month": f"{int(a['date'][5:7])}월", "high": a["high"],
                 "btc": a["btc"], "indirect": a["indirect"], "dealer": a.get("dealer"), "reopening": a["reopening"], "latest": i == 0}
            if ev:
                diff = round((a["high"] - ev["wi"]) * 100, 1)
                if diff > thr:
                    st, tone = "테일", "bad"
                elif diff < -thr:
                    st, tone = "스탑스루", "good"
                else:
                    st, tone = ("보합" if not ev["estimated"] else "판단 어려움"), "neutral"
                r.update({"wi": ev["wi"], "diffBp": diff, "status": st, "tone": tone, "method": ev["method"], "estimated": ev["estimated"]})
            else:
                r.update({"status": "기록 없음", "tone": "neutral"})
            rows.append(r)
        L = rows[-min(4, len(lst)):][0]
        if "diffBp" in L:
            md_ = f"{int(L['date'][5:7])}/{int(L['date'][8:10])}"
            est = " 추정" if L.get("estimated") else ""
            what = {"스탑스루": "수요 강함", "테일": "수요 약함"}.get(L["status"], "예상 수준")
            now_y = f"(현재 {cur[name]:.2f}%)" if name in cur else ""
            ind = f", 간접입찰 {L['indirect']:.1f}%" if L.get("indirect") is not None else ""
            ind += f", 프라이머리 딜러 {L['dealer']:.1f}%" if L.get("dealer") is not None else ""
            head.append(f"{name}{now_y} {md_} 입찰 {L['status']}({L['diffBp']:+.1f}bp{est}, {what}{ind})")
            kw.append({"word": f"{name} 입찰 {L['month']}", "delta": f"{L['status']} {L['diffBp']:+.1f}bp", "tone": L["tone"],
                       "source": "TreasuryDirect"})
        if avg_btc and rows:
            for r in rows:
                if r["term"] == name and r["latest"]:
                    r["btcAvg"] = round(avg_btc, 2)
    if not rows:
        return None, "", []
    card = {
        "title": "미 국채 입찰 결과 (10년물 · 20년물)",
        "rows": rows,
        **({"current": {"10년물": cur["10년물"], "20년물": cur["20년물"],
                        "asOf": f"{int(cur['asOf'][5:7])}/{int(cur['asOf'][8:10])}"}} if cur else {}),
        "explain": ("국채 입찰에서 실제 낙찰금리가 마감 직전(오후 1시 ET) 시장금리보다 낮으면 '스탑스루'(사려는 사람이 많아 비싸게 팔림, 수요 강함), "
                    "높으면 '테일'(금리를 더 얹어 줘야 팔림, 수요 약함)입니다. 테일이 이어지면 장기금리 상승 압력, 스탑스루는 하락 요인으로 봅니다. "
                    "10년물은 매달 둘째 주, 20년물은 매달 셋째 주 무렵 입찰합니다. 응찰률(bid-to-cover)이 높고 간접입찰(해외 중앙은행·기관 등이 딜러를 통해 낸 수요) 비중이 클수록 수요가 강하고, 다 팔리지 않은 물량을 떠안는 프라이머리 딜러 비중이 낮을수록 수요가 좋았다는 뜻입니다."),
        "source": "낙찰금리·응찰률: TreasuryDirect. 현재 금리: 재무부 일별 국채금리(전 영업일). 비교 금리: 10년물 Yahoo ^TNX 오후 1시, 20년물은 무료 실시간 시세가 없어 재무부 종가로 추정(±1bp 이내는 '판단 어려움').",
    }
    return card, ("국채 입찰: " + ", ".join(head) + ".") if head else "", kw


def build_macro(today):
    try:
        cache = json.load(open(MACRO_CACHE, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        cache = {}
    start = (today - dt.timedelta(days=800)).isoformat()

    # 1) 기준금리 (목표 범위 상단·하단)
    fed = None
    try:
        up, lo = fred("DFEDTARU", start), fred("DFEDTARL", start)
        lo_map = dict(lo)
        cur_d, cur_u = up[-1]
        cur_l = lo_map.get(cur_d, lo[-1][1])
        chg_d, chg_bp = None, 0
        for i in range(len(up) - 1, 0, -1):
            if up[i][1] != up[i - 1][1]:
                chg_d, chg_bp = up[i][0], round((up[i][1] - up[i - 1][1]) * 100)
                break
        yr = [v for d, v in up if d >= (today - dt.timedelta(days=365)).isoformat()]
        fed = {"lower": cur_l, "upper": cur_u, "asOf": cur_d, "lastChange": chg_d, "lastChangeBp": chg_bp,
               "yearLow": min(yr), "yearHigh": max(yr), "yearAvg": sum(yr) / len(yr)}
        cache["fed"] = fed
    except Exception as e:  # noqa: BLE001
        DEBUG.append(f"fed: {str(e)[:200]}")
        fed = cache.get("fed")
        NOTES.append("기준금리: FRED 수집 실패, 이전 값 유지" if fed else "기준금리: 수집 실패")
    try:
        nf, lf, months = next_fomc(today)
        if nf:
            cache["nextFomc"] = {"start": nf[0].isoformat(), "end": nf[1].isoformat(), "sep": nf[2]}
        if lf:
            cache["lastFomc"] = {"start": lf[0].isoformat(), "end": lf[1].isoformat()}
        if nf:
            try:
                cache["expect"] = {**fomc_expectation(nf[1], months), "meeting": nf[1].isoformat(), "at": today.isoformat()}
            except Exception as e:  # noqa: BLE001
                DEBUG.append(f"fed futures: {str(e)[:200]}")
                NOTES.append("기준금리 선물(시장 예상) 수집 실패")
    except Exception as e:  # noqa: BLE001
        DEBUG.append(f"fomc calendar: {str(e)[:200]}")
    nf = cache.get("nextFomc")
    if nf and nf["end"] < today.isoformat():
        nf = None

    # 2) 근원 CPI (전년비·전월비) + 근원 PCE (연준 목표 기준)
    cpi = None
    try:
        try:
            s, src = fred("CPILFESL", start), "FRED"
        except Exception as e:  # noqa: BLE001
            DEBUG.append(f"cpi fred: {str(e)[:200]}")
            s, src = bls_core_cpi(), "BLS"
        (y1, est1), (y0, _) = yoy(s, -1), yoy(s, -2)
        mom = (s[-1][1] / s[-2][1] - 1) * 100
        cpi = {"month": s[-1][0][:7], "yoy": y1, "yoyPrev": y0, "mom": mom, "src": src, "estimated": est1}
        try:
            p = fred("PCEPILFE", start)
            cpi["pce"], cpi["pceMonth"] = yoy(p, -1)[0], p[-1][0][:7]
        except Exception as e:  # noqa: BLE001
            DEBUG.append(f"pce: {str(e)[:200]}")
            if cache.get("cpi", {}).get("pce") is not None:
                cpi["pce"], cpi["pceMonth"] = cache["cpi"]["pce"], cache["cpi"].get("pceMonth")
        if y1 is None:
            raise RuntimeError("YoY 계산 불가")
        cache["cpi"] = cpi
    except Exception as e:  # noqa: BLE001
        DEBUG.append(f"cpi: {str(e)[:200]}")
        cpi = cache.get("cpi")
        NOTES.append("근원 CPI: 수집 실패, 이전 값 유지" if cpi else "근원 CPI: 수집 실패")

    # 3) 고용보고서: 비농업 일자리(PAYEMS, 천 명) · 실업률 · 시간당 임금
    jobs = None
    try:
        pay = fred("PAYEMS", start)
        ur = fred("UNRATE", start)
        wg = fred("CES0500000003", start)
        ch = [(pay[i][0], pay[i][1] - pay[i - 1][1]) for i in range(1, len(pay))]
        last12 = [c for _, c in ch[-13:-1]]  # 이번 달 직전 12개월
        jobs = {"month": pay[-1][0][:7], "change": ch[-1][1], "prevChange": ch[-2][1],
                "avg12": sum(last12) / len(last12), "hist": [round(c, 1) for _, c in ch[-13:]],
                "unrate": ur[-1][1] if ur[-1][0] == pay[-1][0] else None,
                "unratePrev": ur[-2][1] if len(ur) > 1 and ur[-1][0] == pay[-1][0] else None,
                "wageYoy": yoy(wg, -1)[0] if wg[-1][0] == pay[-1][0] else None,
                "wageMom": (wg[-1][1] / wg[-2][1] - 1) * 100 if wg[-1][0] == pay[-1][0] else None}
        cache["jobs"] = jobs
    except Exception as e:  # noqa: BLE001
        DEBUG.append(f"jobs: {str(e)[:200]}")
        jobs = cache.get("jobs")
        NOTES.append("고용보고서: 수집 실패, 이전 값 유지" if jobs else "고용보고서: 수집 실패")

    auction_card, auction_head, auction_kw = build_auctions(today, cache)

    os.makedirs(os.path.dirname(MACRO_CACHE), exist_ok=True)
    with open(MACRO_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)

    kpis, cards, kw, cal = [], [], [], []
    md = lambda iso: f"{int(iso[5:7])}/{int(iso[8:10])}"  # noqa: E731
    nf_txt = None
    if nf:
        a, b = nf["start"], nf["end"]
        nf_txt = f"{md(a)}~{md(b)}" if a != b else md(a)
        cal.append({"date": a[5:7] + "/" + a[8:10], "event": f"FOMC 회의 ({nf_txt}{', 경제전망 발표' if nf.get('sep') else ''})"})

    head = ""
    ex = cache.get("expect")
    if not (nf and ex and ex.get("meeting") == nf["end"] and (today - dt.date.fromisoformat(ex["at"])).days <= 3):
        ex = None

    if fed:
        rng = f"{fed['lower']:.2f}~{fed['upper']:.2f}%"
        bp, cd = fed["lastChangeBp"], fed["lastChange"]
        recent = cd and (today - dt.date.fromisoformat(cd)).days <= 60
        lf = cache.get("lastFomc")
        # 회의 결과는 다음 날짜부터 적용되어 FRED에 하루 늦게 올라온다 → 그 사이엔 '반영 대기'로 표시
        pending = bool(lf) and fed["asOf"] <= lf["end"]
        if pending:
            change = f"FOMC({md(lf['start'])}~{md(lf['end'])}) 결과 반영 대기"
            dir_, tone = "flat", "neutral"
        elif recent and bp:
            change = f"{bp:+d}bp {'인상' if bp > 0 else '인하'} ({md(cd)})"
            dir_, tone = ("up", "bad") if bp > 0 else ("down", "good")
        else:
            change = "동결" + (f" (마지막 변경 {cd[:4]}/{md(cd)})" if cd else "")
            dir_, tone = "flat", "neutral"
        sub = f"목표 범위 · {md(fed['asOf'])} 기준 · FRED" + (f" · 다음 FOMC {nf_txt}" if nf_txt else "")
        move = new_rng = None
        if ex:
            lb, pr = ex["likelyBp"], ex["prob"]
            move = f"+{lb}bp 인상 {pr}%" if lb > 0 else f"{lb}bp 인하 {pr}%" if lb < 0 else f"동결 {pr}%"
            if not pending:
                new_rng = f"{fed['lower'] + lb / 100:.2f}~{fed['upper'] + lb / 100:.2f}%"
            sub += f" · 시장 예상 {move}"
            head = (f"기준금리: 다음 FOMC({nf_txt}) {move}"
                    + (f" → {new_rng}" if new_rng else f", 예상 금리 {ex['post']:.2f}%") + " (선물 기준).")
        k = {"label": "미 기준금리", "value": rng, "change": change, "dir": dir_, "tone": tone, "sub": sub}
        if fed["yearHigh"] > fed["yearLow"]:
            k["range52"] = {"low": fed["yearLow"], "high": fed["yearHigh"], "avg": round(fed["yearAvg"], 3), "current": fed["upper"],
                            "lowLabel": f"{fed['yearLow']:.2f}%", "highLabel": f"{fed['yearHigh']:.2f}%",
                            "avgLabel": f"{fed['yearAvg']:.2f}%", "currentLabel": f"{fed['upper']:.2f}%"}
        kpis.append(k)
        kw.append({"word": "기준금리", "delta": rng, "tone": tone, "source": "FRED"})
        if ex:
            kw.append({"word": f"FOMC {md(nf['end'])} 예상", "delta": move + (f" → {new_rng}" if new_rng else ""),
                       "tone": "bad" if ex["likelyBp"] > 0 else "good" if ex["likelyBp"] < 0 else "neutral", "source": "연방기금 선물"})
        if pending:
            now_txt = (f"FRED 자료는 {md(fed['asOf'])} 기준 {rng}이며, {md(lf['start'])}~{md(lf['end'])} FOMC 결정은 "
                       "적용일 다음 날 자료에 반영됩니다(뉴스 탭의 기준금리·FOMC 기사 참고).")
        elif recent and bp:
            now_txt = f"최근 {md(cd)}에 {abs(bp)}bp {'인상' if bp > 0 else '인하'}되어 지금은 {rng}입니다."
        else:
            now_txt = f"지금은 {rng}로 유지되고 있습니다" + (f"(마지막 변경 {cd[:4]}년 {md(cd)}, {bp:+d}bp)." if cd else ".")
        cards.append({
            "section": "macro_fed", "title": "미국 기준금리란?",
            "metrics": [{"label": "현재 목표 범위", "value": rng},
                        {"label": "1년 범위", "value": f"{fed['yearLow']:.2f}~{fed['yearHigh']:.2f}%"}]
                       + ([{"label": "다음 FOMC", "value": nf_txt}] if nf_txt else [])
                       + ([{"label": "시장 예상", "value": move + (f" → {new_rng}" if new_rng else f" (예상 금리 {ex['post']:.2f}%)")}] if ex else []),
            "verdict": ("연준(Fed)이 FOMC 회의(1년 8번)에서 정하는 은행 간 초단기 금리(연방기금금리)의 목표 범위입니다. "
                        "올리면 대출·채권 금리가 함께 오르기 쉬워 주식·장기채(TMF)에 부담이고, 내리면 반대입니다. "
                        + now_txt
                        + ((f" 연방기금 선물 가격으로 계산하면 {nf_txt} 회의에서 "
                            + (f"{abs(ex['likelyBp'])}bp {'인상' if ex['likelyBp'] > 0 else '인하'}" if ex["likelyBp"] else "동결")
                            + f" 가능성이 {ex['prob']}%로 가장 높고, 회의 뒤 평균 금리는 {ex['post']:.2f}%로 예상됩니다"
                            "(CME FedWatch와 같은 계산법이며 매일 바뀝니다).") if ex else "")
                        + " 회의가 끝나면 다음 날 아침 자동으로 반영됩니다."),
        })

    if cpi:
        y1, y0, mom = cpi["yoy"], cpi.get("yoyPrev"), cpi["mom"]
        mlabel = f"{int(cpi['month'][5:7])}월"
        diff = None if y0 is None else y1 - y0
        dir_ = "flat" if diff is None or abs(diff) < 0.05 else ("up" if diff > 0 else "down")
        tone = {"up": "bad", "down": "good"}.get(dir_, "neutral")
        est = " · 작년 같은 달 자료가 없어 추정" if cpi.get("estimated") else ""
        k = {"label": f"근원 CPI ({mlabel})", "value": f"{y1:.1f}%" + ("*" if est else ""), "change": f"전월비 {mom:+.1f}%",
             "dir": dir_, "tone": tone,
             "sub": (f"전년비 · 직전달 {y0:.1f}% · {cpi['src']}" if y0 is not None else f"전년비 · {cpi['src']}") + est}
        if cpi.get("pce") is not None:
            k["meter"] = {"value": round(cpi["pce"], 2), "min": 0, "max": 5, "mark": 2,
                          "valueLabel": f"근원 PCE {cpi['pce']:.1f}%", "markLabel": "목표 2%"}
        kpis.append(k)
        kw.append({"word": f"근원 CPI {mlabel}", "delta": f"{y1:.1f}% (전월비 {mom:+.1f}%)", "tone": tone, "source": cpi["src"]})
        gap = y1 - 2
        trend = "" if diff is None else (f" 직전달 {y0:.1f}%보다 {'높아져 물가 압력이 커졌습니다' if diff >= 0.05 else '낮아져 물가가 둔화됐습니다' if diff <= -0.05 else '비슷합니다'}.")
        cards.append({
            "section": "macro_cpi", "title": "근원 CPI란?",
            "metrics": [{"label": f"{mlabel} 전년비", "value": f"{y1:.1f}%", "avg": "2%", "avgLabel": "목표"},
                        {"label": "전월비", "value": f"{mom:+.1f}%"}]
                       + ([{"label": "근원 PCE", "value": f"{cpi['pce']:.1f}%"}] if cpi.get("pce") is not None else []),
            "verdict": ("변동이 큰 식료품·에너지를 뺀 소비자물가 상승률로, 물가의 '기본 흐름'을 보여 줍니다. "
                        "연준 목표(2%, 근원 PCE 기준)보다 높으면 금리 인하가 늦어지거나 인상 압력이 생깁니다. "
                        f"{mlabel} 근원 CPI는 1년 전보다 {y1:.1f}% 올라 목표보다 {abs(gap):.1f}%p {'높습니다' if gap > 0 else '낮습니다'}."
                        + trend + (" (*작년 같은 달 CPI가 발표되지 않아 앞뒤 달로 추정한 값입니다.)" if est else "") + " 매달 중순 미 노동통계국 발표 후 다음 날 아침 자동으로 반영됩니다."),
        })
    if jobs:
        def kn(x, sign=True):  # 천 명 단위 → '6천 명', '6.7만 명'
            sg = ("+" if x > 0 else "-" if x < 0 else "") if sign else ""
            a = abs(x)
            return f"{sg}{a / 10:.1f}만 명" if a >= 10 else f"{sg}{a:.0f}천 명"
        c, av, pc = jobs["change"], jobs["avg12"], jobs["prevChange"]
        mlabel = f"{int(jobs['month'][5:7])}월"
        tone = "bad" if c < 0 else "good" if c >= av * 0.5 else "neutral"
        dir_ = "up" if c > 0 else "down" if c < 0 else "flat"
        ur, urp, wy = jobs.get("unrate"), jobs.get("unratePrev"), jobs.get("wageYoy")
        bits = []
        if ur is not None:
            bits.append(f"실업률 {ur:.1f}%" + (f"(전월 {urp:.1f}%)" if urp is not None else ""))
        if wy is not None:
            bits.append(f"임금 전년비 {wy:+.1f}%")
        hist = jobs.get("hist") or [c]
        lo, hi = min(hist + [0]), max(hist + [0])
        k = {"label": f"미 고용 ({mlabel})", "value": kn(c), "change": f"직전 12개월 평균 {kn(av)}",
             "dir": dir_, "tone": tone, "sub": "비농업 일자리 증감 · " + " · ".join(bits + ["BLS/FRED"])}
        if hi > lo:
            k["meter"] = {"value": round(c - lo, 1), "min": 0, "max": round(hi - lo, 1), "mark": round(av - lo, 1),
                          "valueLabel": f"{mlabel} {kn(c)}", "markLabel": f"12개월 평균 {kn(av)}"}
        kpis.append(k)
        kw.append({"word": f"{mlabel} 고용", "delta": kn(c) + (f" (실업률 {ur:.1f}%)" if ur is not None else ""), "tone": tone, "source": "BLS"})
        if c < 0 and av > 0:
            trend = f"직전 12개월 동안 월평균 {kn(av, False)}씩 늘던 일자리가 {mlabel}에는 {kn(c, False)} 줄어 감소로 돌아섰습니다."
        elif c < 0:
            trend = f"{mlabel} 일자리가 {kn(c, False)} 줄었습니다(직전 12개월 월평균 {kn(av)})."
        elif c < av * 0.5:
            trend = f"{mlabel} 일자리는 {kn(c, False)} 늘었지만 직전 12개월 월평균({kn(av, False)})의 절반에 못 미쳐 둔화됐습니다."
        else:
            trend = f"{mlabel} 일자리가 {kn(c, False)} 늘어 직전 12개월 월평균({kn(av, False)})과 비슷하거나 많았습니다."
        if pc is not None:
            trend += f" 직전달 증감은 {kn(pc)}이었습니다."
        urtxt = ""
        if ur is not None and urp is not None:
            urtxt = f" 실업률은 {ur:.1f}%로 전월({urp:.1f}%)보다 " + ("올랐습니다." if ur > urp else "내렸습니다." if ur < urp else "같습니다.")
        head += f" 고용: {mlabel} 비농업 일자리 {kn(c)}(직전 12개월 평균 {kn(av)})" + (f", 실업률 {ur:.1f}%" if ur is not None else "") + "."
        cards.append({
            "section": "macro_jobs", "title": "미국 고용보고서란?",
            "metrics": [{"label": f"{mlabel} 비농업 일자리", "value": kn(c)},
                        {"label": "직전 12개월 평균", "value": kn(av)}]
                       + ([{"label": "실업률", "value": f"{ur:.1f}%"}] if ur is not None else [])
                       + ([{"label": "시간당 임금 전년비", "value": f"{wy:+.1f}%"}] if wy is not None else []),
            "verdict": ("미 노동통계국(BLS)이 보통 매달 첫째 금요일에 발표하는 지난달 일자리 통계로, 미국 경기와 금리 방향을 가늠하는 가장 중요한 지표 중 하나입니다. "
                        "일자리가 크게 줄면 경기 둔화 신호라 금리 인하 기대가 커지고, 많이 늘고 임금이 빠르게 오르면 금리 인상 압력이 됩니다. "
                        + trend + urtxt
                        + " 숫자는 발표 뒤 수정될 수 있고, 시장 예상치(컨센서스)는 무료 자료가 없어 넣지 않았습니다. 발표 다음 날 아침 자동으로 반영됩니다."),
        })
    if auction_head:
        head += " " + auction_head
    if auction_card:
        pairs = []
        for t in ("10년물", "20년물"):
            L = next((r for r in auction_card["rows"] if r["term"] == t and r["latest"]), None)
            if not L:
                continue
            bp = f"{L['diffBp']:+.1f}bp" + ("*" if L.get("estimated") else "") if L.get("diffBp") is not None else ""
            P = next((r for r in auction_card["rows"] if r["term"] == t and not r["latest"]), None)
            ind = None
            if L.get("indirect") is not None:
                ind = f"간접 {L['indirect']:.1f}%"
                if P and P.get("indirect") is not None:
                    ind += f" (전월 {P['indirect']:.1f}%)"
            dlr = None
            if L.get("dealer") is not None:
                dlr = f"딜러 {L['dealer']:.1f}%"
                if P and P.get("dealer") is not None:
                    dlr += f" (전월 {P['dealer']:.1f}%)"
            pairs.append({"name": f"{t} {L['month']}", "high": f"{L['high']:.3f}%", "status": L["status"], "bp": bp, "tone": L["tone"],
                          **({"indirect": ind} if ind else {}), **({"dealer": dlr} if dlr else {})})
        if pairs:
            cur = auction_card.get("current") or {}
            kpis.append({"label": "미 국채 입찰", "pairs": pairs,
                         "sub": "낙찰금리 · 오후 1시 시장금리 대비 차이" + (" · *추정" if any("*" in x["bp"] for x in pairs) else "")
                                + (f" · 현재 10Y {cur['10년물']:.2f}% · 20Y {cur['20년물']:.2f}%" if cur else "")})
    kw += auction_kw
    return kpis, cards, kw, cal, head.strip(), auction_card


def main():
    now = dt.datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    kpis, extra = [], {}
    us_date = None
    for label, y, s_, kind, unit in ASSETS:
        s, src = series(label, y, s_)
        if not s:
            kpis.append({"label": label, "value": "–", "change": "수집 실패", "dir": "flat", "tone": "neutral", "sub": ""})
            continue
        k = build_kpi(label, s, kind, unit, src)
        if label == "S&P 500":
            us_date = s[-1][0].strftime("%m/%d")
        kpis.append(k)
    for label, y, s_ in EXTRA:
        s, _ = series(label, y, s_)
        if s:
            extra[label] = (s[-1][1], s[-2][1])
    by = {k["label"]: k for k in kpis}
    # 보조 정보
    if "TMF" in by and "TLT" in extra and "range52" in by["TMF"]:
        c1, c0 = extra["TLT"]
        by["TMF"]["sub"] += f" · TLT ${c1:.2f} ({(c1 / c0 - 1) * 100:+.2f}%)"
    if "미 국채 30년물" in by and "미 국채 10년물" in extra and "range52" in by["미 국채 30년물"]:
        by["미 국채 30년물"]["sub"] += f" · 10Y {extra['미 국채 10년물'][0]:.2f}%"
    if "나스닥 100" in by and "TQQQ" in by and by["나스닥 100"].get("_pct") is not None and by["TQQQ"].get("_pct") is not None:
        by["나스닥 100"]["sub"] += f" · TQQQ {by['TQQQ']['_pct']:+.2f}% vs NDX {by['나스닥 100']['_pct']:+.2f}%"

    mk, mcards, mkw, mcal, mhead, mauction = build_macro(now.date())
    kpis += mk

    items = fetch_news()
    sections, mer = build_sections(items)

    kw = []
    for lbl, word in (("TMF", "TMF"), ("미 국채 30년물", "미 30년물"), ("S&P 500", "S&P 500"), ("나스닥 100", "나스닥 100"),
                      ("TQQQ", "TQQQ"), ("SCHD", "SCHD"), ("코스피", "코스피"), ("원/달러", "원/달러")):
        k = by.get(lbl)
        if not k or "range52" not in k:
            continue
        if k["_bp"] is not None:
            delta = f"{k['_bp']:+.1f}bp ({k['_v']:.3f}%)"
        elif lbl == "원/달러":
            delta = k["change"].split(" ")[0] + f" ({k['_v']:,.1f}원)"
        else:
            delta = f"{k['_pct']:+.2f}%"
        kw.append({"word": word, "delta": delta, "tone": k["tone"], "source": "Yahoo" if "Yahoo" in k["sub"] else "Stooq"})
    if mer:
        m = max(mer, key=lambda i: i["when"])
        t = m["title"] if len(m["title"]) <= 14 else m["title"][:13] + "…"
        kw.append({"word": "메르: " + t, "delta": m["when"].astimezone(KST).strftime("%m/%d"), "tone": "neutral", "source": "메르의 블로그"})

    kw += mkw

    def part(lbl, short_name):
        k = by.get(lbl)
        if not k or "range52" not in k:
            return None
        return f"{short_name} {k['change'] if k['_bp'] is None else k['value'][:-2] + '%(' + k['change'] + ')'}"
    parts = [p for p in (part("S&P 500", "S&P 500"), part("나스닥 100", "나스닥 100"), part("미 국채 30년물", "미 30년물"),
                         part("TMF", "TMF"), part("코스피", "코스피")) if p]
    headline = "(자동 요약) " + ", ".join(parts) + "." + (" " + mhead if mhead else "")

    for k in kpis:
        for f in ("_pct", "_bp", "_v"):
            k.pop(f, None)

    doc = {
        "date": today,
        "generatedAt": f"{now.strftime('%m/%d %H:%M')} KST 자동 수집 (미국 {us_date or '?'} 종가)",
        "headline": headline,
        "keywords": kw,
        "kpis": kpis,
        "valuations": mcards,
        **({"auctions": mauction} if mauction else {}),
        "calendar": mcal,
        "sections": sections,
        "notes": ["무료 자동판: AI 요약·판단 없이 시세(Yahoo/Stooq), 기준금리·근원 CPI(FRED), RSS 제목만 모읍니다. FOMC 확률·PBR 등은 포함하지 않습니다.",
                  "색은 규칙 기반입니다: 주가·TMF·SCHD 상승 = 빨강, 금리 상승 = 파랑, 환율은 회색."] + NOTES[:4],
    }

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    try:
        days = json.load(open(OUT, encoding="utf-8"))
        if not isinstance(days, list):
            days = []
    except Exception:  # noqa: BLE001
        days = []
    days = [d for d in days if isinstance(d, dict) and d.get("date") != today]
    days.append(doc)
    days.sort(key=lambda d: d["date"], reverse=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(days[:60], f, ensure_ascii=False)

    ok = sum(1 for k in kpis if "range52" in k)
    msg = f"📊 {now.strftime('%m/%d')} 무료 브리핑 · " + " · ".join(
        f"{x['word']} {x['delta'].split(' ')[0] if x['word'] != '미 30년물' else x['delta']}" for x in kw[:5] if not x["word"].startswith("메르"))
    if ok < len(kpis):
        msg += f" · ⚠️ 시세 {len(kpis) - ok}개 실패"
    with open(os.path.join(ROOT, "free", "data", "last_message.txt"), "w", encoding="utf-8") as f:
        f.write(msg)
    hk = [i for i in items if i["src"] == "한국경제"]
    DEBUG.append(f"hankyung items={len(hk)} sample={[(i['title'][:30], i['url'][:60], i['when'].isoformat()) for i in hk[:3]]}")
    with open(os.path.join(ROOT, "free", "data", "debug.json"), "w", encoding="utf-8") as f:
        json.dump({"at": now.isoformat(), "notes": NOTES, "debug": DEBUG}, f, ensure_ascii=False, indent=1)
    print(msg)
    print("\n".join(NOTES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
