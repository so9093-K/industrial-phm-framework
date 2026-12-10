"""Supervisor-authorized, nonblocking PHM explanations and existing human review linkage."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from threading import Lock, Thread
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from industrial_phm.application import JsonFindingReviewRepository, JsonOperationalFindingRepository
from industrial_phm.application.acquisition_snapshot import SqliteAcquisitionSnapshotRepository
from industrial_phm.application.operational import OperationalFinding
from industrial_phm.application.phm_analysis import SqlitePhmAnalysisStore
from industrial_phm.application.phm_explanation import PhmExplanationStore, explanation_context
from industrial_phm.genai.change_answer import generate_change_answer
from industrial_phm.genai.local_explanation import AnalysisExplanationError, ExplanationProvider
from industrial_phm.runtime.operations_web_change_context import (
    OPENS,
    VIEWS,
    analysis_descriptions,
    change_analyses,
    measurement_time,
    mentioned_analysis,
    screen_view,
    selected_change,
    view_facts,
)
from industrial_phm.runtime.operations_web_load_comparison import (
    load_comparison_for_answer,
    load_comparison_query,
    read_load_comparison,
)
from industrial_phm.runtime.operations_workspace import OperationsWorkspace

_MANAGERS: dict[Path, ExplanationManager] = {}
_LOCK = Lock()
# 특이사항 대화에서 모델에 함께 넘기는 앞선 문답 수.
_TURNS = 6


def configured_provider() -> ExplanationProvider:
    """The explanation model this workspace's supervisor is configured to ask.

    ``INDUSTRIAL_PHM_GENAI_*`` names the model server. ``INDUSTRIAL_PHM_GENAI_FALLBACK_*``
    optionally names a second server asked when the first cannot be reached, such as the
    local model server behind a remote one that is switched off at night.
    """

    def setting(name: str, default: str = "") -> str:
        # compose는 설정하지 않은 값을 빈 문자열로 넘긴다. 빈 값은 설정하지 않은 것으로 본다.
        return os.environ.get("INDUSTRIAL_PHM_GENAI_" + name, "").strip() or default

    allow_remote = setting("ALLOW_REMOTE") == "1"
    fallback_url = setting("FALLBACK_BASE_URL")
    fallback = (
        ExplanationProvider(
            base_url=fallback_url,
            model=setting("FALLBACK_MODEL", "local-main"),
            api_key=setting("FALLBACK_API_KEY") or None,
            allow_remote=allow_remote,
            timeout_seconds=float(setting("FALLBACK_TIMEOUT_SECONDS", "120")),
        )
        if fallback_url
        else None
    )
    return ExplanationProvider(
        base_url=setting("BASE_URL", "http://127.0.0.1:9400/v1"),
        model=setting("MODEL", "local-main"),
        api_key=setting("API_KEY") or None,
        allow_remote=allow_remote,
        timeout_seconds=float(setting("TIMEOUT_SECONDS", "120")),
        fallback=fallback,
    )


class ExplanationManager:
    def __init__(self, root: Path) -> None:
        self.workspace = OperationsWorkspace(root)
        self.owner = uuid4().hex
        self.store = PhmExplanationStore(self.workspace.phm_explanation_path)
        self.store.recover(self.owner)

    def request_change(self, context: dict[str, Any], screen: dict[str, Any]) -> dict[str, object]:
        if parent := context.get("parent_id"):
            context["history"] = self._thread(parent, context)
        return self._enqueue(context, configured_provider(), screen=screen)

    def _enqueue(
        self,
        context: dict[str, Any],
        provider: ExplanationProvider,
        *,
        screen: dict[str, Any],
    ) -> dict[str, object]:
        stored = {
            key: value
            for key, value in context.items()
            if key
            not in {
                "history",
                "load_profile",
                "compare_load",
                "load_comparison_result",
                "analyses",
                "active_analysis",
                "record_year",
            }
        }
        identifier = self.store.request(stored, model=provider.model, owner=self.owner)

        def generate() -> None:
            comparison: dict[str, Any] | None = None
            opened: str | None = None
            answer: dict[str, Any]
            try:
                analyses = analysis_descriptions(
                    list(context.get("analyses") or []),
                    vibration=not str(context["binding_id"]).startswith("history:"),
                )
                if "load_comparison_result" in context:
                    # 이 대화에서 이미 본 비교는 다시 실행하지 않는다.
                    analyses.pop("compare_same_load", None)
                if context.get("compare_load"):
                    answer = {"tool": "compare_same_load"}
                else:
                    answer = generate_change_answer(
                        context | {"screen": screen}, provider, analyses=analyses
                    )
                chosen = answer.pop("tool", None)
                if chosen == "compare_same_load" and (plan := context.get("load_profile")):
                    comparison = read_load_comparison(
                        self.workspace, plan["query"], plan["interpretation"]
                    )
                    self.store.publish_comparison(identifier, owner=self.owner, result=comparison)
                    context["load_comparison_result"] = load_comparison_for_answer(comparison)
                elif chosen is not None and chosen != "compare_same_load":
                    # 고른 분석 화면은 답 아래 링크로 열린다. 링크 이름이 그 화면을 말하므로
                    # 답에 소개 문장을 시키지 않는다(시켰더니 매번 같은 문장이 붙었다).
                    opened = chosen
                    # 그 화면의 수치를 읽을 수 있으면 답이 그 수치로 말한다. 없으면 모델은
                    # '주파수 데이터가 없다'고 답하고 링크만 붙었다.
                    if not context.get("active_analysis") and (
                        numbers := self._opened_numbers(context, OPENS[chosen])
                    ):
                        context["opened_view"] = {f"{VIEWS[OPENS[chosen]]} 화면": numbers}
                if chosen:
                    answer = generate_change_answer(context | {"screen": screen}, provider)
            except AnalysisExplanationError:
                self.store.finish(
                    identifier,
                    owner=self.owner,
                    error="AI explanation unavailable",
                    answer={"load_comparison": comparison} if comparison is not None else None,
                )
            else:
                text = (answer["summary"] + " " + answer.get("next_step", "")).strip()
                if opened is None and comparison is None:
                    # 말로 권한 화면을 답 아래 링크로 연다.
                    # 정해 둔 후속 링크가 다른 화면을 가리키지 않게 한다.
                    opened = mentioned_analysis(answer["summary"], analyses)
                if comparison is not None:
                    answer = answer | {"load_comparison": comparison}
                if opened is not None:
                    answer = answer | {"analysis": opened}
                self.store.finish(identifier, owner=self.owner, text=text, answer=answer)

        Thread(target=generate, name="phm-explanation", daemon=True).start()
        return {
            "schema_version": 1,
            "explanation_id": identifier,
            "status": "pending",
            "binding_id": context["binding_id"],
            "position": context["position"],
            **({"change_id": context["change_id"]} if context.get("change_id") else {}),
        }

    def _opened_numbers(self, context: dict[str, Any], view: str) -> dict[str, str]:
        """What the analysis the AI opens shows for this change, read as the screen reads it."""
        until = context.get("until")
        vibration = not str(context["binding_id"]).startswith("history:")
        scope = (
            {"acquisition_until" if vibration else "record_until": str(until)}
            if until is not None
            else None
        )
        try:
            change = selected_change(
                self.workspace, context["asset_id"], context["change_id"], scope
            )
            return view_facts(self.workspace, change, view)
        except ValueError, LookupError, OSError:
            # 그 사이 기록이 달라졌으면 수치 없이 답하고 링크만 연다.
            return {}

    def _parent(self, parent_id: str, context: dict[str, Any]) -> dict[str, Any]:
        """Read one completed turn from the same selected comparison and conversation."""
        parent = self.store.get(parent_id)
        same = parent is not None and (
            parent["binding_id"],
            parent["position"],
            parent["context"]["signal_comparison"]["previous_position"],
            parent["context"].get("change_id"),
            parent["context"].get("conversation_id"),
            parent["context"].get("until"),
        ) == (
            context["binding_id"],
            context["position"],
            context["signal_comparison"]["previous_position"],
            context.get("change_id"),
            context.get("conversation_id"),
            context.get("until"),
        )
        if parent is None or not same or parent["status"] != "complete" or not parent["answer"]:
            raise ValueError("follow-up must continue a completed answer of the same comparison")
        return parent

    def _thread(self, parent_id: str, context: dict[str, Any]) -> list[dict[str, str]]:
        """The conversation a change question continues, oldest first.

        A conversation needs what was already said. Each answer is a few sentences, so the
        last ``_TURNS`` turns stay a small request.
        """
        turns: list[dict[str, str]] = []
        current: str | None = parent_id
        while current is not None and len(turns) < _TURNS:
            record = self._parent(current, context)
            turns.insert(
                0,
                {"question": record["context"]["question"], "answer": record["answer"]["summary"]},
            )
            if (
                not context.get("active_analysis")
                and (comparison := record["answer"].get("load_comparison"))
                and comparison["status"] == "ready"
            ):
                context.setdefault("load_comparison_result", load_comparison_for_answer(comparison))
            current = record["context"].get("parent_id")
        return turns


def initialize_explanation_manager(root: Path) -> ExplanationManager:
    with _LOCK:
        manager = _MANAGERS.get(root)
        if manager is None:
            manager = ExplanationManager(root)
            _MANAGERS[root] = manager
        return manager


def change_conversation_id(value: str) -> str:
    if len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("invalid change conversation")
    return value


# 화면의 판단보다 앞에 오는 항목: 설비 이름과 그래프에서 짚은 곳.
_BEFORE_CARD = frozenset({"설비", "그래프에서 짚은 곳"})


def _shown_values(text: str) -> dict[str, str]:
    """Values the person sees on the screen, sent with the question as a short JSON object.

    Args:
        text: The JSON the browser sent: up to eight label → value pairs.

    Returns:
        The labels and values.

    Raises:
        ValueError: The text is too long or not a small object of short strings.
    """
    if len(text.encode()) > 1800:
        raise ValueError("invalid screen values")
    values = json.loads(text)
    if (
        not isinstance(values, dict)
        or not 1 <= len(values) <= 8
        or not all(
            isinstance(value, str) and value and 0 < len(key) <= 100 and len(value) <= 220
            for key, value in values.items()
        )
    ):
        raise ValueError("invalid screen values")
    return values


def prepare_web_explanation(
    workspace: OperationsWorkspace, payload: dict[str, object]
) -> dict[str, object]:
    """Read the change in the Web process, where the monitoring view is already prepared."""
    if "_change" in payload or "screen" in payload:
        raise ValueError("unexpected explanation fields")
    if "change_id" not in payload:
        return payload
    if (
        not {"asset_id", "change_id", "question", "conversation_id"}
        <= set(payload)
        <= {
            "asset_id",
            "change_id",
            "question",
            "conversation_id",
            "parent_id",
            "record_until",
            "acquisition_until",
            "analysis",
            "at",
            "view",
            "view_snapshot",
            "judgement",
        }
    ):
        raise ValueError("unexpected change explanation fields")
    if not all(isinstance(value, str) for value in payload.values()):
        raise ValueError("invalid change question")
    conversation = change_conversation_id(str(payload["conversation_id"]))
    asset, key, change_question = (
        str(payload["asset_id"]),
        str(payload["change_id"]),
        str(payload["question"]).strip(),
    )
    if (
        not asset
        or len(asset) > 512
        or len(key) != 64
        or any(c not in "0123456789abcdef" for c in key)
        or not 1 <= len(change_question) <= 600
    ):
        raise ValueError("invalid selected change or question")
    parent = payload.get("parent_id")
    if parent is not None and len(str(parent)) > 128:
        raise ValueError("invalid follow-up")
    scope: dict[str, str] = {
        k: str(payload[k]) for k in ("record_until", "acquisition_until") if k in payload
    }
    context = selected_change(workspace, asset, key, scope)
    history_change = context.get("history_change")
    if history_change:
        record_start = datetime.fromisoformat(history_change["start"]).astimezone(
            ZoneInfo("Asia/Seoul")
        )
        context["record_year"] = record_start.year
    query = load_comparison_query(context)
    if payload.get("analysis") is not None and (
        payload["analysis"] != "same_load" or query is None
    ):
        raise ValueError("unavailable change analysis")
    if query is not None:
        context["load_profile"] = {
            "query": query,
            "interpretation": context["history_change"]["interpretation_id"],
        }
    if payload.get("analysis") == "same_load":
        context["compare_load"] = True
    analyses = change_analyses(context, same_load=query is not None)
    if (at := payload.get("at")) is not None:
        # 그래프에서 짚은 곳: 전력은 시각(시간대 포함), 진동은 측정 번호.
        text = str(at)
        if len(text) > 64:
            raise ValueError("invalid pointed place")
        if "history_change" in context:
            if datetime.fromisoformat(text).utcoffset() is None:
                raise ValueError("invalid pointed place")
        elif not text.isdigit():
            raise ValueError("invalid pointed place")
        context["at"] = text
    view = payload.get("view")
    snapshot = payload.get("view_snapshot")
    judgement = payload.get("judgement")
    values: dict[str, str] = {}
    name = ""
    if view is not None:
        if view not in VIEWS or not isinstance(snapshot, str):
            raise ValueError("invalid analysis view")
        values = _shown_values(snapshot)
        name = VIEWS[str(view)]
    elif snapshot is not None:
        raise ValueError("analysis view is required for results")
    # 분석 탭에서 물어도 같은 특이사항이다: 요약과 같은 맥락(특이사항·이어질 경우·
    # 함께 달라진 신호·화면의 판단)을 준다. 탭의 결과만 주었더니 '다른 신호는 그대로'라고
    # 지어내고, 탭마다 할 일이 달랐다.
    screen: dict[str, Any] = screen_view(workspace, context)
    if judgement is not None:
        # 사용자가 보고 있는 판단(기준·남은 여유·넘는 때·교체 권장): 특이사항 바로 뒤에 둔다.
        shown = _shown_values(str(judgement))
        screen = {
            key: value
            for part in (
                {k: v for k, v in screen.items() if k != "특이사항" and k in _BEFORE_CARD},
                {"특이사항": screen["특이사항"], "화면의 판단": shown},
                {k: v for k, v in screen.items() if k != "특이사항" and k not in _BEFORE_CARD},
            )
            for key, value in part.items()
        }
    if view is not None:
        # 지금 보고 있는 분석 화면의 결과와, 같은 변화를 요약에서 본 것을 나눠 준다.
        # 한 층에 펼쳤더니 '이 화면의 결과'를 물어도 요약의 수치로 답했다.
        context["active_analysis"] = name
        context["answer_view"] = name
        if shown_scope := values.get("조회 범위"):
            context["analysis_scope"] = shown_scope
        context.pop("compare_load", None)
        screen = {
            "설비": screen["설비"],
            f"지금 보고 있는 {name} 화면": values,
            "같은 특이사항의 요약": {k: v for k, v in screen.items() if k != "설비"},
        }
    else:
        context["answer_view"] = "변화 조사"
        if history_change:
            # The overview reads the selected change and other points of the same stored record.
            context["analysis_scope"] = screen["특이사항"]["언제"]
        else:
            change = context["vibration_change"]
            period = context.get("vibration_period")
            context["analysis_scope"] = (
                f"{measurement_time(change['from'], period)} ~ "
                f"{measurement_time(change['to'], period)}"
            )
        if "그래프에서 짚은 곳" in screen:
            # 대화에 '어디를 짚고 물었는지'를 함께 보인다.
            context["pointed"] = screen["그래프에서 짚은 곳"]["때"]
    context["analyses"] = (
        [name for name in analyses if OPENS.get(name) != view and name != "compare_same_load"]
        if view is not None
        else list(analyses)
    )
    context.pop("history_change", None)
    context.pop("vibration_change", None)
    context.pop("vibration_current_axes", None)
    context.pop("vibration_period", None)
    context.pop("vibration_last", None)
    context["question"] = change_question
    context["conversation_id"] = conversation
    if parent:
        context["parent_id"] = parent
    return {"_change": context, "screen": screen}


def request_phm_explanation(root: Path, payload: dict[str, object]) -> dict[str, object]:
    if "change_id" in payload:
        payload = prepare_web_explanation(OperationsWorkspace(root), payload)
    if set(payload) == {"_change", "screen"}:
        # Only the authenticated Web child constructs this command. The HTTP handler rejects
        # those fields in browser requests before forwarding a command to the supervisor.
        context, screen = payload["_change"], payload["screen"]
        if not isinstance(context, dict) or not isinstance(screen, dict):
            raise ValueError("invalid prepared change")
        return initialize_explanation_manager(root).request_change(context, screen)
    # 모델 결과를 따로 해설하던 요청은 화면의 'AI에게 질문' 대화창으로 합쳤다: 변화 질문만 받는다.
    raise ValueError("unexpected explanation fields")


def request_phm_review(root: Path, payload: dict[str, object]) -> dict[str, object]:
    if set(payload) != {"binding_id", "position", "explanation_id"}:
        raise ValueError("invalid PHM review fields")
    binding_id, position, identifier = (
        payload["binding_id"],
        payload["position"],
        payload["explanation_id"],
    )
    if (
        not isinstance(binding_id, str)
        or isinstance(position, bool)
        or not isinstance(position, int)
    ):
        raise ValueError("invalid PHM review selection")
    workspace = OperationsWorkspace(root)
    explanations = PhmExplanationStore(workspace.phm_explanation_path)
    context = explanation_context(
        SqlitePhmAnalysisStore(workspace.phm_analysis_path),
        workspace.models_path,
        SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path),
        binding_id,
        position,
        include_signals=False,
    )
    record = None
    if identifier is not None:
        if not isinstance(identifier, str):
            raise ValueError("invalid explanation identity")
        record = explanations.get(identifier)
        if (
            record is None
            or record["status"] != "complete"
            or (record["binding_id"], record["position"], record["analysis_run_id"])
            != (binding_id, position, context["analysis_run_id"])
        ):
            raise ValueError("explanation does not match reviewed analysis")
    run_id = context["analysis_run_id"]
    finding = OperationalFinding(
        finding_id="finding-phm-" + run_id,
        analysis_run_id=run_id,
        asset_id=context["asset_id"],
        measurement_point_id=context["measurement_point_id"],
        observed_at=datetime.fromisoformat(context["event_start"] or context["processed_at"]),
        capability_id="phm-" + context["output"]["task"],
        finding_semantics_id="phm-human-review-request-v1",
        state="REVIEW_REQUIRED",
        evidence_refs=("phm-result-" + run_id,),
    )
    JsonOperationalFindingRepository(workspace.finding_state_path).record(finding)
    if record is not None:
        explanations.link_finding(record["id"], finding.finding_id)
    status = JsonFindingReviewRepository(workspace.maintenance_review_state_path).status_for(
        finding.finding_id
    )
    return {
        "schema_version": 1,
        "finding_id": finding.finding_id,
        "explanation_id": identifier,
        "status": status.value,
        "analysis_run_id": run_id,
        "meaning": "human-review-not-maintenance-or-diagnosis",
    }
