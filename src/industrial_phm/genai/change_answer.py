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
    guidance = (
        "너는 설비 모니터링을 돕는 AI다. screen은 사용자가 선택한 설비와 분석 범위다. "
        "자연스러운 한국어로 첫 문장에서 질문에 답한다. "
        "결론이나 설비 상태를 물으면 관측이 설비에 어떤 의미가 있는지부터 말한다. "
        # 숫자만 다시 읽으면 '0.88 g 여유'가 무슨 뜻인지 사람이 따로 찾아봐야 했다.
        "수치는 이 설비의 다른 값과 견주어 뜻이 읽히게 쓴다: 비교 기간 값의 몇 배인지, "
        "기준이 무엇에서 나왔는지, 지금 속도라면 언제인지. "
        "같은 사실을 다른 수치로 두 번 쓰지 않고, 화면의 숫자와 기간을 그대로 나열하지 않는다. "
        "원인을 물으면 함께 달라진 신호와 그대로인 신호로 원인을 좁힌다. "
        "함께 달라진 신호는 같은 현상의 다른 모습이므로 원인이라고 부르지 않는다. "
        "screen에 없는 측정이나 현상을 사실처럼 말하지 않는다. "
        "정상·비정상 같은 이름을 붙이지 않고 관측과 기준으로 말한다. "
        "조치가 필요한 질문에는 확인할 대상을 구체적으로 말한다. "
        "화면에 있는 조건과 관측 시점을 지킨다. 저장 기록의 마지막 값을 현재 실시간 상태로 "
        "말하지 않고, 추정한 기준을 넘었다거나 고장 원인이 확인됐다는 식으로 단정하지 않는다. "
        # 한 문단은 판단·근거·할 일이 섞여 메모처럼 읽혔다. 화면이 '- ' 줄을 목록으로 그린다.
        "답의 모양: 첫 줄에 질문에 대한 답을 한 문장으로 쓴다. "
        "근거가 둘 이상이면 다음 줄부터 '- '로 시작하는 줄에 하나씩, 세 줄 안으로 쓴다. "
        "할 일이 있으면 마지막 줄에 무엇을 언제까지 해야 하는지 권하는 한 문장으로 쓴다. "
        "한 가지만 묻는 짧은 질문에는 한두 문장으로 답한다."
    )
    consequence = data["screen"].get("변화가 이어질 경우")
    if consequence:
        first = (
            "'화면의 판단'부터 답하고 이어서 '변화가 이어질 경우'에 나온 "
            "설비상의 위험과 그 조건을 말한다. "
            if "화면의 판단" in data["screen"]
            else "'변화가 이어질 경우'에 나온 설비상의 위험과 그 조건부터 답한다. "
        )
        guidance += (
            " 결론이나 문제 여부를 묻는 질문에는 "
            + first
            + "수치를 덧붙일 때는 '기록의 마지막 측정에서는'이라고 시작하여 "
            "위험 조건과 실제 관측을 구분한다. "
            "수치 목록이나 분석 화면 이동으로 결론을 대신하지 않는다."
        )
    if "화면의 판단" in data["screen"]:
        # 사용자가 보고 있는 판단(기준·남은 여유·넘는 때·교체 권장)을 AI도 같은 말로 이어 간다.
        # 같은 일을 '닿다·도달·넘다'로 섞어 부르면 모델이 '닿할'처럼 합친 말을 만든다.
        # 그래서 '넘다' 하나로 쓴다.
        guidance += (
            " '화면의 판단'은 사용자가 지금 화면에서 보고 있는 판단이다. 문제인지, 교체하거나"
            " 세워야 하는지, 언제까지인지, 얼마나 남았는지를 물으면 첫 문장에서 이 판단으로 답한다."
            " 근거에는 기준이 무엇에서 나왔는지(기준의 근거), 마지막 값이 기준의 어디쯤인지,"
            " 남은 여유가 지금 속도(변화 속도)로 얼마 만에 없어지는지를 화면과 같은 수치로 쓴다."
            " 할 일은 판단에 맞춰 기준을 넘기 전에 할 일을 쓴다."
            " 예·아니오로 답할 질문이면 첫 문장에서 화면의 판단과 그 조건으로 그렇게 답한다."
            " 변화가 끝났다는 판단이면 지금은 그 변화가 이어지지 않는다는 것부터 말한다."
            " 기준을 넘는 때를 작업을 끝내야 하는 기한으로 바꾸지 않는다."
            " '화면의 판단'이라는 이름은 답에 쓰지 않는다."
        )
    if consequence and "조치 검토" in consequence:
        guidance += (
            " 정지나 계속 운전을 물으면 첫 줄에서 지금 계속 운전할 수 있는지를"
            " 기준과 견주어 답하고, '조치 검토'를 할 일로 쓴다."
        )
    if "설비 정보" in data["screen"]:
        guidance += (
            " 얼마나 심각한지 물으면 정격과 견준 마지막 값으로 답하고,"
            " 그 값이 어림값이면 어림이라고 말한다."
        )
    if "교체 검토 기준" in data["screen"]:
        guidance += (
            " 얼마나 심각한지나 교체해야 하는지 물으면 교체 검토 기준과 견준 마지막 값으로 답하고,"
            " 그 기준이 무엇에서 나왔는지(예시로 정한 배수)를 함께 말한다."
        )
    if year := context.get("record_year"):
        guidance += f" 질문의 대상인 변화는 {year}년 기록이다."
    if "그래프(시각, 값)" in data["screen"] or "그래프(측정 번호, 값)" in data["screen"]:
        guidance += " 그래프는 일부 측정이다. 변화 시점과 비교값은 특이사항의 수치를 사용한다."
    if "함께 관찰한 변화" in data["screen"]:
        guidance += (
            " 어떤 일이 있었는지 묻는 질문에는 함께 관찰한 변화와 "
            "비교한 운전 조건도 필요하면 설명한다. "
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
        # 분석 화면의 답이 수치 없이 '눈에 띄게 높아졌습니다'로 흐르거나
        # 다른 화면을 보라는 말로 끝났다.
        guidance += (
            " 이 화면의 결과를 물으면 화면의 결론과 그 수치(비교 기간 → 변화 구간, 몇 배)부터 쓰고,"
            " 화면에 그 까닭이나 뜻이 있으면 함께 쓴다."
            " 할 일은 설비에 대해 할 일로 쓰고, 다른 분석 화면을 보라는 말로 대신하지 않는다."
        )
    if context.get("active_analysis") == "실측 신호":
        guidance += (
            " '결론이 뭐야?', '이대로 가면?'처럼 의미나 향후 영향을 묻는 경우에는 관측값을 "
            "다시 나열하지 말고 두 문장으로 답한다. 첫 문장은 변화가 이어질 경우의 영향, "
            "두 번째 문장은 사용자가 확인할 내용이다. "
            "베어링 흔들림이 계속 커지는 상황이라면 부품에 부담이 커질 수 있다고 설명하고, "
            "높은 진동이 계속되는지와 베어링 상태를 확인하도록 안내한다. "
            "그래프에 지속적인 변화가 없다면 계속 악화된다고 가정하지 않는다. "
            "기준을 넘는 때는 같은 신호의 전망이 주어진 경우에만 그 조건과 함께 말한다. "
            " 화면 요약이나 전체 흐름을 묻는다면 그래프 전반에서 무엇이 어떻게 달라졌는지부터 "
            "짧게 답한다. 변화 전 수준, 변화가 이어진 구간, 끝부분의 큰 변화가 주어지면 "
            "그 차이를 연결한다. 선택한 점의 값은 그 시점을 묻는 답에만 쓴다. "
            "마지막에 크게 변했다면 그때의 전후 값 한 쌍을 요약에 넣는다. "
            "저장 기록이면 '기록 끝에서 크게 늘었습니다'처럼 과거형으로 답한다. "
            "기록 안의 경과 시간을 지금으로부터 얼마 전이라는 표현으로 바꾸지 않는다. "
            "구간 중간의 값 하나로 갑자기 변했다고 표현하지 않는다. "
            "값이 달라진 방향을 일상어로 설명하고, 이미 답할 수 있는 질문에 되묻거나 "
            "추가 설명을 제안하는 말로 마무리하지 않는다."
        )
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
