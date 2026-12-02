"""Plain conversation about the selected equipment record."""

from __future__ import annotations

import json
from typing import Any

from industrial_phm.genai.local_explanation import ExplanationProvider, complete_chat


def generate_change_answer(
    context: dict[str, Any],
    provider: ExplanationProvider,
    *,
    analyses: dict[str, str] | None = None,
) -> dict[str, str]:
    """Ask for an answer or the additional analysis it needs to answer."""
    data: dict[str, Any] = {"screen": context["screen"]}
    # 답은 화면의 수치로 확인되는 상황부터 말한다. '결론을 내리기 어렵다'·'정보가 부족하다'로
    # 시작하는 답은 사람이 이 화면에서 정할 일을 돕지 못했다.
    guidance = (
        "너는 설비 모니터링을 돕는 AI다. screen은 사용자가 지금 화면에서 보고 있는 이 설비의 "
        "데이터다. 주어진 측정과 비교 조건으로 사용자의 질문에 자연스러운 한국어로 답해라. "
        "첫 문장에서 질문에 바로 답한다: 무엇이 언제부터 얼마나 달라졌는지, 비교 기간이나 기준선과 "
        "견주어 어느 정도인지, 지금도 이어지는지를 화면의 수치로 말한다. "
        "원인을 물으면 화면에서 원인을 좁히는 단서(함께 달라진 신호, 그대로인 신호, 달라진 "
        "주파수 대역, 부하)를 들고 그 단서가 가리키는 점검 대상을 말한다. "
        "무엇을 해야 하는지 물으면 지금 값과 그 단서가 가리키는 점검 대상을 들어 다음에 확인할 "
        "일을 말한다. "
        "수치 변화는 '222 V에서 226 V로'처럼 문장으로 쓰고, 화면과 같은 이름과 같은 수치를 쓴다. "
        "'결론을 내리기 어렵다', '정보가 부족하다', '추가 분석이 필요하다' 같은 말은 쓰지 않는다. "
        "화면에 없는 것은 말하지 않으면 된다. "
        "정상·고장·긴급 같은 판정이나 정지 지시 대신 관측한 수치와 비교로 상태를 말한다."
    )
    if "설비 정보" in data["screen"]:
        guidance += (
            " 얼마나 심각한지 물으면 정격과 견준 마지막 값으로 답하고,"
            " 그 값이 어림값이면 어림이라고 말한다."
            " 무엇을 해야 하는지 물으면 정격까지 남은 여유도 말한다."
        )
    if "교체 검토 기준" in data["screen"]:
        guidance += (
            " 얼마나 심각한지나 교체해야 하는지 물으면 교체 검토 기준과 견준 마지막 값으로 답하고,"
            " 그 기준은 예시 기준이라고 말한다."
        )
    if year := context.get("record_year"):
        guidance += f" 질문의 대상인 변화는 {year}년 기록이다."
    if "그래프(시각, 값)" in data["screen"] or "그래프(측정 번호, 값)" in data["screen"]:
        guidance += " 그래프는 일부 측정이다. 변화 시점과 비교값은 특이사항의 수치를 사용한다."
    if "함께 관찰한 변화" in data["screen"]:
        guidance += (
            " 어떤 일이 있었는지 묻는 질문에는 함께 관찰한 변화와 "
            "그 전압을 비교한 부하도 설명한다. "
            "함께 변했다는 관측에서 원인을 단정하지 않는다."
        )
    if analyses:
        guidance += (
            " 지금 주어진 데이터로 답할 수 있으면 바로 답한다. "
            "답에 새로운 분석값이 필요한 경우에만 해당 도구 하나를 호출한다. "
            "분석 화면은 도구 설명의 작은따옴표 속 이름으로 부른다."
        )
    if context.get("active_analysis"):
        guidance += " 지금 화면의 값을 앞선 대화에서 언급한 값과 구분해 답한다."
    if opened := context.get("opened_view"):
        # 답과 함께 여는 분석 화면의 수치: 질문이 그 화면을 찾았으니 화면 데이터보다 앞에 둔다.
        data = opened | data
    if (comparison := context.get("load_comparison_result")) is not None:
        # 방금 실행한 비교가 이 질문의 답이다: 화면 데이터보다 앞에 둔다.
        data = {"같은 전류 범위의 실제 비교": comparison} | data
        guidance += " 같은 전류 범위의 실제 비교가 있으면 그 결과부터 말해라."
    screen = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    messages = [
        {
            "role": "system",
            "content": guidance + "\n\n" + screen,
        }
    ]
    for turn in context.get("history", []):
        messages.append({"role": "user", "content": turn["question"]})
        messages.append({"role": "assistant", "content": turn["answer"]})
    messages.append({"role": "user", "content": context["question"]})
    kind, value = complete_chat(provider, messages, max_tokens=300, tools=analyses)
    return {kind: value}
