# 개선 후보

수정안 4~8번의 결과는 `synthetic/GATE_RESULTS.md`. 1~5번은 첫 조사, 6~7번은 기준선 준비 중에 찾았다.

| # | 문제 | 근거 | 상태 |
|---|---|---|---|
| 1 | 중첩된 총건수를 못 찾아 일부만 수집해도 통과한다 | 시나리오 `json_nested_total_false_pass` | 고침 (`088a7e4`) |
| 2 | 의미 점검 LLM 이 실패하면 통과하고, 마감 공고를 검사하지 않는다 | `agent/nodes.py` `_verify_semantic`, 시나리오 `verify_llm_error` | 고침 (`b443a16`, 마감일은 `10cb9de`). 상태 값으로만 알 수 있는 마감은 남음 |
| 3 | `pagination_incomplete` 가 다음 노드로 전달되지 않아 재시도가 헛돈다 | `agent/state.py` 에 선언 없음, 시나리오 `json_top_total_retry_to_human` | 후보 |
| 4 | HTML 목록은 지원한다고 적혀 있지만 항상 to_human 으로 간다 | `agent/nodes.py` map_spec 의 `api_sample` 검사 | 후보 |
| 5 | 실행 기록이 없다 | - | 완료 (`agent/runlog.py`) |
| 6 | 에이전트가 만든 `total_pages_path` 를 Java 가 읽지 못해 명세 로딩이 실패한다 | `agent/probe.py:138,161`, 백엔드 `Pagination.java` 에 필드 없음, `tests/test_java_compare.py` `paged_total` | 고침 (`0dd4a6f`) |
| 7 | offset 방식에서 `size` 가 없으면 Java 는 100씩 건너뛰어 공고가 빠질 수 있다 | 백엔드 `Pagination.java` 의 `size = 100`, `tests/test_java_compare.py` `offset` (Python 25건, Java 10건). 운영 `naver.yaml` 도 `size` 가 없으나 실제 누락은 미확인 | 고침 (`0dd4a6f`). 운영 `naver.yaml` 은 그대로 |
