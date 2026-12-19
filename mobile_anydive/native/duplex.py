"""Overlap immutable visual requests. Only Controller can issue a device action."""

import asyncio
from dataclasses import dataclass
from time import monotonic

from . import diagnostics as log
from ..android import Frame, changed

MAX_DECISIONS = 100
DECISION_LIMIT_MESSAGE = f"已达 {MAX_DECISIONS} 次决策上限，等待新指令"


@dataclass
class Prediction:
    frame: Frame
    context: dict
    origin: str
    started: float
    task: asyncio.Task | None = None
    sent: bool = False


class Duplex:
    """One revision, at most two HTTP readers and one uncommitted prediction."""

    def __init__(self, device, model, guard, *, handset=False):
        self.handset = handset
        self.device, self.model, self.guard = device, model, guard
        self.live = set()
        self.warm = None
        self.retired = None
        self.stats = dict(
            requests=0,
            superseded=0,
            overlaps=0,
            prefetched=0,
            promoted=0,
            discarded=0,
            during_action=0,
            voice_hits=0,
        )
        self.slots = asyncio.Semaphore(2)

    async def close(self):
        tasks = list(self.live)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # gather can return before the done callbacks of already finished tasks.
        self.live.difference_update(tasks)
        self.warm = self.retired = None

    def _finished(self, task):
        self.live.discard(task)
        if not task.cancelled():
            task.exception()  # A discarded speculative request may have failed.

    def _launch(self, frame, context, origin, action=None):
        self.guard()
        if self.stats["requests"] >= MAX_DECISIONS:
            raise RuntimeError(DECISION_LIMIT_MESSAGE)
        self.stats["requests"] += 1
        number = self.stats["requests"]
        prediction = Prediction(frame, context, origin, monotonic())
        old, self.retired = self.retired, None

        def sent():
            prediction.sent = True
            if action is not None and not action.done():
                self.stats["during_action"] += 1
            if old and not old.task.done():
                if old.sent:
                    self.stats["overlaps"] += 1
                old.task.cancel()

        async def request():
            try:
                async with self.slots:
                    self.guard()
                    line = await log.decide(
                        self.model,
                        frame,
                        context,
                        number=number,
                        origin=origin,
                        on_sent=sent,
                    )
                    return line, round(1000 * (monotonic() - prediction.started))
            finally:
                if old and not old.task.done():
                    old.task.cancel()

        prediction.task = asyncio.create_task(request())
        self.live.add(prediction.task)
        prediction.task.add_done_callback(self._finished)
        return prediction

    def prefetch(self, frame, context, origin, action=None):
        if (
            self.warm
            or not self.device.online
            or self.stats["requests"] >= MAX_DECISIONS
        ):
            return
        self.stats["prefetched"] += 1
        self.warm = self._launch(frame, context, origin, action)

    def discard_warm(self):
        p, self.warm = self.warm, None
        if p:
            self.stats["discarded"] += 1
            log.event("decision.discard", origin=p.origin, frame=p.frame.seq,
                      reason="unused_prefetch")
            p.task.cancel()

    async def observe_action(self, action, before, context):
        # On a handset, a newer capture can be used even during an animation.
        while True:
            await asyncio.sleep(0.03)
            self.guard()
            frame = self.device.frame
            if (
                not self.device.online
                or not frame
                or frame.seq <= before.seq
                or not changed(before, frame)
            ):
                continue
            # Only speculative work waits here. A real ACK never waits for this timer.
            await asyncio.sleep(0.04 if context.get("prepare_message") else 0.18)
            self.guard()
            if self.device.online and (self.handset or not changed(frame, self.device.frame)):
                self.prefetch(self.device.frame, context, "action", action)
                return

    async def decide(self, frame, context):
        self.guard()
        p, self.warm = self.warm, None
        if p:
            # Match the goal, history and feedback against the actual receipt.
            # A fresh handset capture alone does not invalidate the prediction.
            if (
                not self.device.online
                or (not self.handset and changed(p.frame, frame))
                or any(
                    p.context.get(k) != v
                    for k, v in context.items()
                    if k != "past_frames"
                )
                or p.task.cancelled()
                or (p.task.done() and p.task.exception())
            ):
                self.stats["discarded"] += 1
                log.event(
                    "decision.discard",
                    origin=p.origin,
                    frame=p.frame.seq,
                    reason="unused_prefetch",
                )
                p.task.cancel()
                p = None
        if not p:
            p = self._launch(frame, context, "plan")

        if self.handset:
            # Unrelated capture updates must not cancel or restart a mobile plan.
            await p.task
        while not p.task.done():
            await asyncio.wait({p.task}, timeout=0.08)
            self.guard()
            current = self.device.frame
            if not self.device.online or not current or (
                current is not p.frame and changed(p.frame, current)
            ):
                # Detach immediately. Let the next request upload before
                # cancelling this reader. No stale result can reach dispatch.
                self.stats["superseded"] += 1
                log.event(
                    "decision.discard",
                    origin=p.origin,
                    frame=p.frame.seq,
                    reason="screen_changed",
                )
                if not p.sent or p.task.done():
                    p.task.cancel()
                else:
                    self.retired = p
                return None
        self.guard()
        line, ms = p.task.result()
        if p.origin != "plan":
            self.stats["promoted"] += 1
            log.event("decision.promote", origin=p.origin, frame=p.frame.seq, ms=ms)
            if p.origin == "voice":
                self.stats["voice_hits"] += 1
        return p.frame, line, ms
