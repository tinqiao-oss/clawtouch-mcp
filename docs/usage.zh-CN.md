[English](usage.md) | **简体中文**

# clawtouch-mcp 使用详解

[README](../README.zh-CN.md) 里没展开的内容：每个工具、移动和点击的原理、怎么输入中文这类 ASCII 以外的文字、agent 在另一台机器上怎么用、截图，以及自己写循环。

## 工具

| 工具 | 用途 |
|------|------|
| `hid.click` | 在 (x, y) 点击 |
| `hid.move` | 把鼠标移到 (x, y) |
| `hid.hover` | 移到 (x, y) 后悬停 |
| `hid.type` | 输入 ASCII 文本（US 布局）；`method="paste"` 经剪贴板输入任意文字（Windows），见[打字](#打字) |
| `hid.scroll` | 滚轮上 / 下滚动 |
| `hid.key` | 按下具名键或快捷键（`enter`、`ctrl+c` …） |
| `hid.release_all` | 紧急停止：释放所有按下的键和鼠标按钮 |
| `hid.mouse_button_down` | 按下鼠标按钮但不松开（拖拽起点） |
| `hid.mouse_button_up` | 松开按住的鼠标按钮（拖拽终点） |
| `hid.drag` | 按住按钮从一点拖到另一点 |
| `hid.key_press` | 按下某键 / 快捷键但不松开 |
| `hid.key_release` | 松开按住的键（无参 = 全部释放） |
| `hid.hold_key` | 按下、等待、松开 |
| `hid.batch` | 一次调用按严格顺序跑 ≤10 个预先排好的 HID 动作 |
| `hid.screenshot` | 截某块屏或某个 `region`，默认 JPEG q80，传 `format='png'` 取无损。`max_width` 限制返回宽度；`markers` 叠加两枚标定标记，供视觉模型换算坐标（默认关闭，需 `--allow-screenshot`） |
| `screen.windows` | 列出可见顶层窗口的标题和屏幕矩形，好把截图裁到单个窗口（默认关闭，需 `--allow-screenshot`；Windows + macOS）。详见[下文](#窗口列表) |
| `device.list` | 列出候选 HID 板串口 |
| `device.info` | 当前连接信息 |
| `device.status` | 问板子自己是什么：固件版本、板子名称、移动有没有用上绝对坐标（没用上的话为什么）。串口关着会先打开；不发任何 HID 报告，不按键也不动鼠标。「没有板子」「板子不回话」都作为结果返回，不当错误 |

加上 `--log-level INFO`，启动日志里会记一行 `14 HID tools + 3 device tools + 0 screen tools registered`。再加 `--allow-screenshot` 则是 `15 HID tools + 3 device tools + 1 screen tools`：`hid.screenshot` 按 `hid.` 前缀算进了 HID。

## 移动和点击

- **默认用绝对坐标。** `{"x": 640, "y": 360}` 就落在那个屏幕像素上。server 先读光标位置（Win32 / CoreGraphics / X11），把偏移量作为相对位移发给板子，再读一次光标，把剩下的误差补上。
- **Windows 上一步到位。** 配 clawtouch-hid 固件 1.2+ 时，主屏上的目标先用一个绝对坐标报告直接到位（实测约 30 ms，原来约 200 ms，精确到像素）。点击前照样读回光标核对。旧固件仍走相对位移，`--no-abs-pointer` 可关闭。
- **滑动。** 传 `move_ms`，光标就用大约这么多毫秒滑过去，读回核对和补误差的时间另算。起点和终点都符合上一条的条件时，滑动的每一步都是绝对坐标报告，光标直奔目标。其他情况下每一步是相对位移，系统开了指针加速时会走得更远：光标会提前到。到了目标，或者再走一步就要冲过时，它就停下，剩下的再补上。
- **原始位移。** 传 `relative=true` 会跳过光标查询，直接发像素位移。
- **不猜。** 读不到光标时（比如 Wayland），调用返回错误，不会点到别处去。光标离目标超过 5 像素（横竖分别算）时也一样，比如电脑卡住、光标没跟上。
- **屏幕范围。** 不传 `--screen` 时，坐标限制在启动时找到的那一块屏以内（Windows 上是主屏）；坐标被改动过，返回结果里会写明。要用到第二块屏，就传整个桌面的尺寸。排在主屏左边或上方的屏，坐标是负数，够不着。

## 拖拽、按住和批量

- `hid.drag` 按下按钮，滑到目标（`move_ms`，默认 300；传 0 就用最快的速度滑过去），停 0.1 秒再松开：网页要一点时间才认得出有东西拖到了它上面。`relative=true` 时不停，方便最后甩一下。途中出错也会去松开，光标停在哪就松在哪；结果里的 `up_acked` 说明板子有没有确认。板子没确认按下的话，拖拽停在起点，不再往终点拖（按下可能已经生效）。
- 用绝对坐标拖拽时，按住按钮的和移动光标的是两个设备。某个程序要是不认这种拖拽，就用 `--no-abs-pointer` 启动 server。
- `hid.mouse_button_down` / `up`、`hid.key_press` / `key_release` 和 `hid.hold_key` 对应 Anthropic Computer Use 工具里的按住类动作。`hid.key_press('shift')` 只按住 Shift，方便按住 Shift 连点多项（`hid.key('win')` 也只按一下 Windows 键）。用它按住的键没松开时，`hid.type` 会拒绝：文字会带着这些键一起打出去。`hid.key_release` 不传键就全部松开。server 退出时会尝试松开还按着的键和按钮；有东西按着时，空闲也不会让出串口。
- `hid.batch` 一次调用按严格顺序跑最多 10 个动作，适合已经排好的序列，比如算好的一组坐标。要「动一下、看一眼、再决定」，请分多次调用。
- 批量里每次点击后会停约 50 ms，免得系统把连续点击合并或丢掉；按住按钮移动到位后，至少过约 100 ms 才松手。用那个点击或移动上的 `delay_ms` 可以改，设 `0` 关闭。

## 打字

- `hid.type` 按 US 布局一个字符按一个键，所以默认只收 ASCII。含别的字符（中文、emoji、弯引号）的文本，在打出任何字之前就整段拒绝。换行和 Tab 会被去掉，请用 `hid.key` 发。
- `method="paste"`（目前只支持 Windows）能输入任意文字：server 把文字放进剪贴板，板子按 Ctrl+V。中文拼音这类输入法会把打出的字母变成候选词，粘贴也能绕开这个问题。
  - 会替换掉剪贴板原来的内容，并且不会还原：目标程序如果读得晚，还原了反而会把旧内容贴进去。这段文字会带上标记，不进 Windows 的剪贴板历史和云同步；标记设不上就不写这段文字（原来的内容还在不在，结果里会写明）。
  - 写剪贴板之前，先确认板子有应答，并确认这个 server 就在板子打字的地方：物理控制台上的那个 Windows 会话、它的交互式窗口站（WinSta0）、键盘所在的那个桌面。通过 SSH、以服务方式启动，或者在远程桌面、另一个用户的会话里启动的 server 都不满足，这时按 Ctrl+V 贴出来的会是之前复制的内容。锁屏时也会拒绝；UAC 提示在安全桌面上弹出时（Windows 默认如此）也会拒绝。
  - 只有剪贴板里还是这段文字时才按 Ctrl+V。板子没确认收到 Ctrl+V，或者粘贴前后有别的程序改了剪贴板，结果里会带 `warning`。无论有没有，按回车前都请先截图看一眼：输入框可能不接受粘贴，有的地方（比如 Linux 终端）粘贴用的是别的快捷键。
  - 结果里写明剪贴板现在的状态：还是这段文字时是 `"clipboard": "replaced"`；可能被别的程序改过时是 `"unknown"`；写入失败时是 `"unchanged"` 或 `"cleared"`。
  - `hid.batch` 里不能用，因为批量会直接接着做下一个动作。
- macOS 和 Linux 上，请自己把文字放进剪贴板（`pbcopy`、`wl-copy`、`xclip`），再用 `hid.key` 发 `cmd+v` 或 `ctrl+v`。

## 什么时候该用这些工具

server 会告诉 agent，物理输入是最后的手段：只有文件、浏览器、系统 API 都办不到，或者用户明确要求用物理键鼠时，才用 `hid.*`。这条提示写在 `initialize` 响应的 MCP `instructions` 字段里，也写在每个 `hid.*` 工具描述的开头，防止有的客户端忽略前者。`device.*` 工具只读，不带这条提示。

## agent 在另一台机器上

板子收指令和输出键鼠走的是同一根 USB 线，所以它永远只操作自己插着的那台电脑，`clawtouch-mcp` 也跑在那里。agent 可以在别处：让你的 MCP 客户端用它支持的任意方式，在那台电脑上启动 `clawtouch-mcp`，比如一条 SSH 命令。

这样打字、按键和相对移动都跟本机一样。绝对坐标的移动和点击要读光标，`hid.screenshot` 要读屏幕，所以这些功能需要 server 跑在已登录的桌面会话里。普通的 SSH 登录往往不是：

- **Linux：** 为桌面的 X server 设好 `DISPLAY`（以及 `XAUTHORITY`）。
- **Windows：** OpenSSH 会话不在交互式桌面里，要改从桌面会话内启动 server。
- **macOS：** 授予「屏幕录制」权限后可用，见 [macOS 配置](macos-setup.md)。

什么都不运行的电脑没法这样控制。那需要另一条给板子发指令的通道，本固件没有。

## 截图

只有传了 `--allow-screenshot`，才有 `hid.screenshot` 和 `screen.windows`。

| 安装项 | 多了什么 |
|---|---|
| `clawtouch-mcp[screenshot]` | mss + Pillow：JPEG，Retina 屏缩放质量更好 |
| `clawtouch-mcp[screenshot-min]` | 只有 mss：PNG，无原生依赖 |
| `clawtouch-mcp[window]` | pyobjc，macOS 上用 `screen.windows` 需要它，其他系统上不起作用 |

屏幕很大时，返回的图片会缩小；截 `region` 时，图片的起点也不是屏幕左上角。每张图都带有 `capture_rect` 和 `image_scale`，把图上的点换算成点击位置时两个都要用上：

    x = capture_rect[0] + 图上的 x / image_scale[0]
    y = capture_rect[1] + 图上的 y / image_scale[1]

### 窗口列表

在 Windows 上，`screen.windows` 的每个窗口还带有 `visible_fraction`（有多少真的露在最上层：按被遮挡窗口的矩形去截图，截到的是遮挡它的那个窗口）、`enabled`、`raise_point` 和 `minimized`。`foreground` 在 Windows 和 macOS 上都会测。测不到的字段直接不出现：缺了表示「没测」，绝不表示「测了没问题」。

### `ImportError: dlopen(... _imaging ...) code signature ... different Team IDs`

macOS 上有些 Python 只加载与自己同一 Team ID 签名的原生代码，于是拦下了 Pillow。server 会自己发现并改用 `mss-png` 后端：你拿到的是 PNG，元数据里附一句 `note`，不用修什么。想主动选它，传 `--screenshot-backend mss-png`，或者装 `clawtouch-mcp[screenshot-min]`。想保留 JPEG，就用没开库验证的 Python 来跑 `clawtouch-mcp`，或给宿主 Python 加上 `com.apple.security.cs.disable-library-validation` 权限。

## 自己写循环

[`examples/computer_use/`](../examples/computer_use/) 有两份参考实现，不经过 MCP 客户端，直接把模型的动作发给板子：

- [Claude Computer Use](../examples/computer_use/claude_demo.py)：`client.beta.messages.stream` 配合 `computer_20251124` 工具
- [OpenAI CUA](../examples/computer_use/openai_cua_demo.py)：Responses API + `computer-use-preview`
