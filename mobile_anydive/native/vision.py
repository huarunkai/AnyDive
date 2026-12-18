"""Resolve semantic targets on the Mac using only the existing shared frames."""
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import struct
from time import monotonic
import unicodedata

from . import diagnostics as log
from .plans import UnsupportedAction

HELPER = Path(__file__).resolve().parent / ".build/anydive-vision"


def available():
    return HELPER.is_file() and os.access(HELPER, os.X_OK)


def key(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


@dataclass(frozen=True)
class Word:
    text: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self):
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2


def related(word, anchor, relation):
    x, y = word.center
    row = word.bottom > anchor.top and word.top < anchor.bottom
    col = word.right > anchor.left and word.left < anchor.right
    return {
        "right_of_editor": row and x > anchor.right,
        "left_of_editor": row and x < anchor.left,
        "above_editor": col and y < anchor.top,
        "below_editor": col and y > anchor.bottom,
    }.get(relation, False)


def _near_caption(word, name, hint):
    """Relocate a moving thumbnail with a point and one noisy OCR character."""
    x, y = hint
    margin = max(word.right - word.left, 3 * (word.bottom - word.top))
    if not (word.left - margin <= x <= word.right + margin and
            word.top - margin <= y <= word.bottom + margin):
        return False
    text = key(word.text)
    # A separate leading glyph can be a misread app icon.
    if len(text) == len(name) + 1 and len(word.text.split(maxsplit=1)[0]) == 1:
        text = text[1:]
    if len(text) != len(name):
        return False
    differences = [(a, b) for a, b in zip(name, text) if a != b]
    return len(differences) <= 1 and not any(a.isdigit() or b.isdigit() for a, b in differences)


def match(words, target, written=None, *, hint=None, current=False):
    def find(label):
        name = key(label)
        return [w for w in words if key(w.text) == name]

    if target.get("scope") and not find(target["scope"]):
        raise UnsupportedAction("画面中未找到指定页面标识", code="scope_changed")
    if target.get("focus_label") and len(find(target["focus_label"])) != 1:
        raise UnsupportedAction("画面中未能唯一定位输入框", code="no_focus")
    if "label" not in target:
        return None
    matches = find(target["label"])
    if not matches and not (target.get("same_window") or target.get("relation") or written):
        # Vision sometimes groups a leading play glyph and its caption in
        # one box. Keep scopes, edits and dependent submissions exact.
        name = key(target["label"])
        matches = [w for w in words if name and key(w.text).lstrip("◎◉●○▶▷►▻⏵") == name]
    if target.get("relation"):
        body = key(written or "")
        # OCR can split a multi-line editor into several runs.
        anchors = [w for w in words if body and key(w.text) and key(w.text) in body]
        matches = [w for w in matches if any(
            a != w and related(w, a, target["relation"]) for a in anchors)]
    if hint is not None and not target.get("relation"):
        if len(matches) > 1:
            x, y = hint
            located = [w for w in matches if w.left <= x <= w.right and w.top <= y <= w.bottom]
            if len(located) == 1:
                return located[0].center
        if not matches and current:
            return hint
        if not matches and not (written or target.get("same_window")):
            name = key(target["label"])
            if len(name) >= 6:
                matches = [w for w in words if _near_caption(w, name, hint)]
    if not matches:
        raise UnsupportedAction("画面中尚未找到目标控件", code="target_missing")
    if len(matches) != 1:
        raise UnsupportedAction("画面中存在多个同名目标", code="target_ambiguous")
    return matches[0].center


class Reader:
    """One private worker per sharing session. Never store OCR results on disk."""
    def __init__(self):
        self.process = self.seq = None
        self.words = []

    async def close(self):
        p, self.process = self.process, None
        self.seq, self.words = None, []
        if p:
            if p.returncode is None:
                try:
                    p.kill()
                except ProcessLookupError:
                    pass
            await p.wait()

    async def read(self, frame):
        if self.seq == frame.seq:
            return self.words
        try:
            async with asyncio.timeout(3):
                if self.process is None:
                    self.process = await asyncio.create_subprocess_exec(
                        str(HELPER), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL, limit=512 * 1024)
                p = self.process
                p.stdin.write(struct.pack(">I", len(frame.jpeg)) + frame.jpeg)
                await p.stdin.drain()
                data = json.loads(await p.stdout.readline())
                if not isinstance(data, list):
                    raise ValueError()
                w, h = frame.image.size
                self.words = [Word(text, round(l*w), round(t*h), round(r*w), round(b*h))
                              for text, l, t, r, b, confidence in data if confidence > 0]
                self.seq = frame.seq
                return self.words
        except asyncio.CancelledError:
            await self.close()
            raise
        except (OSError, ValueError, TypeError) as exc:
            await self.close()
            raise UnsupportedAction("Mac 本地画面识别不可用", code="vision_error") from exc

    async def locate(self, device, target, written, guard, *, hint=None, source_seq=None):
        if not any(k in target for k in ("scope", "focus_label", "label")):
            return None
        start = monotonic()
        while True:
            guard()
            frame = device.frame
            words = await self.read(frame)
            guard()
            try:
                point = match(words, target, written, hint=hint, current=device.frame.seq == source_seq)
            except UnsupportedAction as exc:
                left = 1.2 - (monotonic() - start)
                if left <= 0 or exc.code == "target_ambiguous":
                    raise
                try:
                    async with asyncio.timeout(left):
                        await device.wait_for_change(frame, monitor=False)
                except TimeoutError:
                    raise exc from None
                continue
            log.event("plan.located", frame=frame.seq, ms=log.elapsed(start), source="vision")
            return point
