# AnyDive Mobile · Android Live

要操作安装应用的 Android 真机，请查看 [AnyDive Phone 快速开始](PHONE.md)。下文介绍远程 AndroidWorld 设备。

在专用 AndroidWorld UML 实例上用语音或文字控制 Android。浏览器负责麦克风、投屏和手动接管，开发机负责模型和 ADB。英文和数字走系统自带输入接口。首次写入中文等非 ASCII 文本时，服务会在专用 UML 设备上安装镜像自带的输入法助手。模型根据可见界面操作，控制器不查询应用清单、包名、前台 Activity 或 UI 树。

## Android 安装包

当前包名为 `app.anydive.mobile`。如果已安装使用旧包名的测试版，Android 会将新版作为独立应用安装。两版可以共存，首次使用新版时需重新授予麦克风权限。

APK 内置与浏览器共用的控制界面，支持 Android 8+，需要可用的系统 WebView。它控制后端连接的 AndroidWorld UML 设备。手机本身不需要开启无障碍权限。如需操作手机本身，请构建独立的 AnyDive Phone 客户端。

1. 按下方说明启动 Linux 后端。在连接手机的电脑上确认 `http://127.0.0.1:8765/` 可达，若服务在另一台机器上，先通过 SSH 或开发工具转发此端口。关闭占用会话的浏览器页面。
2. 在专用测试手机安装 APK，连接可信电脑并授权 USB 调试，在电脑执行 `adb reverse tcp:8765 tcp:8765`，再打开 AnyDive Mobile。切回后台将关闭会话。断线可点「重新连接」。完成后执行 `adb reverse --remove tcp:8765`。仅在可信测试环境中使用，转发期间手机上的其他应用也可能访问这个本地端口。
3. 点「模型设置」选择视觉规划、实时意图与语音转写，也可勾选「仅文字」。打开语音才会请求录音权限。模型切换会停掉当前任务，重新连接恢复服务端默认值。已有操作不能撤回。

后端从下列变量读取允许的模型列表，逗号分隔，第一项为默认值。可以写入下方的 settings.env，重启服务生效。浏览器和 APK 都只接收模型 ID，模型密钥留在后端。以下为预设，部署时请按账号权限调整。视觉模型需支持 Responses 流式图像输入，意图模型需支持 Realtime 音频及图像输入。

```sh
ANYDIVE_VISION_MODELS=gpt-6.1-terra,gpt-4o
ANYDIVE_REALTIME_MODELS=gpt-realtime-2.1
ANYDIVE_TRANSCRIPTION_MODELS=gpt-4o-mini-transcribe,gpt-4o-transcribe
```

从源码打包需要 JDK 17、Android SDK，设置 `JAVA_HOME`、`ANDROID_HOME` 后执行 `make apk`。默认使用 `ANDROID_BUILD_TOOLS=36.0.0` 与 `ANDROID_PLATFORM=android-37.0`，可按本机安装版本覆盖。产物为 `mobile_anydive/android_app/.build/AnyDive-Mobile.apk`。脚本在 .build 生成本地测试签名，不用于商店发布。更换签名后无法覆盖安装旧包。

## 运行后端

从仓库根目录执行。开发机需要 Linux、Python 3.11+、OpenSSH 和 curl。远端需要已部署的 AndroidWorld UML 运行环境，包括 `/opt/androidworld/uml`、ADB 和输入法资源。仓库不包含镜像、部署凭据或设备数据。

先配置 SSH 和 API 访问。下面的主机别名和文件路径仅为示例，请换成本机配置。提前核验 SSH 主机密钥并配置免密登录。

```bash
export ANYDIVE_HOST=android-uml
export ANYDIVE_KEY_FILE="$HOME/.config/anydive-mobile/openai.env"
python3 -m pip install -r mobile_anydive/requirements.txt
bash mobile_anydive/run.sh start
bash mobile_anydive/run.sh status
```

在 VS Code 的「端口」面板转发开发机的 8765 端口，浏览器打开 [控制页](http://127.0.0.1:8765/)。旧页面需刷新。只允许一个控制会话，已占用时先关闭其他标签页。服务只监听回环地址，未提供多用户鉴权，勿反向代理到公网。

- 开发机优先读取环境变量 `OPENAI_API_KEY`，也可以在仓库外用 `ANYDIVE_KEY_FILE` 指向仅本人可读的密钥文件。支持单行密钥或 `OPENAI_API_KEY` 赋值。不要把真实密钥写入代码、启动命令、测试样例或日志。仅文字只需要所选规划模型，开启语音还需要访问所选意图和转写模型。
- `run.sh` 还支持仓库外的 `~/.config/anydive-mobile/settings.env`。每行一项 `名称=值`，使用字面值和绝对路径，不加引号，不执行 shell 代码。环境变量优先。此文件只配置下列部署参数，密钥本身另行提供。

| 参数 | 用途 |
| --- | --- |
| `ANYDIVE_HOST` | 必填，SSH 主机别名或目标地址 |
| `ANYDIVE_PORT`、`ANYDIVE_KNOWN_HOSTS` | SSH 端口默认为 22，主机密钥文件默认取状态目录下的 known_hosts 或用户 SSH 配置目录中的 known_hosts |
| `ANYDIVE_KEY_FILE` | 本机密钥文件路径 |
| `ANYDIVE_STATE` | 两端以相同绝对路径挂载的专用目录，默认为仓库同级的 mobile_state，首次启动创建独立数据盘 |
| `ANYDIVE_UML_SETUP` | 可选，远端可信的 Bash 环境脚本绝对路径。若配置，将加载该脚本并调用其 `androidworld_task_storage` 函数。否则只创建专用临时目录和缓存目录 |
| `ANYDIVE_WEB_PORT` | 本机控制页端口，默认为 8765 |

- 已有专用 UML 时，可直接执行 `python3 -m mobile_anydive --host android-uml --state /path/to/mobile_state`，目录需含 guest/ready.json。此入口直接读取环境变量和命令行参数。用 `--key-file` 指定密钥文件，用 `--ssh-port` 指定 SSH 端口。
- 网页预览通过 SSH 和浏览器 WebSocket 回传。仅预览时不发模型请求。文字任务会向 OpenAI 发送指令、近期操作和屏幕帧。开启语音后，即使任务完成，也会持续上传麦克风和变化的画面，直至关闭或超时。会产生 API 费用。仅使用无隐私数据的隔离测试机，避免登录真实账号。

## 试用

1. 在桌面点一次「语音」，允许麦克风。看到「正在听」后说「打开设置，找一下屏幕亮度」。在应用抽屉出现时直接改口「等一下，改成打开 Chrome，看看是什么网页」。开口会取消上一轮待执行的动作。说完无需按键，短暂停顿后自动处理。结果以文字呈现。
2. 也可输入「打开 Chrome，访问 www.wikipedia.org，告诉我页面上可选的三种语言」。默认模式下，发送文字会结束当前语音会话。首次使用浏览器时可能出现协议或权限弹窗，按需自行接管。启动脚本不会接受协议或登录。
3. 在镜像上点按、长按或拖动可以手动接管。Esc、「停止」或「结束」关闭语音并停止代理。口头说「停止」会暂停任务，麦克风仍然开启。「新会话」清除指令与操作历史，保留手机数据和已完成的操作。关闭页面会停止采集。
4. 默认模式下，开启语音前如果有正在运行的文字指令，该指令会被打断。已派发到 Android 的单次操作无法撤回。长文本输入会占用设备数秒，需等它结束。出现错误或画面重连时先核对屏幕再操作。

## 近似双工（可选）

打开 [近似双工控制页](http://127.0.0.1:8765/?duplex=1)，或在空闲时勾选「近似双工」。默认关闭，需重新启动后端并刷新旧页面才能看到开关。开启后可以在执行文字任务时打开麦克风，也可以保持语音连接发送文字。勾选开关本身不会打开麦克风。推荐先说「打开设置，查看屏幕亮度」，等应用抽屉出现再说「改为回到桌面」。不需要等第一轮回复。

Realtime 会话持续接收语音和画面。视觉模型通过独立的 Responses 请求规划动作，每次请求使用发起时选定的画面和任务上下文。以下规则适用于 AndroidWorld，真机版的打断方式见 [语音与画面](PHONE.md#语音与画面)。

- Realtime 输出完整的任务文本后，控制器可以用当前画面提前请求一次视觉规划。只有当整轮响应成功结束，且最终任务、画面、操作历史和反馈仍与预取时一致，控制器才会采用这份结果。
- 等待视觉模型响应时，控制器每隔约 80 ms 检查最新画面。画面明显变化时，控制器会放弃旧决策，等新画面稳定后重新请求。客户端最多同时保留两个视觉请求，新请求体写完就取消仍在等待的旧请求。连续变化时会延长等待，减少动画带来的请求。
- 手机动作及其画面反馈尚在等待时，根据已经出现且短暂稳定的新画面，最多提前规划一步。同时只有一个手机动作在执行。若没有收到动作回执，或新指令、画面、动作历史、反馈与规划时不符，不执行预取结果。检测到新发言会中断上一轮，已派发的动作仍需等它结束。
- 「请求」包含预取和重算。每条任务最多 24 次视觉请求、12 个手机动作。取消的请求也可能计费。「重叠」表示新请求体写完时旧请求仍在等待响应，无法据此推断服务端是否同时推理。「预取复用」显示通过检查并返回决策的预取次数和总预取次数。等待时长有重叠，单次决策时长不能直接相加。

## 音频与视频

当你说「打开这个」时，Realtime 会结合语音和最近的画面理解「这个」指什么。视觉模型再根据任务和当前画面规划操作。转写字幕只供显示，不会直接触发点击。

[AndroidWorld](live.py) 和[真机版](native/live.py) 共用 [Realtime 会话模块](realtime.py) 传输语音和画面，各自决定何时打断任务。下表以 AndroidWorld 为例。

| 部分 | 实现 |
| --- | --- |
| 采集画面 | [android.py](android.py) 用 `screenrecord` 采集 432 × 960 的 H.264 视频。PyAV 解码后，服务向网页推送 JPEG。画面静止时编码器可能暂停输出。服务约每 165 秒重启一次编码器，解码异常时重连。 |
| 采集声音 | [pcm.js](web/pcm.js) 用 AudioWorklet 将 24 kHz 单声道音频打包为每段 40 ms 的 PCM16。无法使用 AudioWorklet 时，[网页客户端](web/app.js) 回退到 ScriptProcessor。 |
| 选择画面 | [realtime.py](realtime.py) 在语音或任务活跃时每 0.5 秒检查一次画面，空闲时每 1.5 秒检查一次。检测到说话会提前唤醒采样。只有画面与上次上传相比发生明显变化才补发 JPEG，会话内保留最近 3 张。 |
| 处理改口 | [live.py](live.py) 收到新发言的起始事件后立即中断旧任务。停顿 350 ms 后可触发响应。只有当前轮次完整返回的任务才会交给控制器。单次语音连接最长 180 秒。 |
| 执行动作 | [model.py](model.py) 通过 Responses 请求发送当前画面、可选的上一张变化画面和近期历史。[controller.py](controller.py) 收齐动作后检查指令版本和画面，再派发操作并检查结果。 |

## 中文输入和保存

- 可以直接说「把当前表单的姓名填成小明并保存」。如需保留草稿，明确说「先不要保存」。模型先核对画面中的值，再操作可见的保存控件。是否成功由保存后的画面判断。
- 开发机通过 SSH 使用 UML 节点已有的 uiautomator2 3.5.0 资源。首次需要 Unicode 时，后端从节点上的 `/opt/androidworld/runtime/extra/uiautomator2/assets/app-uiautomator.apk` 安装助手，校验已安装 APK 的 SHA-256 后才会启用。已有包版本不匹配时停止，不会覆盖。助手安装后保留在测试机上。
- `ime.py` 临时切换到 AdbKeyboard，只将 UTF-8 文本编码后定向发给当前输入法，不读写剪贴板。窗口切换、输入法未就绪或任务取消时停止发送。发送后恢复原输入法及助手原有的启用状态。收到不确定的发送结果时暂停，避免重复输入。操作手机时仍需避开敏感信息。

## 验证和限制

- 真实 UML 上验证过合成英语语音中断、桌面和应用抽屉启动 Chrome、输入网址并读出维基百科的三种语言，以及点击投屏接管。录屏中的语音由 Chromium 虚拟麦克风送入。未跑 AndroidWorld 正式判题。
- 设备画面和浏览器预览持续更新。Realtime 接收筛选后的图像和 PCM 音频，视觉规划请求只包含图像与文字。界面的「决策」表示单次视觉请求耗时，「总计」从控制器收到任务时开始，不含之前的语音处理。
- 当前演示机为 1080 × 2400 竖屏。支持中文指令和单行中文输入。每条输入动作最多 160 个字符，仍限制部分 ASCII 符号。屏幕内容、动画、网络、权限和应用初始状态都会影响成功率。敏感操作的提示约束不能替代权限隔离。
- 开发机的 API 代理与 Android 的网络配置相互独立。服务支持 HTTPS_PROXY 或 https_proxy。启动脚本不会修改设备代理。

## 测试与停止

```bash
python3 -B -m unittest discover -s mobile_anydive -t . -v
bash mobile_anydive/run.sh stop-web
bash mobile_anydive/run.sh stop
```

stop-web 只停网页。stop 关闭本项目记录的网页和 UML 进程并保留数据盘。启动日志位于仓库同级的 mobile_state/server.log 和 mobile_state/uml.log。
