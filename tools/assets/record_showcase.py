"""Record the README's walkthrough GIFs (assets/showcase/*.gif) from a running Operations stack.

Each clip follows one decision on the stored records 베어링 1-1 and 공기압축기 5650: the monitor
puts the equipment first, the summary says how much margin is left, the AI is asked, and the
judgement is kept. The bearing analysis clips go one analysis each (frequency, anomaly score,
outlook), starting once that analysis is drawn: the result is enlarged, then the analysis' own
question is asked and its answer read.
Frames come from the browser's own screencast, so text stays sharp. Waiting (page loads, the
AI's answer) is kept on screen but played faster, and the AI's answer is enlarged long enough to
read: it is the result the clip is about.

The clips ask the AI and add a review memo, so point this at a copy of a workspace that already
holds both records, published on another port, never at a workspace in use. The server answers
only its own address (127.0.0.1:2718), so pages are opened at that address and every request is
sent to --base. Run from the repository root:
    uv run --no-sync --with imageio-ffmpeg python -m tools.assets.record_showcase \
        --base http://127.0.0.1:2878
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[2]
# 서버가 받는 주소: Host가 이 주소가 아니면 거절한다(DNS 재바인딩 방지).
APP = "http://127.0.0.1:2718"
TARGET = ROOT / "assets" / "showcase"
VIEWPORT = {"width": 1440, "height": 900}
# GitHub README 본문 폭에서 글자가 읽히는 크기와 파일 크기의 균형.
WIDTH, FPS = 1080, 10
# 기다리는 동안(화면 읽기·AI 답)은 보여 주되 이 길이로 줄여 재생한다.
WAIT_SECONDS = 1.6
# 확대할 때 들어가고 나오는 시간, 그리고 확대한 칸의 최소 폭(화면 폭 1440의 절반 = 2배 확대).
ZOOM_EASE, ZOOM_MIN_WIDTH = 0.6, 720

# 누른 곳이 보이도록 화면에 커서를 그린다(화면 녹화에는 마우스가 찍히지 않는다).
CURSOR = """
addEventListener('DOMContentLoaded', () => {
  const dot = document.createElement('div');
  dot.style.cssText = 'position:fixed;z-index:99999;width:22px;height:22px;margin:-11px 0 0 -11px;'
    + 'border-radius:50%;background:rgb(30 96 140 / .28);border:2px solid rgb(30 96 140 / .85);'
    + 'pointer-events:none;left:-40px;top:-40px;transition:transform .12s';
  document.body.appendChild(dot);
  addEventListener('mousemove', e => {
    dot.style.left = e.clientX + 'px';
    dot.style.top = e.clientY + 'px';
  }, true);
  addEventListener('mousedown', () => dot.style.transform = 'scale(.7)', true);
  addEventListener('mouseup', () => dot.style.transform = '', true);
});
"""


# 답이 든 대화창만 움직인다(페이지는 그대로).
# edge가 "end"면 답 끝을, "start"면 답 첫 줄을 창에 맞춘다.
# 답이 창에 다 들어가는지와, 질문 말풍선이 아직 창 안에 보이는지 돌려준다.
_SCROLL_ANSWER = """(reply, [question, edge]) => {
  let box = reply.parentElement;
  while (box && !/(auto|scroll)/.test(getComputedStyle(box).overflowY)) box = box.parentElement;
  if (!box) return {fits: true, asked: true};
  const outer = box.getBoundingClientRect(), inner = reply.getBoundingClientRect();
  if (edge === "start") box.scrollTop += inner.top - outer.top - 8;
  else if (inner.bottom > outer.bottom) box.scrollTop += inner.bottom - outer.bottom + 8;
  const top = question ? question.getBoundingClientRect().top : outer.top;
  return {fits: inner.height + 16 <= outer.height, asked: top >= box.getBoundingClientRect().top};
}"""


@dataclass
class Clip:
    """Frames of one clip and the wall-clock spans to play faster."""

    name: str
    frames: list[tuple[float, bytes]] = field(default_factory=list)
    waits: list[tuple[float, float]] = field(default_factory=list)
    # (시작, 끝, (x, y, 폭, 높이)): 이 동안 화면의 이 칸을 키워 보인다.
    zooms: list[tuple[float, float, tuple[float, float, float, float]]] = field(
        default_factory=list
    )
    # GIF가 시작하는 때: 0이면 첫 프레임부터.
    start: float = 0.0
    end: float = 0.0


class Recorder:
    """Drive one page and keep its screencast frames."""

    def __init__(self, page: Any, cdp: Any, clip: Clip) -> None:
        self.page, self.cdp, self.clip = page, cdp, clip

    async def hold(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def begin(self) -> None:
        """Start the GIF here; opening the page before this is left out."""
        self.clip.start = time.monotonic()

    async def wait(self, ready: Any, timeout: float = 180) -> None:
        """Wait for something on screen; the waiting is played faster in the GIF."""
        start = time.monotonic()
        await ready.wait_for(timeout=timeout * 1000)
        self.clip.waits.append((start, time.monotonic()))

    async def focus(self, targets: list[Any], seconds: float) -> None:
        """Enlarge the screen area holding the targets for a while (16:10, at least 2x)."""
        boxes = [box for box in [await target.bounding_box() for target in targets] if box]
        assert boxes, "nothing to enlarge"
        left = min(box["x"] for box in boxes) - 24
        top = min(box["y"] for box in boxes) - 24
        right = max(box["x"] + box["width"] for box in boxes) + 24
        bottom = max(box["y"] + box["height"] for box in boxes) + 24
        ratio = VIEWPORT["width"] / VIEWPORT["height"]
        width = max(right - left, (bottom - top) * ratio, ZOOM_MIN_WIDTH)
        width = min(width, VIEWPORT["width"])
        height = width / ratio
        x = min(max((left + right) / 2 - width / 2, 0), VIEWPORT["width"] - width)
        y = min(max((top + bottom) / 2 - height / 2, 0), VIEWPORT["height"] - height)
        start = time.monotonic()
        await asyncio.sleep(seconds)
        self.clip.zooms.append((start, time.monotonic(), (x, y, width, height)))

    async def answer(self, area: Any, seconds: float = 8.0) -> str:
        """Let the AI's latest answer be read whole: enlarge it, with its question when it fits.

        An answer with its reasons listed can be taller than the chat window: the window is
        scrolled to the answer's end, and the question is enlarged with it only while it still
        shows above the answer.
        """
        await self.hold(1.0)
        question, reply = area.locator(".me").last, area.locator(".ai").last
        asked = await question.element_handle()
        shown = await reply.evaluate(_SCROLL_ANSWER, [asked, "end"])
        box = await reply.bounding_box()
        if box:
            # 누른 자리에 남은 커서가 답 글자를 가리지 않게 답 왼쪽으로 옮긴다.
            await self.page.mouse.move(box["x"] - 30, box["y"] + 20, steps=12)
        await self.hold(0.4)
        if shown["fits"]:
            await self.focus([question, reply] if shown["asked"] else [reply], seconds)
        else:
            # 창보다 긴 답: 첫 줄(답)부터 읽히게 위를 먼저 보이고, 이어 끝(할 일)까지 내린다.
            await reply.evaluate(_SCROLL_ANSWER, [asked, "start"])
            await self.focus([reply], seconds / 2)
            await reply.evaluate(_SCROLL_ANSWER, [asked, "end"])
            await self.focus([reply], seconds / 2)
        return await reply.inner_text()

    async def click(self, target: Any) -> None:
        """Move the cursor to the target, then click it."""
        await target.scroll_into_view_if_needed()
        box = await target.bounding_box()
        assert box is not None, "target is not visible"
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        await self.page.mouse.move(x, y, steps=18)
        await asyncio.sleep(0.35)
        await self.page.mouse.down()
        await asyncio.sleep(0.08)
        await self.page.mouse.up()


async def route_to(context: Any, base: str) -> None:
    """Send every request of pages opened at APP to the stack at base; abort anything else.

    The copy runs on another port, and the server accepts only its own Host. Nothing reaches
    the workspace in use at APP: each request is answered from base or aborted.
    """
    target = urlsplit(base)

    async def handle(route: Any) -> None:
        parts = urlsplit(route.request.url)
        if (parts.scheme, parts.netloc) != tuple(urlsplit(APP)[:2]):
            await route.abort()
            return
        url = urlunsplit((target.scheme, target.netloc, parts.path, parts.query, ""))
        # 가로챈 요청에는 브라우저가 붙이는 Sec-Fetch-Site가 없어, 서버가 쓰기(질문 저장)를
        # 거절했다. 페이지도 요청도 APP에서만 오고 다른 곳은 막으므로 같은 출처가 사실이다.
        headers = route.request.headers | {
            "host": urlsplit(APP).netloc,
            "sec-fetch-site": "same-origin",
        }
        try:
            response = await route.fetch(url=url, headers=headers, timeout=600_000)
        except Exception:
            await route.abort()
            return
        await route.fulfill(response=response)

    await context.route("**/*", handle)


async def record(browser: Any, name: str, scene: Any, base: str) -> Clip:
    """Run one scene and return its frames."""
    context = await browser.new_context(viewport=VIEWPORT, device_scale_factor=1, locale="ko-KR")
    await context.add_init_script(CURSOR)
    if base != APP:
        await route_to(context, base)
    page = await context.new_page()
    cdp = await context.new_cdp_session(page)
    clip = Clip(name)

    async def frame(event: dict[str, Any]) -> None:
        clip.frames.append((time.monotonic(), base64.b64decode(event["data"])))
        await cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})

    cdp.on("Page.screencastFrame", lambda event: asyncio.ensure_future(frame(event)))
    await cdp.send("Page.startScreencast", {"format": "png", "everyNthFrame": 1})
    await scene(Recorder(page, cdp, clip), APP)
    clip.end = time.monotonic()
    await cdp.send("Page.stopScreencast")
    await context.close()
    return clip


def summary_url(base: str, asset: str) -> str:
    return f"{base}/web/?page=assets&monitor_asset={quote(asset)}"


async def flow(r: Recorder, base: str) -> None:
    """베어링 1-1: notice it first, see the margin, ask the AI, keep the judgement."""
    page = r.page
    await page.goto(f"{base}/web/")
    await r.wait(page.locator(".asset-roster button").first)
    await r.wait(page.get_by_text("교체 권장").first)
    await r.hold(3.2)
    await r.click(page.locator("a.investigate").first)
    await r.wait(page.get_by_text("남았습니다").first)
    await r.hold(3.8)
    await r.click(page.locator("button.ai-toggle"))
    dock = page.locator("aside.dock")
    await r.hold(1.2)
    await r.click(dock.locator(".follow button").first)
    await r.wait(dock.get_by_role("button", name="판단 메모로").first)
    print("flow · AI:", await r.answer(dock))
    await r.click(dock.get_by_role("button", name="판단 메모로").last)
    dialog = page.locator("dialog[open]")
    await r.wait(dialog)
    await r.hold(2.6)
    # 처음 남기는 판단이면 판단을 골라 저장하고, 이미 판단이 있으면 메모만 덧붙인다.
    if await dialog.get_by_role("button", name="메모 추가").count():
        await r.click(dialog.get_by_role("button", name="메모 추가"))
    else:
        await r.click(dialog.get_by_text("추가 점검 필요", exact=True))
        await r.click(dialog.get_by_role("button", name="판단 저장"))
    await r.hold(2.0)
    await r.click(dialog.get_by_role("button", name="닫기"))
    await r.hold(0.6)
    await r.click(page.get_by_role("link", name="정비 검토"))
    await r.wait(page.get_by_text("검토 기록").first)
    await r.hold(4.0)


async def read_then_ask(r: Recorder, result: list[str], question: str) -> str:
    """Open the analysis view's AI, read the result beside it, then ask the suggested question.

    The chat opens first, as a person sees the suggested questions next to the result; it also
    narrows the result so that enlarging it makes the text readable.
    """
    page = r.page
    await r.click(page.locator("button.ai-toggle"))
    area = page.locator("#analysis-questions")
    asked = area.get_by_role("button", name=question)
    await r.wait(asked)
    await r.hold(0.8)
    await r.focus([page.locator(name).first for name in result], 6.0)
    await r.hold(0.6)
    await r.click(asked)
    await r.wait(area.get_by_role("button", name="복사").first)
    return await r.answer(area)


async def bearing_analysis(r: Recorder, base: str, tab: str, ready: str) -> None:
    """Open 베어링 1-1's change and go to one analysis tab."""
    page = r.page
    await page.goto(summary_url(base, "Bearing1_1"))
    await r.wait(page.get_by_text("남았습니다").first)
    await r.hold(1.2)
    await r.click(page.get_by_role("link", name="변화 구간의 주파수 비교").first)
    await r.wait(page.get_by_text("이 대역이 커지는 까닭").first)
    if tab != "주파수":
        await r.hold(0.6)
        await r.click(page.locator("nav.analysis-tabs a", has_text=tab))
    await r.wait(page.locator(ready).first)
    # 요약에서 들어가는 길은 flow가 보인다. 이 분석 GIF는 다른 탭이나 아직 그리는 칸의
    # 로딩 문구 없이 이 분석 결과부터 시작한다.
    await page.get_by_text("불러오고 있습니다").first.wait_for(state="hidden", timeout=180_000)
    r.begin()
    await r.hold(1.0)


async def bearing_spectrum(r: Recorder, base: str) -> None:
    """베어링 1-1 주파수: which band the grown vibration comes from and why; ask the cause."""
    await bearing_analysis(r, base, "주파수", ".cause-caption")
    result = [".spectrum-facts", ".spectrum-curve svg", ".cause-caption"]
    print("bearing-spectrum · AI:", await read_then_ask(r, result, "원인이 무엇인가요?"))
    await r.hold(1.0)


async def bearing_anomaly(r: Recorder, base: str) -> None:
    """베어링 1-1 이상 점수: the model's scores over the comparison range; ask if it agrees."""
    await bearing_analysis(r, base, "이상 점수", ".change-score")
    result = [".change-score", ".trend .chart svg"]
    print("bearing-anomaly · AI:", await read_then_ask(r, result, "모델도 이상으로 보나요?"))
    await r.hold(1.0)


async def bearing_outlook(r: Recorder, base: str) -> None:
    """베어링 1-1 전망: when the criterion is crossed at the recent pace; ask the decision."""
    await bearing_analysis(r, base, "전망", ".outlook-chart")
    result = [".result .result-statement", ".outlook-chart"]
    print("bearing-outlook · AI:", await read_then_ask(r, result, "지금 교체해야 하나요?"))
    await r.hold(1.0)


async def compressor(r: Recorder, base: str) -> None:
    """공기압축기 5650: how close to the rating, and whether to keep running."""
    page = r.page
    await page.goto(f"{base}/web/")
    await r.wait(page.get_by_text("정격의 86%").first)
    await r.hold(1.2)
    await r.click(page.locator(".asset-roster button", has_text="5650"))
    await r.hold(2.8)
    await r.click(page.locator("a.investigate").first)
    await r.wait(page.get_by_text("남았습니다").first)
    await r.hold(3.6)
    await r.click(page.locator("button.ai-toggle"))
    dock = page.locator("aside.dock")
    await r.hold(1.2)
    await r.click(dock.locator(".follow button").first)
    await r.wait(dock.get_by_role("button", name="판단 메모로").first)
    print("compressor · AI:", await r.answer(dock, 9.0))
    await r.hold(1.0)


SCENES = {
    "flow": flow,
    "bearing-spectrum": bearing_spectrum,
    "bearing-anomaly": bearing_anomaly,
    "bearing-outlook": bearing_outlook,
    "compressor": compressor,
}


def encode(clip: Clip, ffmpeg: str, target: Path) -> None:
    """Write the frames as a GIF: waits play in WAIT_SECONDS, zoom spans are enlarged."""
    from io import BytesIO

    from PIL import Image

    def rate(at: float) -> float:
        # GIF 1초에 흐르는 화면 시간: 기다림 안에서는 그 기다림을 WAIT_SECONDS로 줄인다.
        for start, end in clip.waits:
            if start <= at < end and end - start > WAIT_SECONDS:
                return (end - start) / WAIT_SECONDS
        return 1.0

    def crop(at: float) -> tuple[float, float, float, float] | None:
        # 확대 칸으로 들어갈 때와 나올 때는 전체 화면과 그 칸 사이를 ZOOM_EASE 동안 잇는다.
        whole = (0.0, 0.0, float(VIEWPORT["width"]), float(VIEWPORT["height"]))
        for start, end, box in clip.zooms:
            if start <= at < end:
                share = min(1.0, (at - start) / ZOOM_EASE, (end - at) / ZOOM_EASE)
                share = share * share * (3 - 2 * share)
                return tuple(a + (b - a) * share for a, b in zip(whole, box, strict=True))
        return None

    times = [at for at, _ in clip.frames]
    decoded: dict[int, Any] = {}
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        index, at, count = 0, max(times[0], clip.start), 0
        while at < clip.end:
            while index + 1 < len(times) and times[index + 1] <= at:
                index += 1
            if index not in decoded:
                decoded.clear()
                decoded[index] = Image.open(BytesIO(clip.frames[index][1])).convert("RGB")
            image = decoded[index]
            if (box := crop(at)) is not None:
                x, y, w, h = box
                image = image.crop((round(x), round(y), round(x + w), round(y + h))).resize(
                    (VIEWPORT["width"], VIEWPORT["height"]), Image.Resampling.LANCZOS
                )
            image.save(work / f"{count:05d}.png")
            count += 1
            at += rate(at) / FPS
        graph = (
            f"scale={WIDTH}:-1:flags=lanczos,split[a][b];"
            "[a]palettegen=stats_mode=full:max_colors=128[p];"
            "[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle"
        )
        subprocess.run(
            [
                ffmpeg,
                "-loglevel",
                "error",
                "-y",
                "-framerate",
                str(FPS),
                "-i",
                str(work / "%05d.png"),
                "-filter_complex",
                graph,
                "-loop",
                "0",
                str(target),
            ],
            check=True,
        )


def find_ffmpeg() -> str:
    try:
        import imageio_ffmpeg

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except ImportError:
        found = shutil.which("ffmpeg")
        if not found:
            message = "ffmpeg가 필요합니다: uv run --with imageio-ffmpeg 로 실행하세요."
            raise SystemExit(message) from None
        return found


async def main(base: str, names: list[str]) -> None:
    from playwright.async_api import async_playwright

    ffmpeg = find_ffmpeg()
    TARGET.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as runtime:
        browser = await runtime.chromium.launch()
        for name in names:
            clip = await record(browser, name, SCENES[name], base)
            target = TARGET / f"{name}.gif"
            encode(clip, ffmpeg, target)
            print(
                f"{target.relative_to(ROOT)} · {len(clip.frames)} frames · "
                f"{target.stat().st_size / 1e6:.1f} MB"
            )
        await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="http://127.0.0.1:2878", help="Operations 주소")
    parser.add_argument("clips", nargs="*", default=list(SCENES), choices=list(SCENES))
    arguments = parser.parse_args()
    asyncio.run(main(arguments.base.rstrip("/"), arguments.clips))
