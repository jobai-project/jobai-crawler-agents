"""map_spec 의 LLM 부분: probe 의 api_sample 을 보고 '필드 매핑'을 판단(3-A).
설계 원칙:
  입력  = probe 가 확보한 실제 API 응답 샘플 + 후보 경로 (추측 금지, 실데이터 기반: 1-A)
  출력  = 엄격한 JSON (자유 YAML 아님: 2-A). 우리가 그걸로 YAML(spec dict) 조립.
  범위  = fields 매핑 + record 배열 경로만. URL/pagination/source_type 은 규칙·probe 가 결정(3-A).
LLM 호출은 build_messages()/parse_response() 로 분리 → 키 없이 프롬프트·파싱·조립을 테스트.
"""
from __future__ import annotations
import json
import re
from collector.engine import spread

# LLM 이 채울 표준 컬럼 (우리 스키마가 기대하는 목적지)
TARGET_FIELDS = [
    ("job_id", "공고 고유 ID (필수)"),
    ("title", "공고 제목 (필수)"),
    ("updated_at", "수정/등록 일시 (있으면)"),
    ("deadline", "마감 일시 (있으면)"),
    ("location", "근무지 (있으면)"),
    ("apply_url", "지원/상세 링크 - API 응답에 http로 시작하는 완전한 URL이 있을 때만 키 경로 기입. ID만 있으면 비워 두고 apply_url_template 을 사용."),
    ("description", "본문 (목록 응답에 있으면; 여러 조각이면 배열로)"),
    ("is_closed", "마감 여부 bool (신뢰할 수 있는 필드가 있을 때만)"),
]

SYSTEM = (
    "너는 채용 API 응답을 보고 필드 매핑을 정하는 도구다. "
    "주어진 JSON 샘플의 '실제 키'만 사용한다. 없는 필드는 비워 둔다(추측 금지). "
    "점 표기법(a.b)과 배열맵(arr[].field)을 쓸 수 있다. "
    "반드시 지정된 JSON 형식으로만 답한다."
)

# 기대 출력 스키마 (LLM 에게 보여주는 형태)
OUTPUT_SCHEMA = {
    "record_path": "응답에서 공고 '배열'이 있는 경로 (예: jobList). 최상위가 배열이면 빈 문자열.",
    "fields": {"job_id": "<샘플 속 실제 키 경로>", "title": "<...>", "...": "필요한 것만"},
    "apply_url_template": "공고 상세 URL 패턴. API가 완전한 URL 직접 반환이면 빈 문자열. job_id 등으로 조합 필요하면 API URL 도메인 기준으로 추론 (예: 'https://careers.kakao.com/jobs/{job_id}'). 알 수 없으면 빈 문자열.",
    "reason": "각 매핑을 그 키로 고른 1~2문장 근거",
}


def build_messages(state: dict) -> list:
    """probe 의 api_sample 을 넣어 LLM 메시지 구성."""
    probe = state.get("probe", {})
    sample = probe.get("api_sample")
    api_url = probe.get("api_url", "")
    target = "\n".join(f"  - {k}: {desc}" for k, desc in TARGET_FIELDS)
    user = (
        f"회사: {state.get('company')}\n"
        f"API URL: {api_url}\n\n"
        f"[API 응답 샘플 (배열은 앞 2건만)]\n```json\n"
        f"{json.dumps(sample, ensure_ascii=False, indent=2)}\n```\n\n"
        f"[채울 표준 컬럼] (실제 키가 있는 것만 매핑)\n{target}\n\n"
        f"[apply_url_template 작성 방법]\n"
        f"  - 샘플 레코드에 'http'로 시작하는 완전한 URL 필드가 있으면 fields.apply_url 에 그 키 경로를 쓰고, apply_url_template 은 빈 문자열('').\n"
        f"  - URL이 없고 ID만 있으면: API URL({api_url!r})의 도메인을 기준으로 상세 경로를 추론해 템플릿 구성.\n"
        f"    예) API URL이 'https://careers.example.com/api/jobs' 이고 id 키가 있으면 → 'https://careers.example.com/jobs/{{job_id}}'\n"
        f"  - 패턴을 전혀 알 수 없으면 빈 문자열('').\n\n"
        f"[출력 형식] 아래 JSON 만 출력 (설명·마크다운 금지)\n"
        f"```json\n{json.dumps(OUTPUT_SCHEMA, ensure_ascii=False, indent=2)}\n```"
    )
    # 페이지네이션 보강 컨텍스트: 재시도 시 pagination issue 가 있으면 힌트 추가
    if state.get("_pagination_retry"):
        pg_ctx_parts = []
        if probe.get("api_post_body"):
            pg_ctx_parts.append(f"POST body: {json.dumps(probe['api_post_body'], ensure_ascii=False)}")
        if probe.get("api_url"):
            pg_ctx_parts.append(f"URL: {probe['api_url']}")
        if pg_ctx_parts:
            user += (
                "\n\n[페이지네이션 분석 필요]\n"
                "이 API는 페이지네이션이 필요하지만 자동 탐지에 실패했다. "
                "요청 파라미터에서 offset/page/start 등의 페이지네이션 파라미터를 찾아 "
                "record_path 외에 pagination 정보도 함께 알려달라.\n" +
                "\n".join(pg_ctx_parts)
            )
    return [{"role": "user", "content": user}]


def parse_response(text: str) -> dict:
    """LLM 텍스트에서 JSON 추출. ```json 펜스·일반 펜스·순수 JSON 모두 대응."""
    s = text.strip()
    # 1순위: ```json ... ``` 또는 ``` ... ``` 블록 안의 JSON 객체
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.DOTALL)
    if m:
        return json.loads(m.group(1))
    # 2순위: 가장 바깥쪽 { } 쌍 (앞뒤에 설명 텍스트가 붙어도 처리)
    start = s.find("{")
    end = s.rfind("}") + 1
    if start != -1 and end > start:
        return json.loads(s[start:end])
    return json.loads(s)


def assemble_spec(state: dict, parsed: dict) -> dict:
    """LLM 의 fields/record_path + probe·규칙이 정한 나머지 → 완전한 spec(dict) 조립.
    URL/source_type/pagination/method 는 LLM 이 아니라 여기서 결정(3-A)."""
    probe = state.get("probe", {})
    fields = {k: v for k, v in (parsed.get("fields") or {}).items() if v}
    body = probe.get("api_post_body")            # playwright 가 POST API 를 발견한 경우

    is_next_data = probe.get("is_next_data", False)
    listspec: dict = {
        "url": probe.get("api_url"),
        "response_path": parsed.get("record_path", ""),
    }
    if is_next_data:
        # embedded_json: __NEXT_DATA__ 스크립트에서 직접 파싱 (HTTP method 불필요)
        listspec["script_id"] = "__NEXT_DATA__"
    else:
        listspec["method"] = "POST" if body is not None else "GET"
    if body is not None:
        listspec["body"] = body
        listspec["headers"] = {"Content-Type": "application/json"}

    spec: dict = {
        "company": state.get("company"),
        "source_type": state.get("source_type", "json"),
        "crawler": "declarative",
        "list": listspec,
        "pagination": probe.get("pagination_hint") or {"type": "none"},
        "required": [c for c in ("job_id", "title") if c in fields],
        "fields": fields,
    }

    # apply_url 처리:
    # - LLM 이 apply_url_template 을 제공 → spec.apply_url.template 로 설정, fields 에서 중복 제거
    # - LLM 이 fields.apply_url 에 직접 URL 키 경로를 매핑 → 그대로 유지 (엔진이 직접 URL 로 처리)
    tpl = (parsed.get("apply_url_template") or "").strip()
    if tpl:
        fields.pop("apply_url", None)
        spec["apply_url"] = {"template": tpl}

    return spec


# ===== discover_detail: 상세 페이지 본문 셀렉터 LLM 탐지 =====
SYSTEM_DETAIL = (
    "너는 채용공고 상세 HTML에서 '공고 본문(업무 소개·자격요건·우대사항 등)' 영역의 CSS 셀렉터를 찾는 도구다. "
    "주어진 후보 요소 목록에서 실제 공고 내용이 담긴 요소 하나를 고른다. "
    "반드시 지정된 JSON 형식으로만 답한다."
)


def build_selector_messages(candidates: list) -> list:
    """상세 페이지 후보 요소 목록을 LLM에 보내 본문 셀렉터를 선택하게 한다."""
    items = "\n".join(
        f"{i+1}. 셀렉터: {c['selector']}\n   미리보기: {c['preview'][:200]}"
        for i, c in enumerate(candidates)
    )
    user = (
        f"[후보 HTML 요소 목록]\n{items}\n\n"
        f"[출력 형식] JSON만 출력:\n"
        f'{{"selector": "<위 후보 중 공고 본문에 해당하는 셀렉터>", "reason": "선택 이유"}}'
    )
    return [{"role": "user", "content": user}]


# ===== verify 2층 (LLM 의미 판정) =====
SYSTEM_VERIFY = (
    "너는 채용 사이트에서 수집한 값이 알맞은 필드에 들어갔는지 점검한다. "
    "값 하나하나가 그 필드의 뜻에 맞는 종류인지만 보고, 확실히 다른 종류일 때만 틀렸다고 한다. "
    "반드시 지정된 JSON 으로만 답한다."
)

MAX_TITLES = 200      # 제목 목록 상한. 넘으면 고르게 뽑는다
SAMPLES = 3           # 자세히 보이는 레코드 수 (앞·가운데·끝)

# 의미를 물을 필드와 그 뜻. 여기 없는 필드는 보이지 않는다
FIELD_MEANING = {
    "job_id": "공고를 구분하는 번호나 문자열. 형식은 사이트마다 다르다",
    "title": "사람을 뽑는 공고의 제목. 직무 이름만 있어도 되고 조직 이름이나 직급이 붙어도 된다. "
             "조직·지역 이름뿐이거나, 사람을 뽑지 않는 글(인재풀 등록, 공지, 안내 등)의 제목이면 틀리다",
    "location": "일하는 곳. 지역이나 주소, 사업장 이름, 원격 근무 표시",
    "deadline": "지원을 마감하는 때. 날짜, 시각, 또는 정해진 날짜가 없다는 표시",
    "description": "공고 상세 페이지에서 긁은 글. 메뉴, 회사 소개, 공고 번호나 날짜, 안내 문구가 섞여 있을 수 있다. "
                   "공고 내용이 전혀 없이 메뉴나 로그인·오류 안내뿐이면 틀리다",
}


def _short(value, limit=300):
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return value if len(s) <= limit else s[:limit] + "…"


def shown_values(records):
    """의미 점검에 보이는 {필드: 겹치지 않는 값들}. 앞·가운데·끝 3건의 값이고, title 은 전체에서 뽑는다. 빈 값은 규칙이 보므로 뺀다."""
    out = {}
    for f in FIELD_MEANING:
        rows, limit = (spread(records, MAX_TITLES), 80) if f == "title" else (spread(records, SAMPLES), 300)
        texts = [json.dumps(_short(r[f], limit), ensure_ascii=False) for r in rows if r.get(f) not in (None, "", [], {})]
        if texts:
            out[f] = [json.loads(t) for t in dict.fromkeys(texts)]
    return out


def build_verify_messages(records: list) -> list:
    """필드별로 뜻과 값만 보인다. 레코드로 묶지 않아 값끼리 짝을 맞춰 볼 수 없다. 뜻에 맞는지는 값 하나로 판단할 일이기 때문이다."""
    blocks = [f"## {f}\n뜻: {FIELD_MEANING[f]}\n값:\n" + "\n".join("- " + json.dumps(v, ensure_ascii=False) for v in values)
              for f, values in shown_values(records).items()]
    user = (
        "[보는 방법]\n"
        "- 값을 하나씩 모두 보고, 그 값만으로 필드의 뜻에 맞는 종류인지 판단한다.\n"
        "- 값들은 여러 공고에서 뽑아 섞은 것이다. 다른 값과 맞는지, 비슷한지, 빠진 것이 있는지는 보지 않는다.\n"
        "- '…' 로 끝나는 값은 길어서 줄인 것이다.\n"
        "- 맞는 값은 wrong 에 적지 않는다. 애매하면 맞는 것으로 본다.\n\n"
        "[필드별 값]\n" + "\n\n".join(blocks) + "\n\n"
        '[출력 형식] JSON 만. 틀린 값이 없으면 wrong 은 빈 목록이고 ok 는 true:\n'
        '{"wrong": [{"field": "필드 이름", "value": "틀린 값을 위에 적힌 그대로", "reason": "이 값이 실제로 무엇인지"}], "ok": true 또는 false}'
    )
    return [{"role": "user", "content": user}]


def _plain(value):
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return " ".join(s.split()).rstrip("…").strip()


def read_verdict(text, records):
    """의미 점검의 답을 읽는다. 형식이 틀리거나 ok 와 wrong 이 어긋나면 None.
    ok=false 면 보여 준 값에 있는 지적만 wrong 에 남기고, 하나도 없으면 ok 로 본다."""
    out = parse_response(text)
    if not isinstance(out, dict) or not isinstance(out.get("ok"), bool):
        return None
    if out["ok"]:
        return {"ok": True, "wrong": []}
    wrong = out.get("wrong")
    if not isinstance(wrong, list) or not wrong or not all(isinstance(w, dict) and {"field", "value", "reason"} <= w.keys() for w in wrong):
        return None
    shown = {f: {_plain(v) for v in values} for f, values in shown_values(records).items()}

    def grounded(w):
        v, have = _plain(w["value"]), shown.get(w["field"]) if isinstance(w["field"], str) else None
        # 본문은 길어서 일부만 옮겨 적을 수 있다. 나머지 필드는 값 전체가 같아야 한다
        return bool(v and have) and (any(v in x for x in have) if w["field"] == "description" else v in have)
    keep = [w for w in wrong if grounded(w)]
    return {"ok": not keep, "wrong": keep, "ungrounded": [w for w in wrong if not grounded(w)]}
