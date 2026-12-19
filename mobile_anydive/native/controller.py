"""Bind mobile actions to task revisions and dispatch each gesture once."""

import asyncio
from collections import deque
import re
from time import monotonic
from . import diagnostics as log
from . import messaging, plans, watch
from .plans import UnsupportedAction
from ..android import changed, W, H
from .duplex import DECISION_LIMIT_MESSAGE, MAX_DECISIONS, Duplex

MAX_ACTIONS = 50

def is_stop(text):
    return text.strip().rstrip("。！!").lower() in (
        "停止", "停", "暂停", "停下", "停止监控", "取消监控", "结束监控",
        "不用监控了", "取消发送", "stop", "cancel", "取消", "全部停止", "全部取消",
    )


def plan_context(text, previous, history, feedback, message, evidence=None, *, targets=False):
    context = dict(previous_requests=previous, current_request=text,
                   recent_actions=list(history)[-8:], feedback=feedback)
    if message:
        context.update(prepare_message=True, send_mode=messaging.mode(text))
        if not evidence and messaging.SEND_VISIBLE.fullmatch(text):
            context["send_visible_draft"] = True
        if evidence:
            context["watch_evidence"] = evidence
    if targets and (not message or (context["send_mode"] == "automatic"
                                   and not context.get("send_visible_draft"))):
        context["action_plan"] = True
    return context


def repeated_press(previous, cmd, arg, size):
    """Allow for small coordinate jitter on a visually unchanged target."""
    if previous is None or cmd not in ("tap", "hold"):
        return False
    before, point = parse(previous, size=size)
    return (
        before in ("tap", "hold")
        and sum((a - b) ** 2 for a, b in zip(point, arg)) <= 18**2
    )


def parse(line, *, manual=False, size=(W, H)):
    if not isinstance(line, str) or len(line) > 200 or not line.isprintable():
        raise ValueError("指令必须为单行")
    cmd, _, arg = line.partition(" ")
    if cmd in ("ask", "done") and arg and not manual:
        return cmd, arg
    if (
        cmd in ("back", "home", "recents", "enter", "backspace", "select_all")
        and not arg
    ):
        return cmd, None
    if cmd == "wait" and not arg and not manual:
        return cmd, None
    if cmd == "swipe" and arg in ("up", "down", "left", "right"):
        return cmd, arg
    if (
        cmd == "type"
        and 0 < len(arg) <= 160
        and all(not c.isascii() or c.isalnum() or c in " .,!_?@:/#=+&-" for c in arg)
        and not manual
    ):
        return cmd, arg
    if cmd in ("tap", "hold", "swipe") and re.fullmatch(
        r"[0-9]{1,4}( [0-9]{1,4})+", arg
    ):
        v = tuple(map(int, arg.split()))
        if cmd == "swipe" and (len(v) != 5 or not 80 <= v[4] <= 1500):
            raise ValueError("滑动参数无效")
        if cmd != "swipe" and len(v) != 2:
            raise ValueError("点击参数无效")
        for x, y in zip(v[::2], v[1::2]):
            if x >= size[0] or y >= size[1]:
                raise ValueError("坐标越界")
        return cmd, v
    raise ValueError("无法安全执行此动作")


class Controller:
    def __init__(self, device, model, emit, *, duplex=False):
        self.device, self.model, self.emit = device, model, emit
        self.duplex = duplex
        self.continuous = False
        self.watching = False
        self.monitor = None
        self.handset = getattr(device, "handset", False)
        self.draft = None
        self.pending = None
        self.active = None
        self.rev = 0
        self.job = None
        self.history = deque(maxlen=8)
        self.requests = deque(maxlen=3)
        self.parallel = False
        self.on_scene = None
        self.outcome = "unknown"
        self.latest_evidence = None
        self.evidence_seq = 0
        self.proposal = None
        self.reply_started = False
        self.following = asyncio.Event()

    def guard(self, rev):
        if rev != self.rev:
            raise asyncio.CancelledError

    async def stop(self):
        self.monitor = None
        self.rev += 1
        job, self.job = self.job, None
        pending, self.pending = self.pending, None
        active, self.active = self.active, None
        if job:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        for planner in (pending, active):
            if planner:
                await planner.close()

    def planner(self):
        rev = self.rev
        return Duplex(self.device, self.model, lambda: self.guard(rev), handset=self.handset)

    async def discard_preview(self):
        pending, self.pending = self.pending, None
        if pending:
            await pending.close()

    def preview_voice(self, text):
        # At most one speculative read per utterance. Only a subsequent
        # completed TASK starts run().
        if (
            not self.duplex
            or (self.continuous and (watch.requested(text) or messaging.MESSAGE.search(text)))
            or self.job is not None
            or self.pending
            or not self.device.online
            or not self.device.frame
            or not 0 < len(text) <= 500
        ):
            return
        self.pending = self.planner()
        context = dict(
            previous_requests=list(self.requests),
            current_request=text,
            recent_actions=list(self.history),
            feedback="",
        )
        if getattr(self.device, "action_plan", False) and not messaging.MESSAGE.search(text):
            context["action_plan"] = True
        with log.scope(task=self.rev):
            self.pending.prefetch(self.device.frame, context, "voice")

    async def start(self, text, voice=False):
        if self.watching and self.monitor and self.monitor.text == text:
            self.monitor.refresh.set()
            log.event("watch.refresh")
            return
        interrupted = self.job and not self.job.done()
        suspended = self.monitor if interrupted else None
        confirm = self.continuous and text.strip().rstrip("。！!") == messaging.CONFIRM
        draft, self.draft = self.draft, None
        if (voice and self.pending and not confirm and not watch.requested(text)
                and not (self.continuous and messaging.MESSAGE.search(text))):
            planner, self.pending = self.pending, None
        else:
            await self.stop()
            planner = self.planner() if self.duplex else None
        if suspended and not watch.requested(text):
            self.monitor = suspended
        elif interrupted:
            await self.emit("notice", text="已中断上一条指令")
        self.active = planner
        with log.scope(task=self.rev):
            self.job = asyncio.create_task(self.run(
                self.rev, text, voice, planner, confirm=confirm, draft=draft
            ))

    async def manual(self, line):
        await self.stop()
        cmd, arg = parse(line, manual=True)
        if not self.device.online:
            return
        rev = self.rev
        await self.device.act(cmd, arg, None, lambda: self.guard(rev))
        self.history.append("User: " + line)
        await self.emit("status", state="ready", text="已手动接管")

    async def run(self, rev, text, voice, planner, *, confirm=False, draft=None, trigger=None):
        start = monotonic()
        log.event("task.start", source="voice" if voice else "text", duplex=self.duplex)
        log.text("task.input", text, source="voice" if voice else "text")
        self.actions = 0
        try:
            if is_stop(text):
                self.monitor = None
                await self.emit("status", state="stop", text="已停止")
                log.event("task.stop", ms=log.elapsed(start))
                return
            if not 0 < len(text) <= 500:
                raise ValueError("请输入 1 至 500 个字符")
            if (self.handset or self.continuous) and (reason := messaging.protected_reason(text)):
                await self.emit("result", state="ask", text=f"涉及{reason}，请本人处理",
                                ms=log.elapsed(start), total=log.elapsed(start))
                log.event("task.result", result="ask", actions=0, ms=log.elapsed(start))
                return
            if self.continuous and not trigger and watch.requested(text):
                self.monitor = watch.Monitor(text)
            if not confirm:
                await self.emit("user", text="正在处理新消息" if trigger else text, voice=voice)
            previous = list(self.requests)
            self.requests.append(text)
            observing = self.monitor is not None and self.monitor.text == text
            while True:
                self.guard(rev)
                evidence = trigger
                if observing:
                    text = self.monitor.text
                    self.watching = True
                    try:
                        evidence = await watch.observe(
                            self, rev, self.monitor, self.device.control and bool(messaging.MESSAGE.search(text))
                            and messaging.mode(text) != "unsent"
                        )
                    finally:
                        self.watching = False
                    if evidence is None:
                        return
                    self.guard(rev)
                    # Returning from a different command must not transfer its
                    # goals, recipients or contact details to a new reply.
                    previous = []
                    await self.emit("user", text="正在处理新消息", voice=False)
                began = monotonic()
                try:
                    if confirm:
                        summary = await messaging.confirm(self, rev, draft, voice)
                        self.actions += 1
                        outcome = "pressed"
                        confirm = False
                    else:
                        # A message cycle has its own budget and does not use
                        # speculative reads from the previous trigger.
                        outcome, summary = await self._execute(
                            rev, text, previous, None if observing else planner, evidence
                        )
                except messaging.Takeover as exc:
                    outcome, summary = "ask", str(exc)
                except messaging.SendSkipped as exc:
                    log.event("message.skipped")
                    outcome, summary = "skip", str(exc)
                except (TimeoutError, ConnectionError) as exc:
                    if not (observing or trigger) or not self.device.online or not self.device.control:
                        raise
                    log.event("watch.skipped", **log.failure(exc))
                    outcome, summary = "skip", "本次请求中断，不重发，继续监控"
                self.guard(rev)
                self.outcome = outcome
                self.reply_started = True
                if observing and evidence:
                    self.monitor.finish(evidence, outcome)
                resume = (self.monitor is not None and outcome != "ask"
                          and not (observing and watch.ONCE.search(text)))
                log.event("watch.cycle" if resume or trigger else "task.result",
                          result=outcome, actions=self.actions, ms=log.elapsed(start))
                await self.emit("result", state="done" if outcome == "pressed" else outcome,
                                text=summary, ms=log.elapsed(began), total=log.elapsed(start))
                if not resume:
                    return
                observing = True
        except asyncio.CancelledError:
            log.event("task.cancel", ms=log.elapsed(start), actions=self.actions)
            raise
        except Exception as exc:
            if rev == self.rev:
                if log.enabled():
                    log.event("task.error", step=self.actions + 1, ms=log.elapsed(start),
                              **log.failure(exc))
                else:
                    print("task error", type(exc).__name__, flush=True)
                if isinstance(exc, (ValueError, RuntimeError)):
                    reason = str(exc)
                elif isinstance(exc, TimeoutError):
                    reason = "模型或设备响应超时"
                elif isinstance(exc, ConnectionError):
                    reason = "设备或模型连接中断"
                else:
                    reason = "任务执行异常，请查看本机日志"
                await self.emit("status", state="error", text=reason[:160])
        finally:
            if rev == self.rev:
                self.reply_started = True
                self.monitor = None
            if planner:
                await planner.close()
                if self.active is planner:
                    self.active = None

    async def _execute(self, rev, text, previous, planner, evidence):
        """One user goal or a single triggered event. No action is replayed."""
        native = self.handset or self.continuous
        progress = []
        while True:
            self.guard(rev)
            initial = self.device.frame
            before = self.actions
            try:
                return await self._segment(rev, text, previous, planner, evidence)
            except RuntimeError as exc:
                if not native or str(exc) != DECISION_LIMIT_MESSAGE:
                    raise
            if planner:
                await planner.close()
                planner = None
            current = await self.device.stable()
            if self.actions == before:
                return "skip", "没有观察到新进展，已停止重复尝试"
            answer = await log.decide(
                self.model, current,
                dict(checkpoint=True, current_request=text, recent_actions=list(self.history),
                     past_frames=[initial], previous_progress=progress[-4:]),
                number=len(progress) + 1, origin="checkpoint",
            )
            self.guard(rev)
            cmd, _, reason = answer.partition(" ")
            if cmd in ("ask", "done", "skip") and reason:
                return cmd, reason[:160]
            if cmd != "continue" or not reason or reason in progress:
                return "skip", "未确认后续步骤，已停止重复尝试"
            progress.append(reason)
            log.event("task.continue", actions=self.actions)

    async def _await_change(self, frame):
        """Sleep without polling the model. A queued task must not wait behind an idle one."""
        if self.following.is_set():
            return False
        log.event("decision.idle", frame=frame.seq)
        await self.emit("status", state="think", text="等待画面变化或新指令")
        change = asyncio.create_task(self.device.wait_for_change(frame))
        following = asyncio.create_task(self.following.wait())
        try:
            await asyncio.wait((change, following), return_when=asyncio.FIRST_COMPLETED)
            if self.following.is_set():
                return False
            change.result()
            return True
        finally:
            change.cancel()
            following.cancel()
            await asyncio.gather(change, following, return_exceptions=True)

    async def _segment(self, rev, text, previous, planner, evidence):
        step = 1
        native = self.handset or self.continuous
        message = native and bool(messaging.MESSAGE.search(text))
        demo = getattr(self.device, "fast_demo", False) and not message and not evidence
        send_mode = messaging.mode(text) if message else None
        repairs = 0
        format_errors = 0
        action_history = [] if evidence else list(self.history)
        feedback = ""
        last_failed = None
        unchanged_frame = None
        unavailable = {}
        # Only a confirmed pre-dispatch failure permits a new focus tap and one retry.
        focus_next = None
        consecutive_changes = 0
        prompted_for_draft = False
        last_read = None
        targets = getattr(self.device, "action_plan", False)
        target_error = None
        # Replanning during a transition should not consume an action.
        # Bound both the total paid decisions and the number of gestures.
        for attempt in range(1, MAX_DECISIONS + 1):
            self.guard(rev)
            await self.emit("status", state="think", text="正在观察屏幕", step=step)
            observing = monotonic()
            frame = await self.device.stable()
            # A -> B -> A is a real transition. An identical image with a
            # new sequence number, or a heartbeat alone, is not.
            if (self.handset and last_read and (last_read is frame or not changed(last_read, frame))
                    and not any(last_read.seq < f.seq < frame.seq and changed(last_read, f)
                                for f in self.device.recent)):
                if prompted_for_draft:
                    return "skip", "没有找到可直接发送的草稿，未发送"
                if feedback:
                    if unavailable:
                        raise RuntimeError(next(reversed(unavailable.values())))
                    if focus_next:
                        return "skip", "手机未提供可编辑焦点，画面未变化，本次未写入"
                    if format_errors:
                        return "skip", "动作格式无效，画面未变化，本次未执行"
                    if target_error:
                        return "skip", f"{target_error}，画面未变化，已停止本次操作"
                    return "skip", "画面未变化，本次未继续操作，可重新发出指令"
                if not await self._await_change(last_read):
                    return "skip", "画面未变化，继续处理下一条指令"
                observing = monotonic()
                frame = await self.device.stable()
            target_error = None
            edit_epoch = getattr(self.device, "edit_epoch", 0)
            log.event(
                "screen.sample",
                frame=frame.seq,
                step=step,
                ms=log.elapsed(observing),
            )
            # Slow launches can outlast the post-action wait. Check the new
            # observation before treating an earlier lack of change as final.
            if unchanged_frame is not None and changed(unchanged_frame, frame):
                last_failed = unchanged_frame = None
                feedback = "A delayed screen transition occurred. Verify the visible result."
            past = next(
                (
                    f
                    for f in reversed(self.device.recent)
                    if f.seq < frame.seq
                    and frame.when - f.when < 2.5
                    and (self.handset or changed(f, frame))
                ),
                None,
            )
            evidence = self.latest_evidence or evidence
            context = plan_context(text, previous, action_history, feedback, message, evidence,
                                   targets=targets)
            # For replies the trigger already identifies the incoming message.
            # Do not send a second, often half-open chat or keyboard animation
            # as context for the current recipient, editor or navigation target.
            context["past_frames"] = [past] if past and not (message and self.parallel) else []
            if self.on_scene:
                self.on_scene()
            proposal, self.proposal = self.proposal, None
            if (proposal and context.get("action_plan") and evidence
                    and proposal.sample.valid(self.device)
                    and proposal.sample.scene.seq >= self.evidence_seq):
                frame, line, ms = proposal.sample.scene, proposal.line, proposal.ms
                log.event("decision.promote", origin="watch", frame=frame.seq, ms=ms)
            elif planner:
                answer = await planner.decide(frame, context)
                await self.emit("duplex", **planner.stats)
                if answer is None:
                    feedback = "The screen changed. Re-evaluate."
                    consecutive_changes += 1
                    # Repeated animation frames should not consume the
                    # entire budget at the cost of a short transition.
                    if consecutive_changes > 1:
                        await asyncio.sleep(min(0.25 * consecutive_changes, 1))
                    continue
                consecutive_changes = 0
                frame, line, ms = answer
            else:
                t = monotonic()
                line = await log.decide(
                    self.model, frame, context, number=attempt, origin="plan"
                )
                ms = round(1000 * (monotonic() - t))
            self.guard(rev)
            if self.latest_evidence and self.latest_evidence != evidence:
                # Results can arrive out of order. A later observation only
                # supersedes this plan if the captured event postdates its input.
                if (0 < self.evidence_seq <= frame.seq and evidence and watch.sender(evidence)
                        and watch.sender(evidence) == watch.sender(self.latest_evidence)
                        and isinstance(line, str) and line.startswith("plan ")):
                    log.event("decision.covered", frame=frame.seq, latest=self.evidence_seq)
                    evidence = self.latest_evidence
                    self.proposal = None
                else:
                    log.event("decision.discard", frame=frame.seq, reason="new_message")
                    continue
            last_read = frame
            if self.parallel and (self.device.editing or self.device.edit_epoch != edit_epoch):
                feedback = "The user edited the command bar. Inspect the current screen again."
                continue
            try:
                if not isinstance(line, str) or not line.isprintable():
                    raise ValueError("指令必须为单行")
                unified = context.get("action_plan") and getattr(self.device, "unified", False)
                if context.get("action_plan") and line.startswith("plan "):
                    cmd, arg = plans.decode(line, frame.image.size, demo=demo) if unified else ("plan", plans.parse(line))
                    if cmd == "plan":
                        messaging.authorize_plan(arg, message)
                elif unified and not (line == "wait" or line.startswith(("ask ", "skip ", "done "))):
                    raise ValueError("请使用单行 plan 数组")
                elif message and line.startswith("draft "):
                    cmd, arg = "draft", messaging.Draft.parse(line, frame.image.size, text)
                elif native and line.startswith("skip "):
                    cmd, arg = "skip", line[5:165]
                else:
                    cmd, arg = parse(line, size=frame.image.size)
            except ValueError as exc:
                # Count only parse failures. Never salvage an action prefix.
                format_errors += 1
                log.event("decision.invalid", frame=frame.seq, attempt=format_errors, **log.failure(exc))
                if format_errors > 2:
                    if native:
                        return "skip", "连续三次动作格式无效，已跳过本次操作"
                    raise
                feedback = (
                    f"Invalid action format ({exc}). No action was dispatched. "
                    "Re-evaluate the latest image and return exactly one action. "
                    "For a tap use only tap X Y with two integer pixels. "
                    "Never append wait or another action. If the banner disappeared, "
                    "locate the app from the current screen."
                )
                if context.get("action_plan") and getattr(self.device, "unified", False):
                    feedback = "Invalid action. No step ran. Return one plan JSON array or wait/ask/skip/done."
                await self.emit("notice", text="动作格式有误，正在重新判断")
                continue
            format_errors = 0
            current = self.device.frame
            if not self.device.online or current is None:
                raise RuntimeError("手机画面已中断")
            if not self.handset and changed(frame, current):
                log.event("decision.discard", frame=frame.seq, reason="screen_changed")
                feedback = "The screen changed. Re-evaluate."
                await self.emit("notice", text="画面已更新，重新判断")
                continue
            log.event("decision.use", frame=frame.seq,
                      cmd=cmd, step=step, ms=ms)
            if context.get("send_visible_draft") and cmd not in ("draft", "skip", "ask"):
                # No typing or navigation for "发出去". A stale wait must not
                # occupy the phone indefinitely or postpone the next request.
                if prompted_for_draft:
                    return "skip", "没有找到可直接发送的草稿，未发送"
                prompted_for_draft = True
                feedback = ("The owner asked to send the existing draft. If visible use "
                            "draft X Y VISIBLE_TARGET|EXACT_DRAFT now. Otherwise skip.")
                continue
            if message and cmd == "enter":
                if repairs < 1:
                    repairs += 1
                    feedback = "Enter is unavailable. Use the draft protocol or a visible navigation control."
                    continue
                return "skip", "已拦截可能直接发送消息的回车"
            if message and cmd == "type" and messaging.SENSITIVE.search(arg):
                raise messaging.Takeover("涉及登录凭据，请本人处理")
            if focus_next and cmd not in (focus_next, "ask", "skip", "wait", "plan"):
                return "skip", "未取得输入焦点，本次未写入"
            if cmd == "draft":
                if getattr(self.device, "failed_edit", False) and not context.get("send_visible_draft"):
                    return "skip", "上次写入未确认，未提交旧草稿"
                self.reply_started = True
                if not self.device.control:
                    raise RuntimeError("当前为只读模式，操作手机需要重新授权")
                if send_mode == "unsent":
                    return "done", "已保留草稿，未发送"
                if send_mode == "preview":
                    self.draft = arg
                    log.event("message.draft")
                    return "ask", f"发给「{arg.target}」：{arg.body}。90 秒内说或输入“确认发送”。"
                if step > MAX_ACTIONS:
                    raise RuntimeError(DECISION_LIMIT_MESSAGE)
                summary = await messaging.press_send(self, rev, arg)
                self.actions += 1
                return "pressed", summary
            if cmd in ("done", "ask", "skip"):
                if cmd == "done" and unavailable:
                    raise RuntimeError(next(reversed(unavailable.values())))
                if cmd == "done" and last_failed:
                    raise RuntimeError("画面没有变化，无法确认结果")
                if (message and cmd == "ask" and send_mode == "automatic"
                        and re.search(r"回复什么|回复哪|回复的内容|如何回复|怎么回|具体内容|确认发送", arg)):
                    if repairs:
                        return "skip", "无法形成合适的回复，已跳过"
                    feedback = "Compose the ordinary reply yourself. Do not ask for wording. Skip if uncertain."
                    repairs += 1
                    continue
                return cmd, arg
            if cmd == "wait":
                if not self.handset:
                    await asyncio.sleep(0.55)
                continue
            if repeated_press(last_failed, cmd, arg, frame.image.size):
                # No second press while a slow app may still be opening.
                later = await self.device.stable(frame)
                self.guard(rev)
                if changed(frame, later):
                    last_failed = unchanged_frame = None
                    feedback = "The screen changed after a delay. Re-evaluate."
                    continue
                if native:
                    if repairs >= 2:
                        return "skip", "未找到有效控件，已跳过重复点击"
                    repairs += 1
                    feedback = "Repeated tap blocked. Try a different control, route or gesture, or report failure."
                    continue
                raise RuntimeError(
                    "目标区域仍未响应，已拦截重复点击。请确认画面后继续"
                )
            if line == last_failed:
                if native:
                    if repairs >= 2:
                        return "skip", "动作没有生效，已停止重复操作"
                    repairs += 1
                    feedback = "No effect, this action was not repeated. Try a different visible route."
                    continue
                raise RuntimeError("界面没有响应，已拦截重复操作")
            if line in unavailable:
                if self.continuous:
                    if repairs >= 2:
                        return "skip", unavailable[line]
                    repairs += 1
                    feedback = "That control is unavailable. Choose another route."
                    continue
                raise RuntimeError(unavailable[line])
            if step + (len(arg) - 1 if cmd == "plan" else 0) > MAX_ACTIONS:
                if native:
                    raise RuntimeError(DECISION_LIMIT_MESSAGE)
                raise RuntimeError(f"已达 {MAX_ACTIONS} 个动作上限，等待新指令")
            self.guard(rev)
            # The next observation is measured from dispatch, not model input.
            # A handset plan is still valid if more captures arrived during inference.
            if self.handset:
                frame = current
            if message and cmd == "type":
                self.reply_started = True
            if cmd == "plan":
                if focus_next and not (arg[0].action == focus_next or focus_next == "type" and arg[0].text):
                    return "skip", "未取得输入焦点，本次未写入"
                if message and any(step.text for step in arg):
                    self.reply_started = True
                before = self.actions
                outcome, feedback = await plans.execute(
                    self, rev, arg, edit_epoch, evidence, action_history, step, ms,
                    source=last_read, spare=step + len(arg) <= MAX_ACTIONS, demo=demo)
                if outcome:
                    if outcome == "pressed" and message:
                        log.event("message.pressed", confirmed=False)
                    return outcome, feedback
                if self.actions > before:
                    unavailable.clear()
                step += self.actions - before
                focus_next = None
                if isinstance(feedback, UnsupportedAction):
                    targets = getattr(self.device, "unified", False)
                    target_error = feedback
                    feedback = (f"Step {step} not dispatched ({target_error.code}). Discard the remaining "
                                "steps. Do not repeat completed steps or retype existing text. ")
                    if targets:
                        feedback += ("Use a point inside the intended visible control for ordinary "
                                     "navigation. Do not reuse the failed label or submit by point.")
                    await self.emit("notice", text=f"{target_error}，已取消后续步骤")
                # Sample once after the sequence, never between its steps.
                await self.device.stable(frame)
                continue
            action = asyncio.create_task(
                self.device.act(cmd, arg, frame, lambda: self.guard(rev))
            )
            watcher = None
            if planner and (not message or self.parallel) and not focus_next:
                predicted = plan_context(text, previous, [*action_history, line], "", message, evidence,
                                         targets=targets)
                watcher = asyncio.create_task(
                    planner.observe_action(action, frame, predicted)
                )
            try:
                issued = await asyncio.shield(action)
                if not issued:
                    log.event("action.skipped", step=step, cmd=cmd, reason="stale")
                    feedback = "Preflight screen changed. Replan."
                    continue
                self.guard(rev)
                unavailable.clear()
                if focus_next:
                    focus_next = "type" if cmd == "tap" else None
                if cmd in ("type", "replace") and self.handset:
                    self.device.failed_edit = False
                self.history.append(line)
                action_history.append(line)
                self.actions += 1
                await self.emit("action", cmd=cmd, value=arg, ms=ms, step=step)
                step += 1
                observing = monotonic()
                after = await self.device.stable(frame)
            except UnsupportedAction as exc:
                if cmd in ("type", "replace") and exc.code == "disabled":
                    return "skip", f"本次未写入。{exc}"
                if message and cmd in ("type", "replace") and exc.code == "no_focus":
                    if focus_next:
                        return "skip", f"本次未写入。{exc}"
                    focus_next = "tap"
                    feedback = (
                        "No text was inserted. Tap the visible message editor once to refocus "
                        "even if the keyboard is visible. Skip if unsure. Do not tap Send."
                    )
                    await self.emit("notice", text="正在重新定位输入框")
                    continue
                if len(unavailable) >= 2:
                    if self.continuous:
                        return "skip", str(exc)
                    raise RuntimeError(str(exc)) from None
                unavailable[line] = str(exc)
                feedback = (
                    f"Not executed: {line}. {exc} Choose a different visible control or "
                    "action. Do not repeat or claim completion. Ask if no alternative."
                )
                await self.emit("notice", text="当前控件不支持，正在找其他操作方式")
                continue
            except asyncio.CancelledError:
                await asyncio.gather(action, return_exceptions=True)
                raise
            finally:
                if watcher:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
            observed = after.seq != frame.seq if self.handset else changed(frame, after)
            log.event("action.effect", step=step - 1, frame=after.seq,
                      changed=observed, ms=log.elapsed(observing))
            last_failed = None if self.handset or observed else line
            unchanged_frame = frame if last_failed else None
            feedback = "No observed effect. Do not repeat." if last_failed else ""
            if focus_next == "type":
                feedback = (
                    "The refocus tap was dispatched. No text was inserted yet. "
                    "If the intended editor is active, type once now. Otherwise skip."
                )
        raise RuntimeError(DECISION_LIMIT_MESSAGE)
