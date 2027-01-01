"""실행 기록(관찰 전용). 활성 RunLog 가 없으면 아무 일도 하지 않는다.

에이전트의 state 와 반환값을 바꾸지 않는다. 노드 시간, LLM 호출·토큰·비용, 처음 생성된 명세,
실패 유형만 옆에서 적는다. state["llm_cost"] (map_spec 만 집계)도 기존 값 그대로 둔다.
"""
from __future__ import annotations
import copy
import functools
import time
from contextlib import contextmanager
from contextvars import ContextVar

_current: ContextVar = ContextVar("agent_runlog", default=None)

# 노드 반환값 중 기록할 키 (판정 결과만; 원문 응답은 저장하지 않음)
_OUT_KEYS = ("crawler", "source_type", "ats", "ats_board", "classify_reason", "needs_input",
             "verified", "issues", "record_count", "fetch_blocked", "pagination_incomplete", "semantic_unavailable",
             "handoff_reason", "status", "attempts")


class RunLog:
    def __init__(self, clock_adjust=None):
        self.nodes: list[dict] = []
        self.llm: list[dict] = []
        self.specs: list[dict] = []          # map_spec/ats_template 이 만든 직후의 명세 (시도 순서대로)
        # 재생/요청 간격 때문에 생긴 시간 차이를 보정하는 함수 (evaluation.http_replay 가 제공)
        self._adjust = clock_adjust or (lambda: 0.0)

    def now(self):
        return time.perf_counter() + self._adjust()

    def totals(self) -> dict:
        out = {}
        for role in ("map_spec", "verify", "total"):
            rows = [c for c in self.llm if role in ("total", c["node"])]
            out[role] = {"calls": len(rows),
                         "failed_calls": sum(1 for c in rows if c["error"]),
                         "input_tokens": sum(c["input_tokens"] for c in rows),
                         "output_tokens": sum(c["output_tokens"] for c in rows),
                         "usd": round(sum(c["usd"] for c in rows), 6),
                         "krw": round(sum(c["krw"] for c in rows), 2)}
        return out


@contextmanager
def recording(log: RunLog):
    token = _current.set(log)
    try:
        yield log
    finally:
        _current.reset(token)


def timed(name, fn):
    """그래프 노드를 감싸 시간과 판정 결과를 적는다. 반환값은 그대로 돌려준다."""
    @functools.wraps(fn)
    def wrapper(state):
        log = _current.get()
        if log is None:
            return fn(state)
        start, wall = log.now(), time.perf_counter()
        row = {"node": name, "error": None}
        log.nodes.append(row)
        try:
            out = fn(state)
        except BaseException as e:
            row["error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            row["sec"] = round(log.now() - start, 4)
            row["wall_sec"] = round(time.perf_counter() - wall, 4)
        row["out"] = {k: copy.deepcopy(out[k]) for k in _OUT_KEYS if k in (out or {})}
        if name in ("map_spec", "ats_template") and (out or {}).get("spec"):
            log.specs.append({"node": name, "spec": copy.deepcopy(out["spec"])})
        return out
    return wrapper


@contextmanager
def llm_call(node, model):
    """LLM 호출 1회를 적는다. 사용법: with llm_call(...) as rec: resp = ...; rec(resp)"""
    log = _current.get()
    if log is None:
        yield lambda resp: None
        return
    from agent.cost import usage_from_response, cost_of
    row = {"node": node, "model": model, "input_tokens": 0, "output_tokens": 0,
           "usd": 0.0, "krw": 0.0, "error": None}
    log.llm.append(row)
    start = time.perf_counter()

    def rec(resp):
        c = cost_of(usage_from_response(resp), model)
        row.update({k: c[k] for k in ("input_tokens", "output_tokens", "usd", "krw")})
    try:
        yield rec
    except BaseException as e:
        row["error"] = f"{type(e).__name__}: {e}"
        raise
    finally:
        row["sec"] = round(time.perf_counter() - start, 4)


def failure_type(final: dict, log: RunLog) -> str | None:
    """최종 상태와 노드 기록으로 실패 유형을 붙인다. 성공이면 None. 판정에는 쓰이지 않는다."""
    if final.get("status") == "done":
        return None
    last = {}
    for r in log.nodes:
        last[r["node"]] = r.get("out") or {}
    cls, mp, vf = last.get("classify", {}), last.get("map_spec", {}), last.get("verify", {})
    if "verify" not in last:
        if cls.get("needs_input"):
            return "spa_api_not_found"
        return "blocked" if "차단" in (cls.get("classify_reason") or "") else "unreachable_or_unsupported"
    if mp.get("needs_input"):
        return "html_no_sample" if cls.get("source_type") == "html" else "no_api_sample"
    if (mp.get("handoff_reason") or "").startswith("LLM 호출 실패"):
        return "llm_call_failed"
    if any("LLM 출력 파싱 실패" in str(i) for i in mp.get("issues") or []):
        return "llm_parse_failed"
    if "템플릿 없음" in (last.get("ats_template", {}).get("handoff_reason") or ""):
        return "ats_template_missing"
    if vf.get("fetch_blocked"):
        return "collect_exception"
    text = " ".join(map(str, vf.get("issues") or []))
    for needle, kind in (("0건 수집", "zero_records"), ("필수필드", "missing_required"),
                         ("job_id 중복", "duplicate_job_id"), ("의미점검 불가", "semantic_unavailable"), ("의미점검", "semantic_mismatch"),
                         ("페이지네이션", "pagination_incomplete"), ("상세 ", "detail_failed"), ("Java ", "java_unreadable"), ("마감일이 지난", "expired_included")):
        if needle in text:
            return kind
    return "other"
