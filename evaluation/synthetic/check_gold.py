"""사례에 붙인 정답이 맞는지 확인한다. 에이전트의 판정은 돌리지 않는다.  python -m evaluation.synthetic.check_gold --backend ../backend
정상: Python 과 운영 Java 엔진의 수집 결과가 모두 정답과 같다. 잘못: java_unreadable 은 Java 만, 나머지는 Python 도 정답과 다르다."""
import argparse, hashlib, json, os, sys, tempfile
import httpx, yaml
from collector.engine import collect
from evaluation.java_compare import run_java
from evaluation.synthetic.site import differences, respond

HERE = os.path.dirname(os.path.abspath(__file__))


def client(case):
    def h(r):
        st, ct, b = respond(case["site"], r.method, str(r.url), r.content.decode() or None)
        return httpx.Response(st, headers={"content-type": ct + "; charset=utf-8"}, content=b.encode())
    return httpx.Client(transport=httpx.MockTransport(h), follow_redirects=True)


def record(case, d):
    """Java 가 보낼 수 있는 GET 요청의 응답을 모두 저장한다."""
    os.makedirs(d)
    sp, site = case["spec"], case["site"]
    base, pg = httpx.URL(sp["list"]["url"], params=sp["list"].get("params") or None), sp["pagination"]
    n = len(site["list"]["items"])
    vals = [] if pg["type"] == "none" else range(0, n + 101) if pg["type"] == "offset" else range(pg["start"], pg["start"] + 61)
    urls = [str(base)] if not vals else [str(base.copy_merge_params({pg["param"]: v})) for v in vals]
    urls += [f"{base.scheme}://{base.host}{p}" for p in site["details"]]
    with open(os.path.join(d, "index.jsonl"), "w", encoding="utf-8") as f:
        for u in urls:
            st, ct, b = respond(site, "GET", u); name = hashlib.sha1(b.encode()).hexdigest()
            with open(os.path.join(d, name), "wb") as g:
                g.write(b.encode())
            f.write(json.dumps({"role": "collect", "method": "GET", "url": u, "status": st, "headers": {"content-type": ct + "; charset=utf-8"}, "body_file": name}) + "\n")


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--backend", default="../backend"); a = ap.parse_args()
    cases = {}
    for s in ("improve", "final"):
        with open(os.path.join(HERE, s + ".json"), encoding="utf-8") as f:
            cases.update({c["id"]: c for c in json.load(f)})
    with tempfile.TemporaryDirectory() as t:
        jobs = []
        for i, c in cases.items():
            record(c, os.path.join(t, i))
            with open(os.path.join(t, i, "spec.yaml"), "w", encoding="utf-8") as f:
                yaml.safe_dump(c["spec"], f, allow_unicode=True, sort_keys=False)
            jobs.append({"id": i, "spec": os.path.join(t, i, "spec.yaml"), "recording": os.path.join(t, i)})
        java = run_java(jobs, a.backend, os.path.expanduser("~/.gradle/caches/modules-2/files-2.1"))
    wrong = []
    for i, c in cases.items():
        with client(c) as cl:
            py = differences(collect(c["spec"], cl), c["gold"])
        j = java[i]["detail"]
        jv = ["오류: " + j["error"][:90]] if j.get("error") else differences(j["records"], c["gold"])
        if j["misses"]:
            jv.append("녹화에 없는 요청 " + j["misses"][0])
        ok = not py and not jv if c["label"] == "ok" else (not py and bool(jv)) if c["type"] == "java_unreadable" else bool(py)
        if c["set"] == "improve" and c["label"] == "bad":
            print(f"{i:28} Python {py or '같음'} / Java {jv or '같음'}")
        if not ok:
            wrong.append(i); print("정답 오류", i, py, jv)
    print({s: f"정답 확인 {sum(c['set'] == s and i not in wrong for i, c in cases.items())}/{sum(c['set'] == s for c in cases.values())}" for s in ("improve", "final")})
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
