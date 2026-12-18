"""No network, installed OCR engine, user screenshots or live phone required."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from . import plans, vision
from .controller import Controller, UnsupportedAction
from .phone import Phone
from .test_phone import frame, submission
from .test_plans import plan

TITLE = vision.Word("测试", 610, 55, 690, 86)
SEND = vision.Word("发送", 802, 512, 850, 542)
EDITOR = vision.Word("你好", 485, 500, 690, 534)


def with_editor(cmd="type"):
    return plan(dict(action=cmd, text="你好", focus=[595, 918], scope="测试"),
                dict(action="tap", scope="测试", label="发送", submit=True))


class ScreenRules(unittest.TestCase):
    def test_local_swipe_bounds_duration_and_legacy_direction(self):
        move = {"action": "swipe", "from": [584, 645], "to": [270, 645], "duration_ms": 260}
        size = (864, 966)
        self.assertEqual(plans.decode(plan(move), size), ("swipe", (584, 645, 270, 645, 260)))
        self.assertEqual(plans.decode(plan(dict(action="swipe", direction="left")), size),
                         ("swipe", "left"))
        for override in ({"from": [864, 2]}, {"to": [-1, 3]}, {"to": [3, 966]},
                         {"from": [True, 3]}, {"to": [1.5, 3]}, {"from": [270, 645]},
                         {"duration_ms": 79}, {"duration_ms": 1501}, {"duration_ms": 110.5},
                         {"direction": "left"}, {"submit": True}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                plans.decode(plan({**move, **override}), size)
        with self.assertRaises(ValueError):
            plans.decode(plan(move, move), size)

    def test_named_point_must_be_current_and_never_submit(self):
        tap = dict(action="tap", label="列表", point=[55, 20])
        later = dict(action="hold", label="预览", scope="列表")
        self.assertEqual(plans.decode(plan(tap, later), (100, 100))[1][0].point, (55, 20))
        for bad in (plan(tap, dict(later, point=[80, 80])), plan(dict(tap, submit=True)),
                    plan(dict(tap, point=[55, 100])), plan(dict(action="type", text="abc", point=[2, 4]))):
            with self.assertRaises(ValueError):
                plans.decode(bad, (100, 100))
        with self.assertRaises(ValueError):
            plans.parse(plan(tap))

    def test_ocr_glyph_and_duplicate_label_handling(self):
        decorated = vision.Word("◎ 播放全部", 14, 158, 130, 186)
        second = vision.Word("播放全部", 48, 730, 178, 768)
        target = dict(label="播放全部")
        self.assertEqual(vision.match([decorated], target), decorated.center)
        self.assertEqual(vision.match([decorated, second], target), second.center)
        same = vision.Word("播放全部", 14, 158, 130, 186)
        self.assertEqual(vision.match([same, second], target, hint=(75, 750)), second.center)
        for words, match_target, hint in (([same, second], target, (200, 200)),
                                          ([decorated], dict(label="播放"), None),
                                          ([decorated], dict(target, scope="门徒"), (40, 160)),
                                          ([decorated], dict(target, same_window=True), None),
                                          ([], target, (40, 160))):
            with self.assertRaises(UnsupportedAction):
                vision.match(words, match_target, hint=hint)

    def test_moving_thumbnail_requires_spatial_and_text_evidence(self):
        card = vision.Word("w 2048小游您", 468, 758, 528, 772)
        target = dict(label="2048 小游戏")
        self.assertEqual(vision.match([card], target, hint=(505, 810)), card.center)
        for words, hint in (([card], None), ([card], (200, 400)), ([card, card], (505, 810)),
                            ([vision.Word("2049小游戏", 468, 758, 528, 772)], (505, 810))):
            with self.assertRaises(UnsupportedAction):
                vision.match(words, target, hint=hint)

    def test_focus_is_a_current_first_edit_hint_only(self):
        edit = dict(action="type", text="你好", scope="测试", focus=[20, 80])
        tap = dict(action="tap", label="搜索")
        self.assertEqual(plans.decode(plan(edit), (100, 100))[1][0].focus, (20, 80))
        for bad in (plan(tap, edit), plan(dict(tap, focus=[20, 80])),
                    *(plan(dict(edit, focus=p)) for p in ([100, 80], [20, -1], [True, 1], [1], "a"))):
            with self.assertRaises(ValueError):
                plans.decode(bad, (100, 100))
        with self.assertRaises(ValueError):
            plans.parse(plan(edit))

    def test_labels_are_exact_and_unique(self):
        target = dict(label="发送", scope="测试")
        self.assertEqual(vision.match([TITLE, SEND], target), (826, 527))
        for words, code in (([TITLE, EDITOR], "target_missing"),
                            ([TITLE, SEND, SEND], "target_ambiguous"),
                            ([SEND], "scope_changed"),
                            ([TITLE, vision.Word("已发送", 0, 1, 2, 3)], "target_missing")):
            with self.assertRaises(UnsupportedAction) as result:
                vision.match(words, target)
            self.assertEqual(result.exception.code, code)

    def test_relation_uses_current_editor_text_not_old_coordinates(self):
        target = dict(label="发送", relation="right_of_editor")
        old = vision.Word("发送", 804, 386, 848, 416)
        self.assertEqual(vision.match([EDITOR, old, SEND], target, "你好"), (826, 527))
        with self.assertRaises(UnsupportedAction):
            vision.match([EDITOR, old], target, "你好")

    def test_only_a_current_single_navigation_action_can_use_points(self):
        raw = dict(action="tap", point=[55, 20])
        self.assertEqual(plans.decode(plan(raw), (100, 100)), ("tap", (55, 20)))
        self.assertEqual(plans.decode(plan(dict(action="back")), (100, 100)), ("back", None))
        for bad in (plan(raw, raw), plan(dict(raw, submit=True)), plan(dict(raw, point=[100, 0])),
                    plan(dict(raw, point=[True, 1])), "tap 55 20", "type 文本\ndraft 55 20 甲|旧内容"):
            with self.assertRaises(ValueError):
                plans.decode(bad, (100, 100))
        self.assertNotIn("draft X Y", plans.PROTOCOL)
        self.assertNotIn("You may instead", plans.PROTOCOL)


class VisualExecution(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.wire = AsyncMock(side_effect=self.ack)
        self.phone = Phone(self.wire, True)
        self.phone.unified = self.phone.visual_only = self.phone.action_plan = True
        self.phone.publish(frame(1, size=(864, 966)))
        self.phone.reader = vision.Reader()
        self.phone.reader.read = AsyncMock(return_value=[TITLE, EDITOR, SEND])
        self.addAsyncCleanup(self.phone.reader.close)
        self.model = SimpleNamespace(decide=AsyncMock())
        self.events = AsyncMock()
        self.ctl = Controller(self.phone, self.model, self.events, duplex=True)
        self.ctl.continuous = True
        self.addAsyncCleanup(self.ctl.stop)

    async def ack(self, kind, **msg):
        self.phone.acknowledge(dict(id=msg["id"], result="ok"))

    async def goal(self, *answers):
        self.model.decide.side_effect = answers
        await self.ctl.start("回复测试")
        await asyncio.wait_for(self.ctl.job, 2)
        return [call.kwargs for call in self.wire.await_args_list]

    async def navigation(self, goal, action):
        async def ack(kind, **msg):
            await self.ack(kind, **msg)
            self.phone.publish(frame(self.phone.frame.seq + 1, "gray", size=(864, 966)))
        self.wire.side_effect = ack
        self.model.decide.side_effect = [plan(action), "done 已完成"]
        await self.ctl.start(goal)
        await asyncio.wait_for(self.ctl.job, 2)
        self.wire.assert_awaited_once()
        self.assertEqual(self.ctl.outcome, "done")
        return self.wire.await_args.kwargs

    async def test_thumbnail_uses_current_point_without_ocr(self):
        self.phone.reader.read.return_value = [vision.Word("w 2048小游您", 468, 758, 528, 772)]
        msg = await self.navigation("打开游戏", dict(action="tap", point=[505, 765], label="2048 小游戏"))
        self.assertEqual((msg["cmd"], msg["value"]), ("tap", [505, 765]))
        self.assertNotIn("target", msg)
        self.phone.reader.read.assert_not_awaited()

    async def test_swipe_inside_board_reaches_phone_unchanged(self):
        msg = await self.navigation("玩游戏", {"action": "swipe", "from": [575, 643],
                                               "to": [285, 643], "duration_ms": 250})
        self.assertEqual((msg["cmd"], msg["value"]), ("swipe", [575, 643, 285, 643, 250]))
        self.phone.reader.read.assert_not_awaited()

    async def test_current_point_does_not_override_protected_operation(self):
        sent = await self.goal(plan(dict(action="tap", label="付款", point=[100, 200])))
        self.assertFalse(sent)
        self.assertEqual(self.ctl.outcome, "ask")

    async def test_refresh_resolves_moved_label_before_tapping(self):
        old = self.phone.frame
        self.phone.publish(frame(2, "gray", size=(864, 966)))
        self.phone.reader.read.return_value = [vision.Word("播放全部", 20, 120, 100, 160)]
        await self.phone.act("tap", (450, 730), old, lambda: None, target=dict(label="播放全部"))
        self.assertEqual(self.wire.await_args.kwargs["value"], [60, 140])
        self.wire.assert_awaited_once()

    async def test_icon_discovered_from_same_scope_without_a_new_request(self):
        self.phone.reader.read.return_value = [TITLE]
        msg = await self.navigation("播放歌曲", dict(action="tap", scope="测试", label="播放",
                                                   point=[216, 830]))
        self.assertEqual(msg["value"], [216, 830])
        self.assertEqual(self.model.decide.await_count, 2)

    async def test_demo_uses_indicated_row_in_split_view(self):
        self.phone.fast_demo = True
        self.phone.reader.read.return_value = [
            vision.Word("锁屏", 607, 56, 652, 96),
            vision.Word("自动锁屏", 90, 127, 175, 150),
            vision.Word("自动锁屏", 430, 173, 516, 202)]
        msg = await self.navigation("打开自动锁屏选项", dict(
            action="tap", point=[634, 190], label="自动锁屏", scope="锁屏"))
        self.assertEqual(msg["value"], [634, 190])
        self.phone.reader.read.assert_not_awaited()

    async def demo_query(self, last):
        self.phone.fast_demo = True
        self.phone.reader.read.return_value = [vision.Word("搜索", 780, 58, 832, 90)]
        async def reply(kind, **msg):
            if msg["id"] < 3:
                return await self.focus_receipt(kind, **msg)
            await self.ack(kind, **msg)
            if msg["id"] == 4:
                self.phone.publish(frame(3, "black", size=(864, 966)))
        self.wire.side_effect = reply
        self.model.decide.side_effect = [plan(
            dict(action="type", focus=[364, 146], text="2048 在线游戏", scope="Explore"),
            last), "done 显示结果"]
        await self.ctl.start("打开浏览器并玩一个2048游戏")
        await asyncio.wait_for(self.ctl.job, 2)
        self.assertEqual(self.ctl.outcome, "done")
        self.assertEqual(self.model.decide.await_count, 2)
        return [(call.kwargs["cmd"], call.kwargs["value"]) for call in self.wire.await_args_list]

    async def test_demo_homepage_disappears_on_focus(self):
        sent = await self.demo_query(dict(action="tap", label="搜索", scope="Explore"))
        self.assertEqual(sent, [("type", "2048 在线游戏"), ("tap", [364, 146]),
                                ("type", "2048 在线游戏"), ("tap", [806, 74])])
        self.phone.reader.read.assert_awaited_once()

    async def test_demo_keyboard_search_needs_no_ocr(self):
        sent = await self.demo_query(dict(action="enter"))
        self.assertEqual(sent, [("type", "2048 在线游戏"), ("tap", [364, 146]),
                                ("type", "2048 在线游戏"), ("enter", None)])
        self.phone.reader.read.assert_not_awaited()

    async def test_demo_keeps_editor_scope_and_receipts_for_messages(self):
        self.phone.fast_demo = True
        self.wire.side_effect = self.focus_receipt
        sent = await self.goal(with_editor())
        self.assertEqual([m["cmd"] for m in sent], ["type", "tap", "type", "tap"])
        self.assertEqual(sent[-1]["expected"], "你好")
        self.assertEqual(self.phone.reader.read.await_count, 3)

    async def test_demo_cannot_send_by_keyboard_or_tap_payment(self):
        self.phone.fast_demo = True
        query = plan(dict(action="type", text="你好"), dict(action="enter"))
        with self.assertRaises(ValueError):
            plans.decode(query, (864, 966))
        self.assertEqual(await self.goal(query), [])
        self.assertEqual(await self.goal(plan(dict(action="tap", label="付款", point=[150, 80]))), [])
        self.assertEqual(self.ctl.outcome, "ask")

    async def test_waits_for_button_after_ime_and_no_tree_command(self):
        async def read(scene):
            if scene.seq == 1:
                return [TITLE]
            if scene.seq == 2:
                asyncio.get_running_loop().call_later(.02, self.phone.publish, frame(3, size=(864, 966)))
                return [TITLE, EDITOR]
            return [TITLE, EDITOR, SEND]
        self.phone.reader.read.side_effect = read
        async def ack(kind, **msg):
            await self.ack(kind, **msg)
            if msg["cmd"] == "type":
                self.phone.publish(frame(2, size=(864, 966)))
        self.wire.side_effect = ack
        sent = await self.goal(submission())
        self.assertEqual([m["cmd"] for m in sent], ["type", "tap"])
        self.assertTrue(all("target" not in m for m in sent))
        self.assertEqual(sent[1]["value"], [826, 527])
        self.assertEqual(sent[1]["expected"], "你好")
        self.assertEqual(sent[1]["frame"], 3)
        self.model.decide.assert_awaited_once()

    async def test_wrong_editor_content_blocks_any_retry(self):
        async def ack(kind, **msg):
            result = "draft_changed" if msg["cmd"] == "tap" else "ok"
            self.phone.acknowledge(dict(id=msg["id"], result=result))
        self.wire.side_effect = ack
        sent = await self.goal(submission(cmd="replace"), "draft 826 527 测试|旧草稿")
        self.assertEqual(len(sent), 2)
        self.assertEqual(self.ctl.outcome, "skip")
        self.assertIn("正文不一致", str(self.events.await_args_list))
        self.model.decide.assert_awaited_once()

    async def test_tree_miss_keeps_original_replacement_in_visual_fallback(self):
        self.phone.visual_only = False
        async def ack(kind, **msg):
            self.phone.acknowledge(dict(id=msg["id"], result="scope_changed" if msg["id"] == 1 else "ok"))
        self.wire.side_effect = ack
        sent = await self.goal(submission(cmd="replace"))
        self.assertEqual([m["cmd"] for m in sent], ["replace", "replace", "tap"])
        self.assertIn("target", sent[0])
        self.assertNotIn("target", sent[1])
        self.assertEqual(sent[1]["value"], "你好")
        self.model.decide.assert_awaited_once()

    async def test_failed_replace_never_replans_into_old_draft(self):
        async def ack(kind, **msg):
            self.phone.acknowledge(dict(id=msg["id"], result="no_focus"))
            self.phone.publish(frame(2, "black", size=(864, 966)))
        self.wire.side_effect = ack
        sent = await self.goal(submission(cmd="replace"), "draft 826 527 测试|旧草稿")
        self.assertEqual([m["cmd"] for m in sent], ["replace"])
        self.assertTrue(self.phone.failed_edit)
        self.assertEqual(self.ctl.outcome, "skip")
        self.assertEqual(self.model.decide.await_count, 2)
        self.assertTrue(self.model.decide.await_args.args[1]["locate_editor"])
        self.phone.unified = False
        await self.goal("draft 826 527 测试|旧草稿")
        self.assertEqual(self.wire.await_count, 1)

    async def focus_receipt(self, kind, **msg):
        result = "no_focus" if msg["id"] == 1 else "ok"
        self.phone.acknowledge(dict(id=msg["id"], result=result))
        if msg["id"] == 2:
            self.phone.publish(frame(2, "gray", size=(864, 966)))

    async def test_refocus_preserves_original_replacement_and_submit(self):
        self.wire.side_effect = self.focus_receipt
        sent = await self.goal(with_editor("replace"))
        self.assertEqual([(m["cmd"], m["value"]) for m in sent], [
            ("replace", "你好"), ("tap", [595, 918]), ("replace", "你好"), ("tap", [826, 527])])
        self.assertEqual(sent[-1]["expected"], "你好")
        self.assertFalse(self.phone.failed_edit)
        self.assertEqual(self.ctl.actions, 3)
        self.assertEqual(self.ctl.outcome, "pressed")
        self.model.decide.assert_awaited_once()

    async def test_no_hint_can_only_locate_editor(self):
        self.wire.side_effect = self.focus_receipt
        sent = await self.goal(submission(), "focus 595 918")
        self.assertEqual([m["cmd"] for m in sent], ["type", "tap", "type", "tap"])
        self.assertEqual(sent[1]["value"], [595, 918])
        self.assertEqual(sent[2]["value"], sent[0]["value"])
        self.assertTrue(self.model.decide.await_args.args[1]["locate_editor"])

    async def test_existing_focus_does_not_add_a_tap(self):
        sent = await self.goal(with_editor())
        self.assertEqual([m["cmd"] for m in sent], ["type", "tap"])
        self.assertEqual(sent[-1]["value"], [826, 527])

    async def test_second_no_focus_never_repeats_or_submits(self):
        async def ack(kind, **msg):
            if msg["cmd"] == "tap":
                return await self.focus_receipt(kind, **msg)
            self.phone.acknowledge(dict(id=msg["id"], result="no_focus"))
        self.wire.side_effect = ack
        sent = await self.goal(with_editor())
        self.assertEqual([m["cmd"] for m in sent], ["type", "tap", "type"])
        self.assertEqual(self.ctl.outcome, "skip")
        self.assertTrue(self.phone.failed_edit)
        self.model.decide.assert_awaited_once()

    async def test_unconfirmed_edit_does_not_refocus_or_replay(self):
        async def ack(kind, **msg):
            self.phone.acknowledge(dict(id=msg["id"], result="edit_failed"))
        self.wire.side_effect = ack
        sent = await self.goal(with_editor())
        self.assertEqual([m["cmd"] for m in sent], ["type"])
        self.assertTrue(self.phone.failed_edit)
        self.model.decide.assert_awaited_once()

    async def test_owner_interruption_during_refocus_cancels_edit(self):
        async def ack(kind, **msg):
            await self.focus_receipt(kind, **msg)
            if msg["cmd"] == "tap":
                self.phone.edit_epoch += 1
        self.wire.side_effect = ack
        sent = await self.goal(with_editor())
        self.assertEqual([m["cmd"] for m in sent], ["type", "tap"])
        self.assertEqual(self.ctl.outcome, "skip")

    async def test_strict_planner_rejects_legacy_dispatch(self):
        self.assertEqual(await self.goal("draft 827 400 测试|旧内容"), [])

    async def test_overlay_has_specific_error(self):
        async def ack(kind, **msg):
            self.phone.acknowledge(dict(id=msg["id"], result="overlay"))
        self.wire.side_effect = ack
        await self.goal(plan(dict(action="tap", label="测试")))
        self.assertIn("悬浮框挡住", str(self.events.await_args_list))
        self.assertNotIn("连接异常", str(self.events.await_args_list))
