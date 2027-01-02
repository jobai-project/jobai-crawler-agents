"""명세 1개를 만드는 시간을 두 태그로 번갈아 잰다. 규칙은 PLAN.md.
  python -m evaluation.timing.run_timing                                            (가짜 LLM 으로 배선만 확인)
  python -m evaluation.timing.run_timing --allow-paid-llm --out evaluation/timing/results.json   (유료, 한 번만)
  python -m evaluation.timing.run_timing --report evaluation/timing/results.json     (표만 출력)"""
import argparse, io, json, os, platform, statistics, subprocess, sys, tarfile, tempfile, time
from evaluation.timing.sites import all_sites, serve

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
TAGS = ("baseline-2026-12-31", "spec-gate-2026-12-31")
REPS, MAX_USD, TIMEOUT, UNKNOWN_USD = 5, 0.50, 300, 0.10
KINDS = ("JSON API", "숨은 API", "__NEXT_DATA__")


def plan():
    """(회차, 사이트, 태그). 짝마다 먼저 재는 태그를 바꾼다."""
    return [(rep, s.key, t) for rep in range(1, REPS + 1) for i, s in enumerate(all_sites()) for t in (TAGS if (rep + i) % 2 else TAGS[::-1])]


def invalid_reason(row):
    if row.get("worker_error"):
        return row["worker_error"]
    if row["capped"]:
        return "예산 상한에서 중단"
    if row["blocked"]:
        return "허용하지 않은 접속 시도: " + ", ".join(row["blocked"])
    if any(c["error"] for c in row["llm"]):
        return "LLM 호출 오류: " + next(c["error"] for c in row["llm"] if c["error"])
    return "에이전트가 예외로 끝남: " + row["crash"] if row["crash"] else None


def once(code, key, tmp, budget, mode):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ANTHROPIC_", "LANGCHAIN_", "LANGSMITH_")) and k.upper() not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}
    env.update(LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false", PYTHONIOENCODING="utf-8")       # 키는 에이전트가 .env 에서 읽는다
    out = tempfile.mkdtemp(dir=tmp)
    try:
        p = subprocess.run([sys.executable, os.path.join(HERE, "worker.py"), code, key, out, repr(time.time()), repr(budget), mode],
                           cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"site": key, "worker_error": f"{TIMEOUT}초 초과", "spent_usd": UNKNOWN_USD}
    if "@@RESULT@@" not in p.stdout:
        return {"site": key, "worker_error": "측정기 오류: " + p.stderr[-800:], "spent_usd": UNKNOWN_USD}
    return json.loads(p.stdout.split("@@RESULT@@")[1])


def stat(v):
    return f"{statistics.median(v):.1f} / {min(v):.1f} / {max(v):.1f}" if v else "-"


def report(d):
    rows = d["rows"]; ok = [r for r in rows if not r["invalid"]]
    print(f"회차 {len(rows)}/{d['planned']}, 무효 {len(rows) - len(ok)}, 쓴 금액 ${d['spent_usd']:.4f}, 중단: {d['stopped'] or '없음'}\n")
    groups = [(k, lambda r, k=k: r["kind"] == k) for k in KINDS] + [("전체", lambda r: True)]
    sites = [(s.key, lambda r, k=s.key: r["site"] == k) for s in all_sites()]
    for title, gs in (("유형별", groups), ("사이트별", sites)):
        print(f"### {title} 전체 시간 (초, 중앙값 / 최소 / 최대)\n\n| 구분 | 태그 | YAML 저장 회차 | 저장까지 시간 | 그중 프로그램 시작을 뺀 시간 | 사람에게 넘어간 회차 | 넘어가기까지 시간 |\n|---|---|---:|---:|---:|---:|---:|")
        for name, f in gs:
            for t in TAGS:
                v = [r for r in ok if r["tag"] == t and f(r)]; done = [r["total"] for r in v if r["status"] == "done"]; hand = [r["total"] for r in v if r["status"] != "done"]
                print(f"| {name} | {t} | {len(done)}/{len(v)} | {stat(done)} | {stat([r['total'] - r['parts']['startup'] for r in v if r['status'] == 'done'])} | {len(hand)}/{len(v)} | {stat(hand)} |")
        print()
    for label, want in (("YAML 을 저장한 회차", True), ("사람에게 넘어간 회차", False)):
        print(f"### 나눈 시간: {label} (초, 중앙값)\n\n| 유형 | 태그 | 회차 | 프로그램 시작 | 브라우저 탐색 | LLM | 시험 수집 | 나머지 | LLM 호출 수 | 사이트 요청 수 | 3초 간격일 때 전체 (계산값) |\n|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for name, f in groups:
            for t in TAGS:
                v = [r for r in ok if r["tag"] == t and f(r) and (r["status"] == "done") == want]
                if v:
                    med = lambda g: statistics.median([g(r) for r in v])
                    print(f"| {name} | {t} | {len(v)} | " + " | ".join(f"{med(lambda r: r['parts'][p]):.2f}" for p in ("startup", "browser", "llm", "collect", "other"))
                          + f" | {med(lambda r: len(r['llm'])):g} | {med(lambda r: r['requests']):g} | {stat([r['total'] + r['wait_added_3s'] for r in v])} |")
        print()
    print("### 저장된 명세가 정답과 같은가\n\n| 태그 | 저장 | 목록이 정답과 같음 | 본문까지 모두 있음 |\n|---|---:|---:|---:|")
    for t in TAGS:
        v = [r["spec_check"] for r in ok if r["tag"] == t and r["status"] == "done"]
        print(f"| {t} | {len(v)} | {sum(bool(c.get('list_equal')) for c in v)} | {sum(bool(c.get('list_equal')) and c['no_body'] == 0 for c in v)} |")
    print("\n### 넘어간 회차와 무효 회차\n\n| 회차 | 사이트 | 태그 | 시간(초) | 시도 | 사유 |\n|---:|---|---|---:|---:|---|")
    for r in rows:
        if r["invalid"] or r["status"] != "done":
            why = str(r["invalid"] and "무효: " + r["invalid"] or r["handoff_reason"]).replace("|", "/").replace("\n", " ")
            print(f"| {r['rep']} | {r['site']} | {r['tag']} | {r.get('total', 0):.1f} | {r.get('attempts')} | {why[:220]} |")


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--allow-paid-llm", action="store_true"); ap.add_argument("--out"); ap.add_argument("--report")
    a = ap.parse_args()
    if a.report:
        with open(a.report, encoding="utf-8") as f:
            return report(json.load(f))
    if a.allow_paid_llm and (not a.out or os.path.exists(a.out)):
        raise SystemExit("--out 이 필요하고, 이미 있는 결과 위에 다시 재지 않습니다.")
    mode, jobs = ("real", plan()) if a.allow_paid_llm else ("dry", [x for x in plan() if x[0] == 1])
    servers, _ = serve(all_sites()); import importlib.metadata as md
    d = {"tags": {t: subprocess.run(["git", "rev-parse", t + "^{commit}"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip() for t in TAGS},
         "mode": mode, "python": platform.python_version(), "os": platform.platform(), "cpus": os.cpu_count(),
         "packages": {n: md.version(n) for n in ("langgraph", "langchain-anthropic", "anthropic", "httpx", "playwright")},
         "planned": len(jobs), "spent_usd": 0.0, "stopped": None, "rows": []}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        code = {}
        for t in TAGS:
            code[t] = os.path.join(tmp, t)
            tar = subprocess.run(["git", "archive", t, "agent", "collector"], cwd=ROOT, capture_output=True, check=True).stdout
            tarfile.open(fileobj=io.BytesIO(tar)).extractall(code[t])
            if mode == "real":
                once(code[t], "fakehidden1", tmp, 0, "dry")       # 디스크 캐시 예열. 결과는 버린다
        bad = 0
        for rep, key, tag in jobs:
            row = {"rep": rep, "tag": tag, **once(code[tag], key, tmp, MAX_USD - d["spent_usd"], mode)}
            row.setdefault("kind", next(s.kind for s in all_sites() if s.key == key))
            row["invalid"] = invalid_reason(row); d["rows"].append(row); d["spent_usd"] = round(d["spent_usd"] + row["spent_usd"], 6)
            bad = bad + 1 if row["invalid"] else 0
            if row.get("capped") or d["spent_usd"] >= MAX_USD and mode == "real":
                d["stopped"] = "예산 상한"
            elif bad == 3:
                d["stopped"] = "연속 3회 무효"
            if a.out:
                with open(a.out, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(d, f, ensure_ascii=False, indent=1)
            print(rep, key, tag, row.get("status"), row.get("total"), row.get("parts"), row["spent_usd"], row["invalid"] or "", row.get("spec_check"), flush=True)
            if d["stopped"]:
                break
    for s in servers:
        s.shutdown()
    print(); report(d)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
