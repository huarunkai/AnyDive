"""Authenticated, one-phone transport. No SSH, shell actions or browser routes."""

import argparse
import asyncio
from collections import deque
import hmac
import io
import os
import re
import secrets
import struct
from pathlib import Path
from time import monotonic

from aiohttp import WSMsgType, web
from PIL import Image

from . import diagnostics as log, messaging, vision
from ..android import Frame, H, W, changed
from .controller import Controller, UnsupportedAction
from .parallel import ParallelSession
from .live import Live
from ..model import read_key
from ..models import Models
from .model import OpenAI
from .phone_pair import configure


# Only preflight failures may trigger a different plan. Never retry an attempted action.
UNAVAILABLE = {
    "target_missing": "未定位到可用控件",
    "target_ambiguous": "多个控件符合条件",
    "scope_changed": "当前页面或输入窗口已变化",
    "no_target": "这个位置没有可点击的控件",
    "no_scroll": "当前区域没有可用的滚动控件，或已经滚动到底",
    "no_focus": "手机未提供可编辑的输入焦点",
    "no_enter": "此系统不支持回车动作，请使用可见的提交或搜索按钮",
    "no_window": "没有可用的应用窗口，请等页面加载完成",
    "overlay": "悬浮框挡住了目标，未执行点击",
    "draft_changed": "当前输入框与计划正文不一致，未提交",
}
REFUSED = {
    "protected": "密码、权限或受保护的系统页面需要本人操作",
    "disabled": "目标控件当前不可用，请检查页面状态",
    "edit_failed": "手机未确认编辑结果，为避免重复输入已停止本次操作",
    "rejected": "应用未接受这次操作，请手动完成这一步后继续",
    "interrupted": "手势被中断，请确认屏幕后继续",
    "editing": "你正在输入，已暂停自动操作",
    "unavailable": "无障碍服务未连接，请检查系统设置",
}

# Never include arbitrary phone-supplied text or editor contents in diagnostics.
_EDIT_LABELS = {
    "focus": frozenset((
        "no_window", "missing", "protected", "other_app", "other_window",
        "disabled", "not_focused", "hidden", "not_editable", "focused", "no_set_text",
    )),
    "input_path": frozenset((
        "root", "service", "ime", "ime_inactive", "ime_missing", "ime_blocked", "ime_changed",
        "ime_window", "ime_hidden",
    )),
}


def focus_reason(details):
    """Explain preflight failures without guessing the installed APK version."""
    path = details.get("input_path")
    if path in ("ime_inactive", "ime_missing"):
        return "输入连接未就绪"
    if path == "ime_blocked":
        return "无法确认当前是普通文本框"
    if path == "ime_hidden":
        return "未检测到屏幕键盘"
    if path == "ime_window":
        return "当前窗口未获得输入焦点"
    focus = details.get("focus")
    if focus == "disabled":
        return "系统将输入框标记为不可用"
    if focus in ("other_window", "other_app"):
        return "输入焦点与当前应用窗口不一致"
    if focus == "not_editable":
        return "当前控件未提供文字编辑功能"
    if focus == "hidden":
        return "系统报告当前输入框不可见"
    if not details:
        return "手机未返回焦点详情，请核对 APK 版本和输入焦点"
    return UNAVAILABLE["no_focus"]


class Phone:
    """Keep a fixed screen geometry for each authenticated sharing session."""

    handset = True

    def __init__(self, send, control):
        self.send = send
        self.control = control
        self.action_plan = self.visual_only = self.unified = False
        self.fast_demo = False
        self.reader = None
        self.failed_edit = False
        self.frame = None
        self.new_frame = asyncio.Event()
        self.recent = deque(maxlen=4)
        self.size = None
        self.last = None
        self.pending = None
        self.editing = False
        self.edit_epoch = 0
        self.resumed = asyncio.Event()
        self.resumed.set()
        self.serial = 0
        self.uncertain_action = None

    @property
    def online(self):
        return self.last is not None and monotonic() - self.last < 3

    def publish(self, data):
        if len(data) < 10 or len(data) > 1_500_000:
            raise ValueError("frame size")
        seq = struct.unpack_from(">Q", data, 1)[0]
        if seq < 1 or (self.frame and seq <= self.frame.seq):
            raise ValueError("frame order")
        with Image.open(io.BytesIO(data[9:]), formats=["JPEG"]) as src:
            width, height = src.size
            # Foldable and landscape clients use an unpadded, wider model canvas.
            if width == 864 and 360 <= height <= 1210:
                target = src.size
            elif width == W and W <= height <= 1440:
                target = (W, H)
            else:
                raise ValueError("unsupported frame size")
            if self.size and self.size != src.size:
                raise ValueError("rotation")
            self.size = src.size
            tw, th = target
            scale = min(tw / width, th / height)
            w, h = round(width * scale), round(height * scale)
            self.bounds = (tw - w) // 2, (th - h) // 2, w, h
            canvas = src.convert("RGB")
            if src.size != target:
                canvas = Image.new("RGB", target)
                canvas.paste(src.resize((w, h)), self.bounds[:2])
        if self.size == target:
            jpeg = data[9:]
        else:
            out = io.BytesIO()
            canvas.save(out, "JPEG", quality=90)
            jpeg = out.getvalue()
        self.last = monotonic()
        self.frame = Frame(seq, canvas, jpeg, self.last)
        self.recent.append(self.frame)
        self.new_frame.set()

    def heartbeat(self, seq):
        if not self.frame or seq != self.frame.seq:
            raise ValueError("heartbeat")
        self.last = monotonic()

    def point(self, x, y):
        left, top, w, h = self.bounds
        if not (left <= x < left + w and top <= y < top + h):
            raise ValueError("坐标落在画面外，已暂停")
        return [(x - left) * self.size[0] // w, (y - top) * self.size[1] // h]

    async def stable(self, after=None):
        """Sample the next observation after a gesture, even if pixels are unchanged."""
        return await self.wait_for_change(after, timeout=0.5, monitor=False)

    async def wait_for_change(self, after, timeout=None, *, monitor=True):
        """Wait on incoming frames, without polling the model on a static screen."""
        deadline = None if timeout is None else monotonic() + timeout
        while self.online and self.frame:
            if self.editing:
                await self.resumed.wait()
                continue
            f = self.frame
            if after is None or (f.seq > after.seq and (not monitor or changed(after, f))):
                return f
            remaining = None if deadline is None else deadline - monotonic()
            if remaining is not None and remaining <= 0:
                return f
            self.new_frame.clear()
            try:
                # Heartbeats update online without producing a frame. Wake to
                # detect a silent connection even in an indefinite watch.
                await asyncio.wait_for(
                    self.new_frame.wait(), 3 if remaining is None else min(remaining, 3)
                )
            except asyncio.TimeoutError:
                pass
        raise RuntimeError("手机画面已中断")

    def acknowledge(self, message):
        if not self.pending or message.get("id") != self.serial or self.pending.done():
            raise ValueError("unexpected receipt")
        result = message.get("result")
        if not isinstance(result, str) or (
            result not in ("ok", "stale")
            and result not in UNAVAILABLE
            and result not in REFUSED
        ):
            result = "unknown"
        details = {}
        for key, allowed in _EDIT_LABELS.items():
            value = message.get(key)
            if isinstance(value, str) and value in allowed:
                details[key] = value
        self.pending.set_result((result, details))

    def disconnect(self):
        self.last = None
        self.resumed.set()
        self.new_frame.set()
        if self.pending and not self.pending.done():
            self.pending.cancel()

    async def act(self, cmd, value, scene, guard, *, target=None, written=None, expected=None):
        if target is None:
            return await self._dispatch(cmd, value, guard)
        if not self.action_plan:
            raise ValueError("手机未启用动作计划")
        # Only the first, non-submitting navigation step can carry a point.
        # Never pass its coordinates to a future target or repeat a sent tap.
        hint = value if cmd in ("tap", "hold") else None
        if hint is not None:
            guard()
            if (self.visual_only and scene.seq == self.frame.seq
                    and not target.get("scope") and not target.get("relation")):
                log.event("plan.located", source="point", frame=scene.seq, ms=0)
                return await self._dispatch(cmd, hint, guard)
            value = None
        if not self.visual_only:
            try:
                return await self._dispatch(cmd, value, guard, target=target)
            except UnsupportedAction as exc:
                # Only an explicit pre-dispatch lookup miss permits a fallback.
                if not self.reader or not (exc.code in ("target_missing", "scope_changed", "no_window")
                                           or (hint and exc.code == "target_ambiguous")):
                    raise
                log.event("plan.fallback", reason=exc.code, source="vision")
        if not self.reader:
            raise UnsupportedAction("Mac 未启动画面定位", code="vision_error")
        point = await self.reader.locate(self, target, written, guard, hint=hint,
                                         source_seq=scene.seq if hint else None)
        if cmd in ("tap", "hold"):
            if point is None:
                raise UnsupportedAction("缺少定位目标", code="target_missing")
            value = point
        return await self._dispatch(cmd, value, guard, expected=expected if self.visual_only else None)

    async def _dispatch(self, cmd, value, guard, *, target=None, expected=None):
        guard()
        if not self.control:
            raise RuntimeError("当前为只读模式，操作手机需要重新授权")
        if self.editing or not self.online or self.frame is None:
            return False
        if self.pending:
            raise RuntimeError("请等待上一个动作完成")
        if target is not None:
            if not self.action_plan or cmd not in ("type", "replace", "tap", "hold"):
                raise ValueError("当前客户端不支持控件定位")
        elif cmd in ("tap", "hold"):
            value = self.point(*value)
        elif cmd == "swipe" and not isinstance(value, str):
            value = self.point(*value[:2]) + self.point(*value[2:4]) + [value[4]]
        self.serial += 1
        self.uncertain_action = self.serial
        self.pending = asyncio.get_running_loop().create_future()
        started = monotonic()
        seq = self.frame.seq
        try:
            extra = {} if target is None else {"target": target}
            if expected is not None:
                extra["expected"] = expected
            await self.send("execute", id=self.serial, frame=seq, cmd=cmd, value=value, **extra)
            log.event("action.sent", action=self.serial, frame=seq, cmd=cmd)
            result, details = await asyncio.wait_for(self.pending, 5)
        except asyncio.TimeoutError:
            log.event("action.timeout", action=self.serial, ms=log.elapsed(started))
            self.control = False
            raise RuntimeError("未收到手机回执，已停止自动操作") from None
        except asyncio.CancelledError:
            log.event("action.cancel", action=self.serial, ms=log.elapsed(started))
            raise
        finally:
            self.pending = None
        reason = UNAVAILABLE.get(result) or REFUSED.get(result)
        if result not in ("unknown", "interrupted"):
            self.uncertain_action = None
        writing = cmd in ("type", "replace")
        disabled_editor = ((writing or cmd == "select_all") and result == "disabled"
                           and details.get("focus") == "disabled")
        if (writing and result == "no_focus") or disabled_editor:
            reason = focus_reason(details)
        log.event(
            "action.ack",
            action=self.serial,
            cmd=cmd,
            result=result,
            reason=reason,
            ms=log.elapsed(started),
            **details,
        )
        if result == "stale":
            return False
        if result == "protected" and (target is not None or self.visual_only):
            raise messaging.Takeover(REFUSED["protected"])
        if result in UNAVAILABLE or disabled_editor:
            if self.visual_only and result == "no_focus":
                reason = "系统未提供可用的输入连接，请先聚焦普通输入框"
            raise UnsupportedAction(reason, code=result)
        if result != "ok":
            raise RuntimeError(REFUSED.get(result, "操作未获确认，已暂停本次任务"))
        return True


async def session(ws, model):
    async def emit(kind, **values):
        if kind in ("result", "status", "notice", "disconnected"):
            log.text("phone.reply", values.get("text"), kind=kind, state=values.get("state"))
        await ws.send_json(dict(kind=kind, **values))

    await emit("hello", version=1, continuous=True, parallel=True, visual_targets=vision.available())
    start = await ws.receive_json(timeout=15)
    if not isinstance(start, dict) or start.get("kind") != "start":
        raise ValueError("start")
    voice = start.get("voice") is True
    continuous = start.get("continuous") is True
    text = start.get("text", "")
    if (
        not isinstance(text, str)
        or len(text) > 500
        or not (text.strip() or voice or continuous)
    ):
        raise ValueError("empty request")
    phone = Phone(emit, start.get("control") is True)
    if phone.control and (
        start.get("visual_only") is not True
        or start.get("planner_version") != 2
        or start.get("action_plan") is not True
        or start.get("legacy_controls") is True
        or not vision.available()
    ):
        raise ValueError("自动操作需要极速版客户端和 Mac 画面识别组件")
    phone.fast_demo = phone.visual_only = phone.unified = phone.action_plan = phone.control
    if phone.control:
        phone.reader = vision.Reader()
    if isinstance(model, OpenAI):
        model.unified = phone.unified
        model.fast_demo = phone.fast_demo
    duplex = start.get("duplex") is True
    parallel = continuous and duplex
    ctl = (ParallelSession(phone, model, emit) if parallel else
           Controller(phone, model, emit, duplex=duplex))
    ctl.handset = True
    version = start.get("app_version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){2}(?:-dev)?", version):
        version = "unknown"
    log.event(
        "session.start",
        app_version=version,
        fast_demo=phone.fast_demo,
        action_plan=phone.action_plan,
        visual_only=phone.visual_only, unified=phone.unified,
        control=phone.control,
        duplex=ctl.duplex,
        voice=voice,
        continuous=continuous,
        parallel=parallel,
    )
    ctl.continuous = continuous
    if text.strip():
        log.text("input.text", text)
    live = Live(ctl)
    live.continuous = continuous
    commands = asyncio.Queue(maxsize=8)

    async def consume():
        # A superseded action may still need an ACK. Keep the socket reader unblocked.
        listening = voice
        while True:
            kind, value = await commands.get()
            if kind == "text":
                await live.typed(value)
            elif kind == "voice":
                if value and (not listening or live.task is None or live.task.done()):
                    await live.start()
                elif not value:
                    await live.close()
                listening = value
                log.event("voice.toggle", enabled=value)
                await emit("voice", enabled=value)

    worker = asyncio.create_task(consume())
    started = False
    frames = audio_chunks = 0
    connected = last_report = monotonic()
    try:
        while True:
            msg = await asyncio.wait_for(ws.receive(), 4 if started else 15)
            if msg.type == WSMsgType.BINARY:
                packet = msg.data
                if packet[:1] == b"F":
                    phone.publish(packet)
                    frames += 1
                    if not started:
                        started = True
                        log.event(
                            "stream.ready",
                            width=phone.size[0],
                            height=phone.size[1],
                            ms=log.elapsed(connected),
                        )
                        await emit("ready")
                        if voice:
                            await live.start()
                        if text.strip():
                            await live.typed(text.strip())
                elif packet[:1] == b"A" and (voice or continuous) and started:
                    live.push(packet[1:])
                    audio_chunks += 1
                else:
                    raise ValueError("unexpected packet")
            elif msg.type == WSMsgType.TEXT:
                event = msg.json()
                if not isinstance(event, dict):
                    raise ValueError("event")
                if event.get("kind") == "stop":
                    break
                if event.get("kind") == "ack":
                    phone.acknowledge(event)
                elif event.get("kind") == "still":
                    phone.heartbeat(event.get("frame"))
                elif started and parallel and event.get("kind") == "editing":
                    if type(event.get("active")) is not bool:
                        raise ValueError("message")
                    phone.edit_epoch += 1
                    phone.editing = event["active"]
                    if phone.editing:
                        phone.resumed.clear()
                    else:
                        phone.resumed.set()
                elif started and continuous and event.get("kind") == "text":
                    value = event.get("text")
                    if (
                        not isinstance(value, str)
                        or not value.strip()
                        or len(value) > 500
                    ):
                        await emit(
                            "status", state="error", text="请输入 1 至 500 个字符"
                        )
                    else:
                        log.text("input.text", value)
                        commands.put_nowait(("text", value.strip()))
                elif (
                    started
                    and continuous
                    and event.get("kind") == "voice"
                    and isinstance(event.get("enabled"), bool)
                ):
                    commands.put_nowait(("voice", event["enabled"]))
                else:
                    raise ValueError("message")
            else:
                break
            if started and not phone.online:
                log.event("stream.offline")
                break
            if monotonic() - last_report >= 15:
                last_report = monotonic()
                log.event(
                    "stream.stats",
                    frames=frames,
                    audio_chunks=audio_chunks,
                    actions=phone.serial,
                    ms=log.elapsed(connected),
                )
    finally:
        phone.disconnect()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await live.close()
        await ctl.stop()
        if phone.reader:
            await phone.reader.close()
        log.event(
            "stream.end",
            frames=frames,
            audio_chunks=audio_chunks,
            actions=phone.serial,
            ms=log.elapsed(connected),
        )


def application(token, model_factory):
    app = web.Application()
    lock = asyncio.Lock()

    async def connect(request):
        with log.scope(sid=secrets.token_hex(6)):
            try:
                return await serve(request)
            except (web.HTTPUnauthorized, web.HTTPConflict) as exc:
                log.event("session.rejected", status=exc.status)
                raise

    async def serve(request):
        auth = request.headers.get("Authorization", "").encode()
        if "Origin" in request.headers:
            raise web.HTTPUnauthorized()
        if not hmac.compare_digest(auth, ("Bearer " + token).encode()):
            raise web.HTTPUnauthorized()
        if lock.locked():
            raise web.HTTPConflict()
        async with lock:
            ws = web.WebSocketResponse(
                max_msg_size=1_500_000, heartbeat=12, compress=False
            )
            await ws.prepare(request)
            model = model_factory()
            log.event("session.open")
            try:
                await session(ws, model)
            except (
                ValueError,
                TypeError,
                ConnectionError,
                asyncio.QueueFull,
                asyncio.TimeoutError,
                OSError,
            ) as exc:
                log.event("session.error", **log.failure(exc))
                await ws.close(code=1008, message=b"session ended")
            finally:
                await model.http.close()
                await ws.close()
                log.event("session.close", code=ws.close_code)
            return ws

    app.router.add_get("/phone", connect)
    return app


def main():
    import tempfile

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--host", required=True, help="Mac LAN IPv4 address")
    cli.add_argument("--port", type=int, default=8877)
    cli.add_argument("--key-file", default=os.getenv("ANYDIVE_KEY_FILE"))
    args = cli.parse_args()
    if not vision.available():
        cli.error("请先运行 make phone-vision")
    token = secrets.token_urlsafe(24)
    try:
        models = Models.select(Models.options(), {})
        key = read_key(args.key_file)
        context, pair = configure(args.host, args.port, token)
    except ValueError as exc:
        cli.error(str(exc))
    # Keep the bearer credential out of terminal output and the repository.
    with tempfile.TemporaryDirectory(prefix="anydive-") as folder:
        path = Path(folder) / "phone.pair"
        with path.open("x", encoding="ascii") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(pair + "\n")
        print(f"AnyDive 极速模式 · {args.host}:{args.port} · Ctrl+C 停止", flush=True)
        print(f"仅供本人配对，重启后失效。配对文件 {path}", flush=True)
        web.run_app(
            application(token, lambda: OpenAI(key, models)),
            host=args.host, port=args.port, ssl_context=context,
            access_log=None, shutdown_timeout=3,
        )


if __name__ == "__main__":
    main()
