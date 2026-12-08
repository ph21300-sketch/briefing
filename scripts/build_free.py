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
        t = m["title"] if len(m["title"]) <= 22 else m["title"][:21] + "…"
        kw.append({"word": "메르 최신글: " + t, "delta": m["when"].astimezone(KST).strftime("%m/%d"), "tone": "neutral", "source": "메르의 블로그"})

    def part(lbl, short_name):
        k = by.get(lbl)
        if not k or "range52" not in k:
            return None
        return f"{short_name} {k['change'] if k['_bp'] is None else k['value'][:-2] + '%(' + k['change'] + ')'}"
    parts = [p for p in (part("S&P 500", "S&P 500"), part("나스닥 100", "나스닥 100"), part("미 국채 30년물", "미 30년물"),
                         part("TMF", "TMF"), part("코스피", "코스피")) if p]
    headline = "(자동 요약) " + ", ".join(parts) + "."

    for k in kpis:
        for f in ("_pct", "_bp", "_v"):
            k.pop(f, None)

    doc = {
        "date": today,
        "generatedAt": f"{now.strftime('%m/%d %H:%M')} KST 자동 수집 (미국 {us_date or '?'} 종가)",
        "headline": headline,
        "keywords": kw,
        "kpis": kpis,
        "sections": sections,
        "notes": ["무료 자동판: AI 요약·판단 없이 시세(Yahoo/Stooq)와 RSS 제목만 모읍니다. FOMC 확률·CPI·PBR 등은 포함하지 않습니다.",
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
