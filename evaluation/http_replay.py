"""HTTP 녹화·재생.

record : 저장된 응답이 있으면 그것을 쓰고, 없으면 접속해 저장한다.
         접속 전과 리다이렉트마다 robots.txt 확인, 같은 호스트 요청 간격 유지.
         403·429·503·캡차가 한 번이라도 나오거나 robots.txt 를 확인할 수 없으면 그 회사 전체를 멈춘다.
         멈춘 사실은 stopped.json 에 남아 다시 실행해도 접속하지 않는다.
replay : 저장된 응답만 쓴다. 없으면 ReplayMiss. 네트워크 코드에 도달하지 않는다.

ReplayMiss 가 BaseException 인 이유: probe 와 상세 수집은 `except Exception` 으로 오류를 삼킨다.
일반 예외로 던지면 '저장 안 됨'이 '사이트 접속 실패'로 둔갑해 다른 결과가 정상처럼 나온다.
"""
from __future__ import annotations
import contextlib
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit, unquote

import httpx

from agent.probe import BROWSER_HEADERS

# collector.engine.collect 가 client 없이 돌 때 쓰는 헤더와 같아야 한다 (tests 에서 대조)
COLLECT_HEADERS = {"User-Agent": "Mozilla/5.0 (joba-collector/0.1)"}
_KEEP_HEADERS = ("content-type", "last-modified", "etag", "retry-after")
_SECRET_HEADERS = {"cookie", "authorization", "proxy-authorization", "x-api-key"}


class ReplayMiss(BaseException):
    """재생 중 저장되지 않은 요청."""


class PolicyDenied(httpx.HTTPError):
    """robots.txt 금지 또는 사이트 중단. 에이전트에는 일반 접속 실패로 보인다."""


STOP_STATUS = (403, 429, 503)
MAX_REDIRECTS = 20
# 차단 화면에만 나오는 표시와, 화면에 놓인 캡차 위젯. 스크립트만 불러오는 경우는 세지 않는다.
_CAPTCHA = re.compile(
    r"_cf_chl_opt|<title>\s*(?:just a moment|attention required)|captcha-delivery\.com|px-captcha|/_Incapsula_Resource"
    r"|class=[\"'][^\"']*\b(?:g-recaptcha|h-captcha|cf-turnstile)\b", re.I)


def captcha_in(headers, text: str) -> bool:
    if headers.get("cf-mitigated", "").lower() == "challenge" or "x-datadome-captcha" in headers:
        return True
    return "html" in headers.get("content-type", "").lower() and bool(_CAPTCHA.search(text))


def site_of(host: str) -> str:
    """같은 사이트인지 볼 때 쓰는 도메인. careers.acme.co.kr → acme.co.kr"""
    p = host.split(":")[0].lower().split(".")
    return ".".join(p[-3:] if len(p) > 2 and len(p[-1]) == 2 and p[-2] in ("co", "com", "or", "ne", "go", "ac", "re") else p[-2:])


# ---------- robots.txt (RFC 9309: 가장 긴 규칙 우선, * 와 $ 지원) ----------
def robots_allows(text: str, path: str, agents=("joba-collector",)) -> bool:
    groups, names, rules, in_rules = [], [], [], False
    for line in text.splitlines():
        key, sep, val = line.split("#", 1)[0].partition(":")
        key, val = key.strip().lower(), val.strip()
        if not sep:
            continue
        if key == "user-agent":
            if in_rules:
                groups.append((names, rules))
                names, rules, in_rules = [], [], False
            names.append(val.lower())
        elif key in ("allow", "disallow"):
            in_rules = True
            if val:
                rules.append((key == "allow", unquote(val)))
    groups.append((names, rules))
    mine = [r for n, rs in groups if any(a in n for a in agents) for r in rs]
    if not any(any(a in n for a in agents) for n, _ in groups):
        mine = [r for n, rs in groups if "*" in n for r in rs]
    best = (-1, True)
    for allow, pat in mine:
        rx = re.escape(pat).replace(r"\*", ".*")
        rx = rx[:-2] + "$" if rx.endswith(r"\$") else rx
        if re.match(rx, unquote(path)):
            best = max(best, (len(pat), allow))
    return best[1]


class Store:
    """회사 1곳의 녹화 저장소이자, 그래프에 `_client` 로 주입하는 객체."""

    def __init__(self, root: str, mode: str, interval: float = 3.0, sleep=time.sleep):
        if mode not in ("record", "replay"):
            raise ValueError(mode)
        self.root, self.mode, self.interval, self._sleep = root, mode, interval, sleep
        self.entries: dict[str, dict] = {}
        self.misses: list[str] = []
        self.denied: list[str] = []
        self.live_requests = 0
        self._last: dict[str, float] = {}
        self._robots: dict[str, str | None] = {}
        self.stopped: str | None = None          # 멈춘 사유. 회사 단위
        self._open: list[httpx.Client] = []
        self._adjust = 0.0
        path = os.path.join(root, "index.jsonl")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    e = json.loads(line)
                    self.entries[e["key"]] = e
        elif mode == "replay":
            raise FileNotFoundError(f"녹화가 없습니다: {path}")
        stop = os.path.join(root, "stopped.json")
        if mode == "record" and os.path.exists(stop):
            with open(stop, encoding="utf-8") as f:
                self.stopped = json.load(f)["reason"]

    # 저장 응답을 쓴 만큼 실제 걸렸던 시간을 더하고, 예의상 기다린 시간은 뺀다.
    def clock_adjust(self) -> float:
        return self._adjust

    def scoped(self, role: str) -> "Scoped":
        return Scoped(self, role)

    def close(self):
        for c in self._open:
            c.close()
        self._open.clear()

    # ---------- 저장 ----------
    def _save(self, entry: dict, body: bytes | None = None):
        os.makedirs(os.path.join(self.root, "bodies"), exist_ok=True)
        if body is not None:
            entry["sha256"] = hashlib.sha256(body).hexdigest()
            entry["body_file"] = f"bodies/{entry['sha256']}.bin"
            with open(os.path.join(self.root, entry["body_file"]), "wb") as f:
                f.write(body)
        entry["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.entries[entry["key"]] = entry
        with open(os.path.join(self.root, "index.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def body(self, entry) -> bytes:
        with open(os.path.join(self.root, entry["body_file"]), "rb") as f:
            data = f.read()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise RuntimeError(f"녹화 파일이 바뀌었습니다: {entry['body_file']}")
        return data

    def _respond(self, e) -> httpx.Response:
        if e.get("error"):
            cls = getattr(httpx, e["error"]["type"], None)
            if e["error"]["type"] == "PolicyDenied":
                cls = PolicyDenied
            if not (isinstance(cls, type) and issubclass(cls, (httpx.HTTPError, httpx.InvalidURL))):
                raise RuntimeError(e["error"]["message"])
            raise cls(e["error"]["message"])
        return httpx.Response(e["status"], headers=e["headers"], content=self.body(e),
                              request=httpx.Request(e["method"], e["final_url"]))

    # ---------- 접속 규칙 ----------
    def _wait(self, host):
        gap = self.interval - (time.monotonic() - self._last.get(host, -1e9))
        if gap > 0:
            self._sleep(gap)
        self._last[host] = time.monotonic()

    def _stop(self, why: str) -> str:
        if self.stopped is None:
            self.stopped = why
            os.makedirs(self.root, exist_ok=True)
            with open(os.path.join(self.root, "stopped.json"), "w", encoding="utf-8") as f:
                json.dump({"reason": why, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, f, ensure_ascii=False)
        return self.stopped

    def _load_robots(self, scheme, host) -> str | None:
        """robots.txt 본문. 없으면(404 등) 빈 문자열, 확인할 수 없으면 None."""
        try:
            with httpx.Client(headers=COLLECT_HEADERS) as c:
                r = None
                for _ in range(6):
                    self._wait(host if r is None else r.next_request.url.netloc.decode())
                    r = c.request("GET", f"{scheme}://{host}/robots.txt", timeout=20.0) if r is None else c.send(r.next_request)
                    if not r.has_redirect_location:
                        break
        except Exception:
            return None
        if r.status_code == 200:
            return None if captcha_in(r.headers, r.text) else r.text
        return "" if 400 <= r.status_code < 500 and r.status_code not in (401, *STOP_STATUS) else None

    def _policy(self, url: str) -> str | None:
        """접속해도 되면 None, 아니면 사유."""
        if self.stopped:
            return self.stopped
        u = urlsplit(url)
        host = u.netloc
        if host not in self._robots:
            text = self._robots[host] = self._load_robots(u.scheme, host)
            os.makedirs(os.path.join(self.root, "robots"), exist_ok=True)
            with open(os.path.join(self.root, "robots", host.replace(":", "_") + ".json"), "w", encoding="utf-8") as f:
                json.dump({"host": host, "text": text}, f, ensure_ascii=False, indent=1)
        text = self._robots[host]
        if text is None:
            return self._stop(f"robots.txt 확인 불가: {host}")
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        return None if robots_allows(text, path) else "robots.txt 금지"

    def _enter(self, url: str) -> str | None:
        start = time.perf_counter()
        why = self._policy(url)
        if why is None:
            self._wait(urlsplit(url).netloc)
        self._adjust -= time.perf_counter() - start
        return why

    def _watch(self, url: str, status: int, headers, text: str):
        if status in STOP_STATUS:
            self._stop(f"HTTP {status} 이후 사이트 중단: {url}")
        elif captcha_in(headers, text):
            self._stop(f"캡차 이후 사이트 중단: {url}")

    # ---------- 요청 ----------
    def request(self, scoped, method, url, kw) -> httpx.Response:
        args = {k: v for k, v in kw.items() if k in ("params", "json", "headers")}
        with httpx.Client() as c:
            full = str(c.build_request(method, url, **args).url.copy_with(fragment=None))
        body = json.dumps(kw["json"], sort_keys=True, ensure_ascii=False) if kw.get("json") is not None else None
        key = " ".join([scoped.role, method.upper(), full, hashlib.sha256(body.encode()).hexdigest()[:16] if body else "-"])
        hit = self.entries.get(key)
        if hit:
            self._adjust += hit.get("elapsed", 0.0)
            return self._respond(hit)
        if self.mode == "replay":
            self.misses.append(key)
            raise ReplayMiss(key)
        entry = {"key": key, "role": scoped.role, "method": method.upper(), "url": full, "json_body": kw.get("json"),
                 "request_headers": {k: v for k, v in (kw.get("headers") or {}).items() if k.lower() not in _SECRET_HEADERS}}
        target, r, spent, hops = full, None, 0.0, 0
        with scoped.client() as c:
            while True:                              # 리다이렉트도 한 단계씩 규칙을 확인하고 따라간다
                why = self._enter(target)
                if why:
                    self.denied.append(f"{why}: {target}")
                    entry.update(elapsed=round(spent, 4), error={"type": "PolicyDenied", "message": why})
                    self._save(entry)
                    return self._respond(entry)
                self.live_requests += 1
                start = time.perf_counter()
                try:
                    r = c.request(method, url, follow_redirects=False, **kw) if r is None else c.send(r.next_request, follow_redirects=False)
                    if r.has_redirect_location and hops >= MAX_REDIRECTS:
                        raise httpx.TooManyRedirects("Exceeded maximum allowed redirects.")
                except Exception as e:
                    entry.update(elapsed=round(spent + time.perf_counter() - start, 4),
                                 error={"type": type(e).__name__, "message": str(e)})
                    self._save(entry)
                    raise
                spent += time.perf_counter() - start
                self._watch(target, r.status_code, r.headers, r.text)
                if not r.has_redirect_location:
                    break
                hops += 1
                target = str(r.next_request.url.copy_with(fragment=None))
        final = str(r.url.copy_with(fragment=None))
        entry.update(elapsed=round(spent, 4), status=r.status_code, final_url=final,
                     redirected=hops > 0,
                     headers={k: r.headers[k] for k in _KEEP_HEADERS if k in r.headers})
        self._save(entry, r.content)
        return self._respond(entry)

    @contextlib.contextmanager
    def _guard_browser(self, entry_url):
        """에이전트 코드는 그대로 두고, 그 안에서 열리는 브라우저 페이지에 접속 규칙을 건다.
        화면 이동은 robots.txt 확인, 같은 사이트의 403·429·503·캡차는 즉시 중단(이후 요청 전부 취소).
        서버 리다이렉트는 브라우저가 이미 따라간 뒤에 알 수 있어, 확인에 실패하면 그 뒤를 막는다."""
        try:
            from playwright.sync_api import Browser
        except Exception:
            yield
            return
        original, store, home = Browser.new_page, self, site_of(urlsplit(entry_url).netloc)

        def new_page(browser, **kw):
            page = original(browser, **kw)

            def on_route(route):
                req = route.request
                if not store.stopped and req.is_navigation_request() and req.url.startswith("http") and req.url != entry_url:
                    if store._policy(req.url):
                        return route.abort()
                return route.abort() if store.stopped else route.continue_()

            def on_request(req):
                if req.redirected_from and req.is_navigation_request() and store._policy(req.url):
                    store._stop(f"리다이렉트 대상 접속 금지: {req.url}")

            def on_response(resp):
                if site_of(urlsplit(resp.url).netloc) != home and not resp.request.is_navigation_request():
                    return                           # 광고·분석 도구의 403 은 이 사이트의 차단이 아니다
                text = ""
                if resp.request.resource_type == "document" and not 300 <= resp.status < 400:
                    try:
                        text = resp.text()
                    except Exception:
                        pass
                store._watch(resp.url, resp.status, resp.headers, text)

            page.route("**/*", on_route)
            page.on("request", on_request)
            page.on("response", on_response)
            return page

        Browser.new_page = new_page
        try:
            yield
        finally:
            Browser.new_page = original

    def discover_api(self, entry_url, finder):
        """브라우저 탐색은 결과(찾은 API 1건 또는 없음)를 통째로 녹화한다."""
        key = f"browser GET {entry_url} -"
        e = self.entries.get(key)
        if e is None:
            if self.mode == "replay":
                self.misses.append(key)
                raise ReplayMiss(key)
            e = {"key": key, "role": "browser", "method": "GET", "url": entry_url}
            why = self._enter(entry_url)
            start = time.perf_counter()
            if why:
                self.denied.append(f"{why}: {entry_url}")
                e["error"] = {"type": "PolicyDenied", "message": why}
            else:
                self.live_requests += 1
                try:
                    with self._guard_browser(entry_url):
                        e["hit"] = finder(entry_url)
                    if self.stopped:
                        self.denied.append(f"{self.stopped}: {entry_url}")
                        e["error"] = {"type": "PolicyDenied", "message": self.stopped}
                except Exception as ex:
                    e["error"] = {"type": type(ex).__name__, "message": str(ex)}
            e["elapsed"] = round(time.perf_counter() - start, 4)
            self._save(e)
        else:
            self._adjust += e.get("elapsed", 0.0)
        if e.get("error"):
            raise RuntimeError(e["error"]["message"])
        return json.loads(json.dumps(e["hit"]))


class Scoped:
    """원래 코드의 두 가지 httpx 사용 방식을 그대로 재현한다.
    probe: 요청마다 새 클라이언트(브라우저 헤더). collect: 한 번의 수집 동안 클라이언트 하나."""

    def __init__(self, store: Store, role: str):
        self.store, self.role, self._client = store, role, None

    def request(self, method, url, **kw):
        return self.store.request(self, method, url, kw)

    def discover_api(self, entry_url, finder):
        return self.store.discover_api(entry_url, finder)

    @contextlib.contextmanager
    def client(self):
        if self.role == "probe":
            with httpx.Client(headers=BROWSER_HEADERS) as c:
                yield c
            return
        if self._client is None:
            self._client = httpx.Client(headers=COLLECT_HEADERS)
            self.store._open.append(self._client)
        yield self._client
