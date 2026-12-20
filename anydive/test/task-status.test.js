const { test } = require("node:test");
const assert = require("node:assert/strict");
const { TaskStatus } = require("../app/task-status");
const { translate } = require("../app/i18n");

function setup(t, enabled = true) {
  t.mock.timers.enable({ apis: ["setInterval", "Date"], now: 0 });
  const titles = [];
  const tray = {
    isDestroyed: () => false,
    setTitle: (title) => titles.push(title),
  };
  const state = new TaskStatus(
    tray,
    (text) => translate("zh-Hans", text),
    enabled,
    Date,
  );
  return { state, titles, tray, tick: (ms) => t.mock.timers.tick(ms) };
}

test("Menu bar tracks phases on a single clock and never copies arbitrary text", (t) => {
  const { state, titles, tick } = setup(t);
  state.start();
  state.update("Looking");
  assert.equal(titles.at(-1), "看屏中 00:00");
  tick(1000);
  state.update("Thinking");
  assert.equal(titles.at(-1), "思考中 00:01");
  state.update("private content");
  tick(60000);
  assert.equal(titles.at(-1), "思考中 01:01");
  state.update("Executing");
  assert.equal(titles.at(-1), "执行中 01:01");
  state.finish(true);
  assert.equal(titles.at(-1), "正在监听");
  assert.equal(state.timer, null);
  state.update("Thinking");
  tick(2000);
  assert.equal(titles.at(-1), "正在监听");
  state.start();
  assert.equal(titles.at(-1), "正在处理 00:00");
  state.finish(false, true);
  assert.equal(titles.at(-1), "已暂停");
  state.finish(true, true);
  assert.equal(titles.at(-1), "已暂停 · 正在监听");
  state.finish();
  assert.equal(titles.at(-1), "");
  assert.equal(state.timer, null);
});

test("Toggling mid-task preserves elapsed time and teardown stops updates", (t) => {
  const { state, titles, tick, tray } = setup(t, false);
  state.start();
  tick(5000);
  assert.equal(state.timer, null);
  assert.equal(titles.at(-1), "");
  state.enabled = true;
  state.refresh();
  assert.equal(titles.at(-1), "正在处理 00:05");
  state.enabled = false;
  state.refresh();
  assert.equal(titles.at(-1), "");
  assert.equal(state.timer, null);
  state.enabled = true;
  state.refresh();
  tray.isDestroyed = () => true;
  tick(1000);
  state.finish();
  assert.equal(state.timer, null);
  assert.equal(titles.at(-1), "正在处理 00:05");
});
