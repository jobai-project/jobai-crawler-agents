"""사례 JSON 으로 가짜 채용 사이트를 흉내 낸다. 접속은 없다."""
import json
from urllib.parse import parse_qsl, urlsplit


def fill(t, v):
    if isinstance(t, dict):
        return {k: fill(x, v) for k, x in t.items()}
    if isinstance(t, list):
        return [fill(x, v) for x in t]
    return v[t] if isinstance(t, str) and t in v else t


def respond(site, method, url, body=None):
    """(상태, 종류, 본문)"""
    u, ls = urlsplit(url), site["list"]
    if u.path != ls["path"]:
        d = site["details"].get(u.path)
        return (d["status"], d["type"], d["body"]) if d else (404, "text/html", "not found")
    if method != ls.get("method", "GET"):
        return 405, "application/json", "{}"
    items, q = ls["items"], dict(parse_qsl(u.query))
    if body:
        q.update({k: v for k, v in json.loads(body).items()})
    size, pg = ls.get("size") or max(len(items), 1), ls.get("paging")
    try:
        n = int(q.get(pg["param"], pg["start"])) if pg else 0
    except ValueError:
        n = pg["start"]
    at = 0 if not pg else n if pg["style"] == "offset" else (n - pg["start"]) * size
    pages = -(-len(items) // size)
    part = items[at:at + size] if at >= 0 else []
    doc = fill(ls["wrap"], {"@items": part, "@total": len(items), "@total_s": str(len(items)), "@pages": pages,
                            "@more": at + size < len(items), "@last": at + size >= len(items), "@count": len(part)})
    text = json.dumps(doc, ensure_ascii=False)
    if ls.get("html"):
        return 200, "text/html", ls["html"].replace("@rows", "".join(ls["row"].format(**x) for x in part))
    if ls.get("script"):
        return 200, "text/html", f'<html><body><script id="{ls["script"]}" type="application/json">{text}</script></body></html>'
    return 200, "application/json", text


def sample(case):
    """목록 첫 응답(JSON). 브라우저로 찾은 POST API 사례에서만 쓴다."""
    ls = case["spec"]["list"]
    b = ls.get("body")
    return json.loads(respond(case["site"], ls.get("method", "GET"), ls["url"], json.dumps(b) if b else None)[2])


def differences(records, gold):
    """수집 결과가 정답과 다른 점. 비어 있으면 같다."""
    got, want = {str(r.get("job_id")): r for r in records}, {str(g["job_id"]): g for g in gold}
    out = []
    if len(records) != len(got):
        out.append("중복")
    if want.keys() - got.keys():
        out.append("누락")
    if got.keys() - want.keys():
        out.append("초과")
    for i in got.keys() & want.keys():
        for f in ("title", "location", "deadline", "apply_url"):
            if got[i].get(f) != want[i].get(f):
                out.append(f)
        mark = want[i]["description"]
        if mark is not None and mark not in str(got[i].get("description") or ""):
            out.append("description")
    return sorted(set(out))
