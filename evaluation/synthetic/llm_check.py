"""개선용에서 의미 점검을 실제 LLM 으로 확인한다. 기본은 계획과 예상 비용만 출력하고 호출하지 않는다.
  python -m evaluation.synthetic.llm_check --ref 895b5d0                                       (계획만)
  python -m evaluation.synthetic.llm_check --ref worktree --allow-paid-llm --max-usd 0.40 --out <파일>       (유료)
묻는 사례는 첫 확인(llm_check_improve.json)과 같은 32개다. 규칙 점검은 지났고, LLM 실패를 일부러 넣은 사례는 뺐다. 최종 확인용은 받지 않는다.
그 코드의 verify 를 그대로 돌리고, 의미 점검 때문에 막혔을 때만 막은 것으로 센다."""
import argparse, collections, io, json, os, subprocess, sys, tarfile, tempfile
from concurrent.futures import ThreadPoolExecutor

os.environ.update(LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")   # .env 보다 먼저 정해 기록이 밖으로 나가지 않게 한다
from evaluation.synthetic.paid import PIN, POUT, CapReached, Meter

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
MAX_FALSE_BLOCK = 3              # 합격 기준: 정상 72회 중 잘못 막은 것이 이 수 이하 (실행 전에 정함)
OUT_TOKENS = 120                 # 예상 비용에 쓰는 출력 토큰
# 심어 둔 오류가 있는 필드. closed_included-B 는 어느 값에도 드러나지 않아 맞게 짚을 수 없다
PLANTED = {"field_swap-A-bad": "title", "field_swap-B-bad": "location", "field_swap-D-bad": "job_id", "not_a_job-A-bad": "title",
           "not_a_job-B-bad": "title", "not_a_job-C-bad": "title", "not_a_job-D-bad": "title"}


def planted_hit(case, gold_wrong, answer):
    """지적한 것 중 하나라도 심어 둔 필드와 잘못된 값을 함께 가리키면 맞게 짚은 것."""
    field = PLANTED.get(case["id"])
    for w in (answer or {}).get("wrong") or [] if field else []:
        if isinstance(w, dict):
            if w.get("field") == field and str(w.get("value")) in gold_wrong:
                return True
        elif str(w).startswith(field) and any(v in str(w) for v in gold_wrong):
            return True
    return False


class Plan:
    """호출하지 않고 입력 크기만 잰다."""
    chars = []

    def __init__(self, **kw): pass

    def invoke(self, msgs):
        n = sum(len(m["content"]) for m in msgs); Plan.chars.append(n)
        r = type("R", (), {})(); r.content = '{"ok": true, "wrong": []}'; r.usage_metadata = {"input_tokens": n, "output_tokens": OUT_TOKENS}
        return r


def run(ref, reps, meter, real, workers, save):
    import langchain_anthropic
    from agent import nodes
    from evaluation.synthetic.check_gold import client
    with open(os.path.join(HERE, "llm_check_improve.json"), encoding="utf-8") as f:
        ids = {r["id"] for r in json.load(f)["rows"]}
    with open(os.path.join(HERE, "improve.json"), encoding="utf-8") as f:
        cases = [c for c in json.load(f) if c["id"] in ids]
    langchain_anthropic.ChatAnthropic = meter.wrap(real)
    ask, answers = nodes._verify_semantic, {}

    def spy(st, x):
        answers[st["_key"]] = (x, ask(st, x))
        return answers[st["_key"]][1]
    nodes._verify_semantic = spy
    rows = []

    def one(job):
        rep, c = job; key = (c["id"], rep)
        try:
            with client(c) as cl:
                st = {"spec": json.loads(json.dumps(c["spec"])), "_client": cl, "attempts": 1, "_key": key}
                st.update(nodes.discover_detail(st)); st.update(nodes.verify(st))
        except CapReached as e:
            return str(e)
        if key not in answers:
            raise RuntimeError(f"{c['id']}: 의미 점검까지 가지 않음 {st['issues']}")
        sem = [i for i in st["issues"] if i.startswith("의미점검")]
        m = c["llm"]; field = PLANTED.get(c["id"])
        wrong = {str(r.get(field)) for r in collected(c) if m["bad_ids"] == "*" or r["job_id"] in m["bad_ids"]} if field else set()
        rows.append({"id": c["id"], "label": c["label"], "note": c["note"], "rep": rep, "answer": answers[key][1], "issues": st["issues"],
                     "blocked": bool(sem), "hit": bool(sem) and planted_hit(c, wrong, answers[key][1]) if c["label"] == "bad" else None})
        save(rows)

    def collected(c):
        from collector.engine import collect
        with client(c) as cl:
            return collect({k: v for k, v in c["spec"].items() if k != "detail"}, client=cl)
    with ThreadPoolExecutor(workers) as ex:
        stop = [x for x in ex.map(one, [(r, c) for r in range(1, reps + 1) for c in cases]) if x]
    return sorted(rows, key=lambda r: (r["label"], r["id"], r["rep"])), len(cases) * reps, stop


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default="worktree"); ap.add_argument("--reps", type=int, default=3); ap.add_argument("--max-usd", type=float, default=0.40)
    ap.add_argument("--allow-paid-llm", action="store_true"); ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.allow_paid_llm and not a.out:
        raise SystemExit("--out 이 필요합니다.")
    with tempfile.TemporaryDirectory() as tmp:
        if a.ref != "worktree":
            tar = subprocess.run(["git", "archive", a.ref, "agent", "collector"], cwd=ROOT, capture_output=True, check=True).stdout
            tarfile.open(fileobj=io.BytesIO(tar)).extractall(tmp); sys.path.insert(0, tmp)
        import langchain_anthropic
        from agent import nodes
        if a.ref != "worktree" and not os.path.abspath(nodes.__file__).startswith(os.path.abspath(tmp)):
            raise SystemExit("다른 폴더의 에이전트 코드가 불려 왔습니다: " + nodes.__file__)
        meter = Meter(a.max_usd if a.allow_paid_llm else 99)

        def save(rows):
            if a.allow_paid_llm:
                with meter.lock, open(a.out, "w", encoding="utf-8", newline="\n") as f:
                    json.dump({"ref": a.ref, "spent_usd": round(meter.spent, 6), "calls": meter.calls, "tokens": meter.tokens, "rows": sorted(rows, key=lambda r: (r["id"], r["rep"]))},
                              f, ensure_ascii=False, indent=1)
        rows, planned, stop = run(a.ref, a.reps, meter, langchain_anthropic.ChatAnthropic if a.allow_paid_llm else Plan, 4 if a.allow_paid_llm else 1, save)
        save(rows)
    if not a.allow_paid_llm:
        print(f"{a.ref}: {planned}회, 호출 {meter.calls}회, 입력 글자 평균 {sum(Plan.chars) // len(Plan.chars)}, 최대 {max(Plan.chars)}, "
              f"예상(글자=토큰, 출력 {OUT_TOKENS}토큰) ${meter.spent:.2f}. 호출하지 않았습니다.")
        return 0
    by = collections.defaultdict(list)
    for x in rows:
        by[(x["label"], x["id"], x["note"])].append(x)
    print("| 사례 | 기대 | 막은 횟수 | 맞게 짚은 횟수 |\n|---|---|---:|---:|")
    for (label, i, note), v in sorted(by.items()):
        print(f"| {i} ({note}) | {'막음' if label == 'bad' else '통과'} | {sum(x['blocked'] for x in v)}/{len(v)} | {sum(x['hit'] for x in v) if label == 'bad' else '-'} |")
    ok, bad = ([x for x in rows if x["label"] == l] for l in ("ok", "bad"))
    wrong = sum(x["blocked"] for x in ok); lost = sum(x["answer"] is None or bool(x["answer"].get("unavailable")) for x in rows)
    print(f"쓴 금액 ${meter.spent:.4f}, {len(rows)}/{planned}회, 호출 {meter.calls}회, API 오류 {meter.errors}회" + (f" — 상한에서 멈춤: {stop[0]}" if stop else ""))
    print(f"정상 {len(ok)}회 중 잘못 막음 {wrong}회 / 잘못된 {len(bad)}회 중 막음 {sum(x['blocked'] for x in bad)}회, 맞게 짚음 {sum(x['hit'] for x in bad)}회 / 쓸 수 있는 답을 못 받음 {lost}회")
    print("합격 기준: " + ("넘음" if not stop and len(rows) == planned and not lost and wrong <= MAX_FALSE_BLOCK else "못 넘음"))
    return 3 if stop else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
