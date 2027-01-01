"""기준선 실행기. 기본은 계획만 출력한다(접속 0, LLM 0).

  python -m evaluation.run_baseline --manifest M.yaml                      # 계획만
  python -m evaluation.run_baseline --manifest M.yaml --mode record --allow-network --allow-paid-llm
  python -m evaluation.run_baseline --manifest M.yaml --mode replay --allow-paid-llm
  python -m evaluation.run_baseline --manifest M.yaml --mode record --prefetch-only --allow-network

결과: evaluation/data/runs/<run>/<회사>/rep<N>/{run.json, spec_first.yaml, spec_attempt*.yaml, spec_final.yaml, records.json}
"""
from __future__ import annotations
import argparse, hashlib, json, os, platform, subprocess, sys, time
import importlib.metadata as md
from datetime import datetime

import yaml

TYPES = ("ats", "get_json", "embedded_json")
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SAMPLE_N = 10


def sample_ids(ids, n=SAMPLE_N):
    """상세 비교 표본: job_id 해시 순 앞 n개. 정답과 결과가 따로 뽑아도 같은 공고가 나온다."""
    return sorted({str(i) for i in ids}, key=lambda i: hashlib.sha256(i.encode()).hexdigest())[:n]


def load_manifest(path):
    with open(path, encoding="utf-8") as f:
        m = yaml.safe_load(f)
    seen = set()
    for c in m["companies"]:
        name = c.get("company") or ""
        if not name.isascii() or not name.replace("-", "").replace("_", "").isalnum() or name in seen:
            raise SystemExit(f"회사 식별자가 비었거나 겹치거나 파일명으로 쓸 수 없습니다: {name!r}")
        seen.add(name)
        if c.get("type") not in TYPES:
            raise SystemExit(f"{name}: type 은 {TYPES} 중 하나여야 합니다")
        if not str(c.get("entry_url", "")).startswith("http"):
            raise SystemExit(f"{name}: entry_url 이 필요합니다")
    return m


def dump(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        if path.endswith(".yaml"):
            yaml.safe_dump(obj, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
        else:
            json.dump(obj, f, ensure_ascii=False, indent=2, default=str)


def collect_records(spec, store):
    """채점용 수집: 목록은 전체, 상세는 표본만. 에이전트 실행 시간에는 넣지 않는다."""
    from collector.engine import collect, fetch_detail
    client = store.scoped("collect")
    recs = collect({k: v for k, v in spec.items() if k != "detail"}, client=client)
    picked = set(sample_ids(r.get("job_id") for r in recs))
    for r in recs:
        r["_sampled"] = str(r.get("job_id")) in picked
        if r["_sampled"] and (spec.get("detail") or {}).get("enabled"):
            try:
                fetch_detail(r, spec, client)
            except Exception as e:
                r["detail_error"] = str(e)
    return recs


def run_once(company, url, store, out):
    from agent.graph import run
    from agent.runlog import RunLog, recording, failure_type
    from evaluation.http_replay import ReplayMiss
    log = RunLog(store.clock_adjust)
    n_deny, n_miss, n_live = len(store.denied), len(store.misses), store.live_requests
    t0, w0, state, invalid = log.now(), time.perf_counter(), {}, None
    try:
        with recording(log):
            state = run({"company": company, "entry_url": url, "_client": store}, trace=True)
    except ReplayMiss as e:
        invalid = f"replay_miss: {e}"
    except Exception as e:
        state, invalid = {"status": "crashed"}, None
        log.nodes.append({"node": "crash", "error": f"{type(e).__name__}: {e}", "sec": 0, "wall_sec": 0})
    row = {"company": company, "entry_url": url, "status": state.get("status"), "invalid": invalid,
           "failure_type": "crashed" if state.get("status") == "crashed" else (None if invalid else failure_type(state, log)),
           "ats": state.get("ats"), "attempts": state.get("attempts"), "record_count": state.get("record_count"),
           "handoff_reason": state.get("handoff_reason"), "path": state.get("_path"),
           # sec: 요청 간격 대기를 빼고 저장 응답의 원래 소요 시간을 더한 값. 보고에는 이 값을 쓴다.
           "sec": round(log.now() - t0, 3), "wall_sec": round(time.perf_counter() - w0, 3),
           "nodes": log.nodes, "llm_calls": log.llm, "llm": log.totals(), "live_requests": store.live_requests - n_live}
    for i, s in enumerate(log.specs, 1):
        dump(os.path.join(out, f"spec_attempt{i}.yaml"), s["spec"])
    if log.specs:
        dump(os.path.join(out, "spec_first.yaml"), log.specs[0]["spec"])
    row["site_stopped"] = store.stopped if store.mode == "record" else None
    if row["site_stopped"] and row["status"] != "done" and row["failure_type"] != "blocked":
        # 접속 규칙 때문에 끝까지 못 간 것은 에이전트 실패로 세지 않는다
        row["invalid"] = f"site_stopped: {store.stopped}"
    if state.get("status") == "done":
        dump(os.path.join(out, "spec_final.yaml"), state["final_spec"])
        try:
            dump(os.path.join(out, "records.json"), collect_records(state["final_spec"], store))
        except ReplayMiss as e:
            row["invalid"] = f"replay_miss(채점용 수집): {e}"
        except Exception as e:
            row["records_error"] = f"{type(e).__name__}: {e}"
    if store.mode == "record" and store.stopped and not row["site_stopped"]:
        row["site_stopped"] = store.stopped
        row["invalid"] = f"site_stopped(채점용 수집): {store.stopped}"
    row["denied"], row["misses"] = store.denied[n_deny:], store.misses[n_miss:]
    dump(os.path.join(out, "run.json"), row)
    return row


def browser_ready():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return os.path.exists(p.chromium.executable_path)
    except Exception:
        return False


def environment():
    git = lambda *a: subprocess.run(["git", *a], capture_output=True, cwd=os.path.dirname(DATA)).stdout.decode("utf-8", "replace").strip()
    ver = {}
    for p in ("langgraph", "langchain-anthropic", "httpx", "beautifulsoup4", "pyyaml", "playwright"):
        try:
            ver[p] = md.version(p)
        except md.PackageNotFoundError:
            ver[p] = None
    return {"commit": git("rev-parse", "HEAD"), "code_dirty": bool(git("status", "--porcelain", "--", "../agent", "../collector")),
            "python": platform.python_version(), "packages": ver}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--mode", choices=("record", "replay"))
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--max-krw", type=float, default=2000)
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--recordings", default=os.path.join(DATA, "recordings"))
    ap.add_argument("--run-id", default=datetime.now().strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--runs", default=os.path.join(DATA, "runs"))
    ap.add_argument("--allow-network", action="store_true")
    ap.add_argument("--allow-paid-llm", action="store_true")
    ap.add_argument("--prefetch-only", action="store_true", help="manifest 의 extra_requests 만 녹화 (LLM 없음)")
    a = ap.parse_args(argv)
    m = load_manifest(a.manifest)
    if not a.mode:
        llm = [c for c in m["companies"] if c["type"] != "ats"]
        runs = len(llm) * a.reps
        print(f"[계획만 출력] 회사 {len(m['companies'])}곳 (ATS {len(m['companies']) - len(llm)}, LLM 경로 {len(llm)})")
        print(f"실행 {len(m['companies']) - len(llm) + runs}회, LLM 호출 {runs * 2}~{runs * 6}회, 상한 {a.max_krw:.0f}원")
        return 0
    if a.mode == "record" and not a.allow_network:
        raise SystemExit("녹화는 외부 사이트에 접속합니다. 승인 후 --allow-network 를 붙이세요.")
    if not a.prefetch_only and not a.allow_paid_llm:
        raise SystemExit("에이전트 실행은 유료 LLM 을 호출합니다. 승인 후 --allow-paid-llm 을 붙이세요.")
    if a.interval < 3 and a.mode == "record":
        raise SystemExit("요청 간격은 3초보다 짧을 수 없습니다.")
    if a.mode == "record":
        for c in m["companies"]:
            t = c.get("terms") or {}
            if t.get("decision") != "allowed" or not t.get("url") or not t.get("checked_on"):
                raise SystemExit(f"{c['company']}: 이용약관 확인 기록(url, checked_on, decision: allowed)이 필요합니다")
    os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"   # 외부 추적 전송 차단
    if not a.prefetch_only:                    # 환경 문제가 '에이전트 실패'로 기록되지 않게 먼저 멈춘다
        from agent.nodes import _load_env
        _load_env()
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit("ANTHROPIC_API_KEY 가 없습니다.")
        if a.mode == "record" and not browser_ready():
            raise SystemExit("Playwright 브라우저가 없습니다. 없으면 SPA 탐색이 조용히 생략돼 결과가 달라집니다.")
    from evaluation.http_replay import Store
    root = os.path.join(a.runs, a.run_id)
    if not a.prefetch_only:
        if os.path.exists(root):
            raise SystemExit(f"이미 있는 실행입니다: {root}")
        dump(os.path.join(root, "meta.json"), {"mode": a.mode, "reps": a.reps, "max_krw": a.max_krw, "manifest": m,
                                               "environment": environment(), "started_at": datetime.now().isoformat(timespec="seconds")})
    spent = 0.0
    for c in m["companies"]:
        store = Store(os.path.join(a.recordings, c["company"]), a.mode, a.interval)
        try:
            for url in (c.get("extra_requests") or []) if a.mode == "record" else []:
                try:
                    store.scoped("collect").request("GET", url, timeout=20.0)
                except Exception as e:
                    print(f"[{c['company']}] 추가 녹화 실패 {url}: {e}")
            if a.prefetch_only:
                continue
            for rep in range(1, a.reps + 1):
                if spent >= a.max_krw:
                    print(f"비용 상한 {a.max_krw:.0f}원 도달({spent:.1f}원). 중단합니다.")
                    return 3
                row = run_once(c["company"], c["entry_url"], store, os.path.join(root, c["company"], f"rep{rep}"))
                spent += row["llm"]["total"]["krw"]
                print(f"[{c['company']} {rep}/{a.reps}] {row['status']} {row['failure_type'] or ''} {row['sec']}초 "
                      f"LLM {row['llm']['total']['calls']}회(실패 {row['llm']['total']['failed_calls']}) 누적 {spent:.1f}원 {row['invalid'] or ''}", flush=True)
                if row["site_stopped"]:
                    print(f"[{c['company']}] {row['site_stopped']} - 이후 반복을 건너뜁니다.")
                    break
                if any(row["entry_url"].split("#")[0] in d for d in row["denied"]):
                    print(f"[{c['company']}] 시작 주소가 접속 규칙에 막혔습니다. 이후 반복을 건너뜁니다.")
                    break
                if row["ats"] and row["llm"]["total"]["calls"] == 0 and not row["invalid"]:
                    break                     # LLM 을 쓰지 않은 ATS 경로는 1회
        finally:
            store.close()
    if not a.prefetch_only:
        print("결과:", root)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
