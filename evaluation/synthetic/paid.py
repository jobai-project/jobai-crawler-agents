"""실제 LLM 호출의 비용을 세고 상한을 지킨다. 에이전트가 만드는 ChatAnthropic 을 감싸므로 어느 태그의 코드에도 쓸 수 있다."""
import threading

PIN, POUT = 1.0 / 1e6, 5.0 / 1e6       # claude-haiku-4-5 (agent/cost.py 와 같은 값)
MODEL = "claude-haiku-4-5"


class CapReached(BaseException):
    """다음 호출이 상한을 넘을 수 있음. 에이전트의 except Exception 에 잡히지 않게 BaseException 으로 둔다."""


class Meter:
    def __init__(self, max_usd):
        self.max, self.spent, self.held, self.calls, self.errors, self.lock = max_usd, 0.0, 0.0, 0, 0, threading.Lock()
        self.tokens = [0, 0]

    def wrap(self, real):
        """real: 원래 ChatAnthropic. 시험할 때는 가짜 클래스를 넣는다."""
        meter = self

        class Metered:
            def __init__(self, **kw):
                if kw.get("model") != MODEL:
                    raise CapReached(f"요금을 모르는 모델 {kw.get('model')}")
                self.kw, self.llm = kw, real(**kw)

            def invoke(self, msgs):
                # 토큰은 1바이트보다 잘게 나뉘지 않으므로 바이트 수를 입력 토큰의 상한으로 본다
                worst = (sum(len(m["content"].encode()) for m in msgs) + 100) * PIN + self.kw["max_tokens"] * POUT
                with meter.lock:
                    if meter.spent + meter.held + worst > meter.max:
                        raise CapReached(f"쓴 금액 ${meter.spent:.4f}, 상한 ${meter.max:.2f}")
                    meter.held += worst; meter.calls += 1
                cost, resp = worst, None        # 실패한 호출은 요금을 알 수 없으므로 최대로 친다
                try:
                    resp = self.llm.invoke(msgs)
                    u = resp.usage_metadata; cost = u["input_tokens"] * PIN + u["output_tokens"] * POUT
                    return resp
                finally:
                    with meter.lock:
                        meter.held -= worst; meter.spent += cost
                        if resp is None:
                            meter.errors += 1
                        else:
                            meter.tokens[0] += u["input_tokens"]; meter.tokens[1] += u["output_tokens"]
        return Metered
