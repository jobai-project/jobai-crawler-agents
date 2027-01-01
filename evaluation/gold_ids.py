"""정답용 공고 ID 목록을 만든다. 사람이 보는 화면(브라우저가 그린 DOM)에서 뽑는다.

에이전트와 코드를 공유하지 않는다: agent, collector, evaluation 의 어떤 모듈도 불러오지 않고(테스트로 확인),
에이전트가 쓰는 목록 API 응답이 아니라 화면에 그려진 공고를 센다. LLM 도 쓰지 않는다.

  python evaluation/gold_ids.py --company acme --url https://acme.com/jobs --item "li.card" \\
      --id-regex "/jobs/(\\d+)" --title ".card_title" [--next "a.next" | --scroll] [--total ".count"] --out <정답 폴더>/acme.yaml

만든 파일의 id_check 세 항목을 사람이 화면과 대조해 true 로 바꾸기 전에는 채점기가 받지 않는다.
접속 규칙: robots.txt 확인, 같은 호스트 요청 3초 간격, 403·429·503·캡차면 즉시 중단.
"""
import argparse, hashlib, os, re, sys, time
import urllib.error, urllib.request, urllib.robotparser
from datetime import datetime
from urllib.parse import urljoin, urlsplit

import yaml

UA = "Mozilla/5.0 (compatible; careers-page-check/0.1)"
WALL = re.compile(r"_cf_chl_opt|<title>\s*(?:just a moment|attention required)|captcha-delivery\.com|px-captcha"
                  r"|class=[\"'][^\"']*\b(?:g-recaptcha|h-captcha|cf-turnstile)\b", re.I)


class Stop(Exception):
    """더 접속하지 않고 끝낸다."""


class Gate:
    """robots.txt 와 요청 간격."""

    def __init__(self, gap):
        self.gap, self.last, self.rules, self.reason = gap, {}, {}, None

    def wait(self, host):
        left = self.gap - (time.monotonic() - self.last.get(host, -1e9))
        if left > 0:
            time.sleep(left)
        self.last[host] = time.monotonic()

    def robots(self, url):
        """True 허용, False 금지, None 확인 불가."""
        u = urlsplit(url)
        if u.netloc not in self.rules:
            self.wait(u.netloc)
            rp = urllib.robotparser.RobotFileParser()
            try:
                req = urllib.request.Request(f"{u.scheme}://{u.netloc}/robots.txt", headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as r:
                    text = r.read().decode("utf-8", "replace")
                rp = None if WALL.search(text) else rp
                if rp:
                    rp.parse(text.splitlines())
            except urllib.error.HTTPError as e:
                rp = rp if 400 <= e.code < 500 and e.code not in (401, 403, 429) else None
                if rp:
                    rp.parse([])
            except Exception:
                rp = None
            self.rules[u.netloc] = rp
        rp = self.rules[u.netloc]
        return None if rp is None else rp.can_fetch("careers-page-check", url)


def read_items(page, item, id_regex, title):
    rows = page.eval_on_selector_all(item, """(els, sel) => els.map(e => {
        const t = sel ? e.querySelector(sel) : e;
        return [e.outerHTML, (t ? t.innerText : '').trim(), e.offsetParent !== null];
    })""", title)
    out, bad = [], 0
    for html, text, visible in rows:
        m = re.search(id_regex, html)
        if not visible:
            continue
        if m and text:
            out.append((m.group(1), re.sub(r"\s+", " ", text)))
        else:
            bad += 1
    return out, bad


def crawl(url, item, id_regex, title=None, nxt=None, scroll=False, total=None, gap=3.0, max_pages=60):
    from playwright.sync_api import sync_playwright
    gate, home = Gate(gap), urlsplit(url).netloc
    seen, order, bad, shown = {}, [], 0, None

    def on_route(route):
        q = route.request
        if gate.reason or not q.url.startswith("http") or q.resource_type in ("image", "font", "media"):
            return route.abort()
        ok = gate.robots(q.url)
        if q.is_navigation_request() and q.frame == page.main_frame and not ok:
            gate.reason = "robots.txt " + ("금지" if ok is False else "확인 불가") + ": " + q.url
        if not ok:
            return route.abort()
        gate.wait(urlsplit(q.url).netloc)
        route.continue_()

    def on_response(r):
        main = r.request.is_navigation_request() and r.frame == page.main_frame
        if r.status in (403, 429, 503) and (main or urlsplit(r.url).netloc == home):
            gate.reason = f"HTTP {r.status}: {r.url}"

    def on_request(q):
        if q.redirected_from and q.is_navigation_request() and not gate.robots(q.url):
            gate.reason = "리다이렉트 대상 robots.txt 금지 또는 확인 불가: " + q.url

    def settle():
        try:
            page.wait_for_load_state("networkidle", timeout=120000)
        except Exception:
            pass
        page.wait_for_timeout(700)
        if gate.reason is None and WALL.search(page.content()):
            gate.reason = "캡차"
        if gate.reason:
            raise Stop(gate.reason)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_context(user_agent=UA, locale="ko-KR", service_workers="block").new_page()
            page.route("**/*", on_route); page.on("response", on_response); page.on("request", on_request)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=120000)
            except Exception as e:
                raise Stop(gate.reason or f"열지 못함: {e}")
            settle()
            if total:
                m = re.search(r"\d[\d,]*", page.inner_text(total))
                shown = int(m.group().replace(",", "")) if m else None
            pages = 0
            while True:
                rows, miss = read_items(page, item, id_regex, title)
                fresh = [r for r in rows if r[0] not in seen]
                for i, t in fresh:
                    seen[i] = t; order.append(i)
                bad = max(bad, miss); pages += 1
                if pages >= max_pages:
                    raise Stop(f"{max_pages}쪽을 넘었습니다. 선택자를 확인하세요.")
                if nxt:
                    btn = page.query_selector(nxt)
                    if not btn or not btn.is_visible() or btn.is_disabled() or btn.get_attribute("aria-disabled") == "true" or (pages > 1 and not fresh):
                        break
                    btn.click()
                elif scroll:
                    if pages > 1 and not fresh:
                        break
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                else:
                    break
                settle()
        finally:
            browser.close()
    if not order:
        raise Stop("공고를 하나도 찾지 못했습니다. --item, --id-regex 를 확인하세요.")
    return [(i, seen[i]) for i in order], shown, bad, pages


def skeleton(company, url, rows, shown):
    """표본(ID 의 sha256 순 앞 10건)에만 채울 칸을 만든다. 채점기는 빈 칸이 남은 파일을 받지 않는다."""
    pick = set(sorted((i for i, _ in rows), key=lambda i: hashlib.sha256(i.encode()).hexdigest())[:10])
    posts = []
    for i, t in rows:
        p = {"job_ids": [i], "title": t}
        if i in pick:
            p.update({k: "TODO" for k in ("apply_urls", "deadline", "location", "description_includes")})
        posts.append(p)
    return {"company": company, "entry_url": url, "snapshot_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "annotator": None, "reviewer": None, "page_total": shown,
            "id_check": {"total_matches": False, "first_matches": False, "last_matches": False}, "excluded": [], "postings": posts}


def main():
    ap = argparse.ArgumentParser()
    for k in ("--company", "--url", "--item", "--id-regex", "--out"):
        ap.add_argument(k, required=True)
    for k in ("--title", "--next", "--total"):
        ap.add_argument(k)
    ap.add_argument("--scroll", action="store_true")
    a = ap.parse_args()
    if os.path.exists(a.out):
        raise SystemExit(f"이미 있는 파일은 덮어쓰지 않습니다: {a.out}")
    try:
        rows, shown, bad, pages = crawl(a.url, a.item, a.id_regex, a.title, a.next, a.scroll, a.total)
    except Stop as e:
        raise SystemExit(f"중단: {e}")
    with open(a.out, "x", encoding="utf-8") as f:
        yaml.safe_dump(skeleton(a.company, a.url, rows, shown), f, allow_unicode=True, sort_keys=False)
    print(f"저장: {a.out}\n아래를 화면과 직접 대조하세요 ({a.url})")
    print(f"  총건수  화면 표시 {shown if shown is not None else '없음(직접 세기)'} / 수집 {len(rows)} ({pages}쪽)")
    print(f"  첫 공고  {rows[0][0]}  {rows[0][1]}\n  끝 공고  {rows[-1][0]}  {rows[-1][1]}")
    if bad:
        print(f"  주의: ID 나 제목을 읽지 못한 항목 {bad}개")
    if shown is not None and shown != len(rows):
        print("  주의: 화면 총건수와 수집 건수가 다릅니다")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
