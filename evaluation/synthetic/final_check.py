"""고정한 두 태그를 실제 LLM 으로 재는 최종 측정. 사례·판정은 run_cases 와 같고, 검수자('@review')만 실제 LLM 이다.
  python -m evaluation.synthetic.final_check --refs <수정 전> <최종안>                                     (예상 비용 합계만. 호출 없음)
  python -m evaluation.synthetic.final_check --refs <수정 전> <최종안> --allow-paid-llm --out <파일>         (유료, 한 번만)
semantic_failure 에 일부러 넣은 실패 응답은 사례의 정의이므로 양쪽에 그대로 준다.
(태그, 회차)마다 프로세스를 나누고 상한도 똑같이 나눈다. 채용 사이트는 가짜이고, 실제 접속은 Anthropic API 주소 하나만 열린다."""
import argparse, collections, io, json, os, socket, subprocess, sys, tarfile, tempfile
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

os.environ.update(LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
from evaluation.synthetic.paid import CapReached, Meter

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
REPS, API = 3, "https://api.anthropic.com"


def only(host):
    """host 로만 나가게 한다."""
    look, conn, ok = socket.getaddrinfo, socket.socket.connect, set()

    def getaddrinfo(h, *a, **k):
        if (h.decode() if isinstance(h, bytes) else h) != host:
            raise RuntimeError(f"허용하지 않은 접속 {h}")
        r = look(h, *a, **k); ok.update(x[4][0] for x in r)
        return r

    def connect(s, addr):
        if addr[0] not in ok:
            raise RuntimeError(f"허용하지 않은 접속 {addr}")
        return conn(s, addr)
    return getaddrinfo, connect


def worker(a):
    from dotenv import dotenv_values
    import anthropic, httpx, langchain_anthropic          # run_cases.load 가 httpx.Client 를 바꾸기 전에 불러온다
    key = "test" if a.api_url != API else dotenv_values(os.path.join(ROOT, ".env")).get("ANTHROPIC_API_KEY") or os.environ["ANTHROPIC_API_KEY"]
    from evaluation.synthetic import run_cases as R
    Real, real_client = langchain_anthropic.ChatAnthropic, httpx.Client
    lookup, connect = only(urlsplit(a.api_url).hostname); create = socket.create_connection
    meter = Meter(a.max_usd)

    class Direct:
        """진짜 ChatAnthropic. 만들 때만 원래 httpx.Client 를 쓴다."""
        def __init__(self, **kw):
            fake, httpx.Client = httpx.Client, real_client
            try:
                self.llm = Real(**kw, api_key=key, base_url=a.api_url); self.llm._client
            finally:
                httpx.Client = fake

        def invoke(self, msgs): return self.llm.invoke(msgs)

    class Count:
        def __init__(self, **kw): pass

        def invoke(self, msgs):
            r = type("R", (), {})(); r.content = '{"ok": true, "wrong": []}'
            r.usage_metadata = {"input_tokens": sum(len(m["content"]) for m in msgs), "output_tokens": 120}
            return r
    metered = meter.wrap(Direct if a.allow_paid_llm else Count)

    class LLM:
        def __init__(self, **kw): self.llm = metered(**kw)

        def invoke(self, msgs):
            q, n = R.CUR["case"]["llm"]["replies"], R.CUR["calls"]; R.CUR["calls"] += 1; r = q[min(n, len(q) - 1)]
            if r == "@review":
                out = self.llm.invoke(msgs); R.CUR.setdefault("answers", []).append(out.content)
                return out
            if r.startswith("!"):
                raise RuntimeError(r[1:])
            out = type("R", (), {})(); out.usage_metadata = {}; out.content = r
            return out
    with open(os.path.join(HERE, a.set + ".json"), encoding="utf-8") as f:
        cases = json.load(f)
    rows, stop = [], None
    with tempfile.TemporaryDirectory() as tmp:
        tar = subprocess.run(["git", "archive", a.worker, "agent", "collector"], cwd=ROOT, capture_output=True, check=True).stdout
        tarfile.open(fileobj=io.BytesIO(tar)).extractall(tmp)
        nodes, probe_site = R.load(tmp)
        langchain_anthropic.ChatAnthropic = LLM
        if a.allow_paid_llm:
            socket.getaddrinfo, socket.socket.connect, socket.create_connection = lookup, connect, create
        for c in cases:
            R.CUR["answers"] = []; before = meter.errors
            try:
                row = R.judge(nodes, probe_site, c)
            except CapReached as e:
                stop = str(e); break
            rows.append({**row, "api_errors": meter.errors - before, "answers": R.CUR["answers"]})
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"ref": a.worker, "rep": a.rep, "usd": round(meter.spent, 6), "paid_calls": meter.calls, "api_errors": meter.errors, "stopped": stop, "rows": rows}, f, ensure_ascii=False, indent=1)


def table(runs, refs):
    kinds = [*dict.fromkeys(r["type"] for r in runs[0]["rows"]), None]
    for label, name in (("bad", "잘못된 명세 통과"), ("ok", "정상 명세 차단")):
        print(f"\n| {name} (1회차, 2회차, 3회차) | " + " | ".join(refs) + " |\n|---|" + "---:|" * len(refs))
        for t in kinds:
            cells = []
            for ref in refs:
                n = [[r["passed"] == (label == "bad") for r in x["rows"] if r["label"] == label and t in (None, r["type"])] for x in runs if x["ref"] == ref]
                cells.append(", ".join(str(sum(v)) for v in n) + f" / {len(n[0])}")
            print(f"| {t or '전체'} | " + " | ".join(cells) + " |")
    for ref in refs:
        by = collections.defaultdict(list)
        for x in runs:
            if x["ref"] == ref:
                for r in x["rows"]:
                    by[(r["id"], r["note"])].append(r["passed"])
        split = {k: v for k, v in by.items() if len(set(v)) > 1}
        print(f"\n{ref} 3회 결과가 갈린 사례: " + ("; ".join(f"{i} ({n}) 통과 {sum(v)}/{len(v)}" for (i, n), v in split.items()) or "없음"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refs", nargs=2); ap.add_argument("--set", choices=("improve", "final"), default="final"); ap.add_argument("--max-usd", type=float, default=1.50)
    ap.add_argument("--allow-paid-llm", action="store_true"); ap.add_argument("--out"); ap.add_argument("--api-url", default=API)
    ap.add_argument("--worker", help=argparse.SUPPRESS); ap.add_argument("--rep", type=int, help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.worker:
        return worker(a)
    if a.allow_paid_llm and (not a.out or os.path.exists(a.out)):
        raise SystemExit("--out 이 없거나 이미 결과가 있습니다. 최종 측정은 한 번만 합니다.")
    reps = REPS if a.allow_paid_llm else 1
    with tempfile.TemporaryDirectory() as t:
        def go(job):
            i, (ref, rep) = job; out = os.path.join(t, f"{i}.json")
            cmd = [sys.executable, "-B", "-W", "ignore", "-m", "evaluation.synthetic.final_check", "--worker", ref, "--rep", str(rep), "--set", a.set, "--out", out,
                   "--api-url", a.api_url, "--max-usd", str(a.max_usd / (2 * REPS) if a.allow_paid_llm else 99)] + ["--allow-paid-llm"] * a.allow_paid_llm
            p = subprocess.run(cmd, cwd=ROOT, capture_output=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            if p.returncode:
                return {"ref": ref, "rep": rep, "usd": 0, "paid_calls": 0, "api_errors": 0, "stopped": p.stderr.decode("utf-8", "replace")[-800:], "rows": []}
            with open(out, encoding="utf-8") as f:
                return json.load(f)
        with ThreadPoolExecutor(3) as ex:
            runs = list(ex.map(go, enumerate([(ref, rep) for rep in range(1, reps + 1) for ref in a.refs])))
    if not a.allow_paid_llm:
        # 사례별 판정은 보지 않는다. 막힌 명세는 3번까지 다시 묻는다
        for x in runs:
            print(f"{x['ref']}: 한 회차 한 번씩 물으면 호출 {x['paid_calls']}회 ${x['usd']:.3f}, 모두 막혀 3번씩 물으면 ${x['usd'] * 3:.3f} {x['stopped'] or ''}")
        one = sum(x["usd"] for x in runs) * REPS
        print(f"합계(3회차): 예상 ${one:.2f} ~ 최대 ${one * 3:.2f}, 승인 ${a.max_usd:.2f}. 호출하지 않았습니다.")
        return 0
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(runs, f, ensure_ascii=False, indent=1)
    for x in runs:
        print(f"{x['ref']} {x['rep']}회차: {len(x['rows'])}개, 호출 {x['paid_calls']}회, ${x['usd']:.4f}, API 오류 {x['api_errors']}회" + (f", 멈춤: {x['stopped']}" if x["stopped"] else ""))
    print(f"쓴 금액 합계 ${sum(x['usd'] for x in runs):.4f}")
    if any(x["stopped"] for x in runs):
        print("끝까지 돌지 못한 회차가 있음")
        return 3
    table(runs, a.refs)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
