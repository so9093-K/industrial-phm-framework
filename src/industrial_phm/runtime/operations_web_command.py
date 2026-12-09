"""Bounded local IPC for a future supervisor-owned Operations Web writer.

Only an active supervisor holding the workspace lifetime lease may host this
broker. Creating a broker grants no HTTP or UI write permission by itself.
The token, peer process identity and allowlisted source action are all required.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import socketserver
import struct
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from industrial_phm.application import (
    SourceAlreadyRegisteredError,
    UnknownRegisteredSourceError,
)
from industrial_phm.runtime.operations_web_actions import (
    WEB_SOURCE_ACTION_ROUTES,
    execute_web_source_action,
)
from industrial_phm.runtime.operations_web_review import WebReviewConflict, WebReviewNotFound
from industrial_phm.runtime.operations_web_setup import SourceControlConflict

_MAX_MESSAGE_BYTES = 8192
_MAX_REQUESTS_PER_GENERATION = 512
_TIMEOUT_SECONDS = 5.0
_LONG_TIMEOUT_SECONDS = 30.0
# Commands that read stored records and compute before they answer. The broker is its own
# process: its first change or outlook calculation after a start does not reuse the Web
# process's results and takes ~10 s on a month of 1-minute power data.
_LONG_ROUTES = frozenset(
    {
        "/api/v1/analysis/phase-file",
        "/api/v1/phm/models/build",
        "/api/v1/explore/change-reviews/confirm",
        "/api/v1/phm/explanations/request",
        "/api/v1/outlook/captures/confirm",
    }
)


class WebCommandRejected(RuntimeError):
    """A bounded, safe-to-display failure returned by the supervisor broker."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class WebCommandOutcomeUnknown(RuntimeError):
    """Transport failed; the mutation may have happened, so never retry implicitly."""


class WebCommandClient:
    """Client capability passed only to the intended supervised Web child."""

    def __init__(self, socket_path: str, token: str) -> None:
        self.socket_path = socket_path
        self._token = token

    def execute(
        self,
        route: str,
        payload: dict[str, object],
        *,
        request_id: str | None = None,
        prepared_payload: dict[str, object] | None = None,
    ) -> dict[str, object]:
        if route not in WEB_SOURCE_ACTION_ROUTES:
            raise WebCommandRejected("invalid_source_action")
        identifier = secrets.token_hex(16) if request_id is None else request_id

        def encode(body: dict[str, object]) -> bytes:
            message = {
                "version": 1,
                "token": self._token,
                "request_id": identifier,
                "route": route,
                "payload": body,
            }
            return (
                json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
                + "\n"
            ).encode()

        try:
            encoded = encode(prepared_payload if prepared_payload is not None else payload)
            if prepared_payload is not None and len(encoded) > _MAX_MESSAGE_BYTES:
                # The supervisor can prepare a snapshot that exceeds the wire limit itself.
                encoded = encode(payload)
            if len(encoded) > _MAX_MESSAGE_BYTES:
                raise WebCommandRejected("invalid_source_action")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                timeout = _LONG_TIMEOUT_SECONDS if route in _LONG_ROUTES else _TIMEOUT_SECONDS
                connection.settimeout(timeout)
                connection.connect(self.socket_path)
                connection.sendall(encoded)
                with connection.makefile("rb") as reader:
                    response_bytes = reader.readline(_MAX_MESSAGE_BYTES + 1)
            if not response_bytes or len(response_bytes) > _MAX_MESSAGE_BYTES:
                raise WebCommandOutcomeUnknown("command response incomplete")
            response = json.loads(response_bytes)
        except (OSError, TimeoutError, UnicodeError, json.JSONDecodeError) as error:
            raise WebCommandOutcomeUnknown("supervisor command outcome unknown") from error
        if not isinstance(response, dict):
            raise WebCommandOutcomeUnknown("invalid supervisor command response")
        if response.get("ok") is not True:
            code = response.get("code")
            if not isinstance(code, str):
                raise WebCommandOutcomeUnknown("invalid supervisor error response")
            raise WebCommandRejected(code)
        result = response.get("result")
        if not isinstance(result, dict):
            raise WebCommandOutcomeUnknown("invalid supervisor success response")
        return cast(dict[str, object], result)


class SupervisorWebCommandBroker:
    """One short-lived, PID-bound command gate for the active UI child."""

    def __init__(self, workspace: Path, socket_path: str) -> None:
        self.workspace = workspace.resolve()
        from industrial_phm.runtime.operations_web_phm_explanation import (
            initialize_explanation_manager,
        )

        initialize_explanation_manager(self.workspace)
        from industrial_phm.runtime.operations_web_file_history import FileHistoryJobs

        self.file_history = FileHistoryJobs(self.workspace)
        from industrial_phm.runtime.public_datasets import PublicDatasetJobs

        self.public_datasets = PublicDatasetJobs(self.workspace)
        self.socket_path = socket_path
        self.upload_directory = Path(socket_path).parent / "uploads"
        self.token = secrets.token_urlsafe(32)
        self._child_pid: int | None = None
        self._lock = threading.Lock()
        self._seen: dict[str, tuple[str, dict[str, object]]] = {}

    def bind_child(self, pid: int) -> None:
        """Bind capability to the actual launched UI process identity."""
        if self._child_pid is not None or isinstance(pid, bool) or pid <= 0:
            raise ValueError("Web command child identity already bound or invalid")
        self._child_pid = pid

    def _peer_authorized(self, connection: socket.socket) -> bool:
        if self._child_pid is None or not hasattr(socket, "SO_PEERCRED"):
            return False
        try:
            credentials = connection.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            )
            pid, uid, _gid = struct.unpack("3i", credentials)
        except OSError, ValueError, struct.error:
            return False
        return bool(pid == self._child_pid and uid == os.geteuid())

    def handle(self, connection: socket.socket) -> None:
        connection.settimeout(_TIMEOUT_SECONDS)
        if not self._peer_authorized(connection):
            # 요청을 다 받은 뒤 거절한다. 읽기 전에 닫으면 아직 보내던 쪽은 거절 답 대신
            # 끊긴 연결(BrokenPipe)을 받아, 거절이 '결과 불명'으로 바뀐다.
            try:
                with connection.makefile("rb") as reader:
                    reader.readline(_MAX_MESSAGE_BYTES + 1)
            except OSError, TimeoutError:
                pass
            self._reply(connection, {"ok": False, "code": "write_not_authorized"})
            return
        try:
            with connection.makefile("rb") as reader:
                data = reader.readline(_MAX_MESSAGE_BYTES + 1)
            if not data or len(data) > _MAX_MESSAGE_BYTES:
                self._reply(connection, {"ok": False, "code": "invalid_source_action"})
                return
            request = json.loads(data)
            if not isinstance(request, dict):
                raise ValueError("request must be an object")
            token = request.get("token")
            if not isinstance(token, str) or not secrets.compare_digest(token, self.token):
                self._reply(connection, {"ok": False, "code": "write_not_authorized"})
                return
            route, payload, identifier = (
                request.get("route"),
                request.get("payload"),
                request.get("request_id"),
            )
            if (
                request.get("version") != 1
                or set(request) != {"version", "token", "request_id", "route", "payload"}
                or not isinstance(route, str)
                or route not in WEB_SOURCE_ACTION_ROUTES
                or not isinstance(payload, dict)
                or any(not isinstance(key, str) for key in payload)
                or not isinstance(identifier, str)
                or len(identifier) != 32
                or any(char not in "0123456789abcdef" for char in identifier)
            ):
                raise ValueError("invalid bounded command")
            identity = json.dumps([route, payload], sort_keys=True, allow_nan=False)
            if route in _LONG_ROUTES:
                connection.settimeout(_LONG_TIMEOUT_SECONDS)
            with self._lock:
                cached = self._seen.get(identifier)
                if cached is not None:
                    response = (
                        cached[1]
                        if cached[0] == identity
                        else {"ok": False, "code": "command_request_conflict"}
                    )
                elif len(self._seen) >= _MAX_REQUESTS_PER_GENERATION:
                    response = {"ok": False, "code": "command_capacity_exceeded"}
                else:
                    response = self._execute(route, cast(dict[str, object], payload))
                    self._seen[identifier] = (identity, response)
        except ValueError, TypeError, UnicodeError, json.JSONDecodeError:
            response = {"ok": False, "code": "invalid_source_action"}
        except OSError, TimeoutError:
            response = {"ok": False, "code": "source_state_unavailable"}
        self._reply(connection, response)

    def _execute(self, route: str, payload: dict[str, object]) -> dict[str, object]:
        try:
            if route == "/api/v1/sources/file/backfill/start":
                return {"ok": True, "result": self.file_history.start(payload)}
            if route == "/api/v1/datasets/import":
                return {"ok": True, "result": self.public_datasets.start(payload)}
            if route in {
                "/api/v1/sources/file/upload",
                "/api/v1/sources/file/upload/preflight",
            }:
                result = execute_web_source_action(
                    self.workspace, route, payload, upload_directory=self.upload_directory
                )
            else:
                result = execute_web_source_action(self.workspace, route, payload)
            return {"ok": True, "result": result}
        except SourceAlreadyRegisteredError:
            return {"ok": False, "code": "source_id_exists"}
        except SourceControlConflict:
            return {"ok": False, "code": "source_control_conflict"}
        except WebReviewConflict:
            return {"ok": False, "code": "review_state_conflict"}
        except WebReviewNotFound:
            return {"ok": False, "code": "review_evidence_not_found"}
        except UnknownRegisteredSourceError:
            return {"ok": False, "code": "source_not_found"}
        except ValueError, TypeError, UnicodeError, FileNotFoundError, NotADirectoryError:
            return {"ok": False, "code": "invalid_source_action"}
        except OSError, RuntimeError:
            return {"ok": False, "code": "source_state_unavailable"}

    @staticmethod
    def _reply(connection: socket.socket, response: dict[str, object]) -> None:
        try:
            payload = (json.dumps(response, allow_nan=False, separators=(",", ":")) + "\n").encode()
            if len(payload) > _MAX_MESSAGE_BYTES:
                payload = b'{"ok":false,"code":"source_state_unavailable"}\n'
            connection.sendall(payload)
        except OSError, TimeoutError:
            # The caller observes outcome_unknown; never reissue its command here.
            pass


class _UnixWebServer(socketserver.ThreadingUnixStreamServer):
    # In-flight writes must finish before the supervisor releases its lifetime lock.
    daemon_threads = False
    block_on_close = True
    # Many parallel browser actions must reach the bounded serialized dispatcher.
    request_queue_size = 128


@contextmanager
def open_supervisor_web_command_broker(workspace: Path) -> Iterator[SupervisorWebCommandBroker]:
    """Bind a private ephemeral socket; caller must hold supervisor.lock throughout."""
    if not hasattr(socket, "SO_PEERCRED") or os.name != "posix":
        raise RuntimeError("supervised Web commands require Linux peer credentials")
    with tempfile.TemporaryDirectory(prefix="phm-web-command-") as directory:
        os.chmod(directory, 0o700)
        path = str(Path(directory) / "command.sock")
        (Path(directory) / "uploads").mkdir(mode=0o700)
        broker = SupervisorWebCommandBroker(workspace, path)

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                broker.handle(cast(socket.socket, self.request))

        with _UnixWebServer(path, Handler) as server:
            os.chmod(path, 0o600)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            from industrial_phm.runtime.operations_web_change_review import (
                prepare_change_reviews,
            )

            # 첫 판단 저장이 한 달 기록을 다시 읽느라 기다리지 않게,
            # 저장 기록의 특이사항을 미리 읽어 둔다.
            threading.Thread(
                target=prepare_change_reviews,
                args=(broker.workspace,),
                daemon=True,
                name="phm-change-review-prepare",
            ).start()
            try:
                yield broker
            finally:
                server.shutdown()
                thread.join(timeout=_TIMEOUT_SECONDS)
                broker.file_history.close()
                broker.public_datasets.close()
