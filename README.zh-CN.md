[English](README.md) | **简体中文**

# clawtouch-mcp

> **给 AI agent 装一双真实的手。** 一个 MCP server：让 Claude Desktop、Cursor、Cline、OpenClaw、Hermes Agent 等任何 MCP 客户端，通过 USB HID 设备移动真实的鼠标、按下真实的按键。

[![PyPI version](https://img.shields.io/pypi/v/clawtouch-mcp.svg)](https://pypi.org/project/clawtouch-mcp/)
[![Python](https://img.shields.io/pypi/pyversions/clawtouch-mcp.svg)](https://pypi.org/project/clawtouch-mcp/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![官网: clawtouch.cn](https://img.shields.io/badge/website-clawtouch.cn-orange.svg)](https://clawtouch.cn/open-source.html)
[![clawtouch-mcp MCP server](https://glama.ai/mcp/servers/tinqiao-oss/clawtouch-mcp/badges/score.svg)](https://glama.ai/mcp/servers/tinqiao-oss/clawtouch-mcp)

<p align="center">
  <img src="https://raw.githubusercontent.com/tinqiao-oss/clawtouch-mcp/master/docs/assets/hero.png" alt="clawtouch-mcp 数据流: AI agent 通过 MCP stdio JSON-RPC 调用 clawtouch-mcp, 后者通过 USB-CDC 发送带帧字节到 Raspberry Pi Pico 2 或 ESP32-S3 (跑 ClawTouch HID 固件), 板子再输出标准 USB HID 报告到目标操作系统 (Windows / macOS / Linux)." width="900">
</p>

`clawtouch-mcp` 跑在你要控制的那台电脑上，把鼠标和键盘动作做成 MCP 工具。每次调用经 USB 串口发给插在这台电脑上的一块小板子，再由板子以普通 USB 键鼠的身份发出去。

- **真实输入。** 系统看到的是物理键鼠，不是软件合成的事件，也不用装输入驱动。
- **只在本机。** 不要账号，不要 API key，server 不发任何网络请求。
- **只管动手。** 不带大模型，也不带 agent 循环。看屏幕、做决定的是你的 agent。

适合自助终端（kiosk）和锁定的电脑、无障碍辅助、兼容性测试、测试台架。日常桌面软件用纯软件方案通常就够了。

> ⚠️ 坐在键盘前的人能做什么，接进来的 agent 就能做什么。接之前先读[安全](#安全)。

## 快速上手

1. **准备一块板子。** 给 Raspberry Pi Pico 2（¥55 左右）烧上开源的 [clawtouch-hid](https://github.com/tinqiao-oss/clawtouch-hid) 固件（[烧录指南](https://github.com/tinqiao-oss/clawtouch-hid/blob/master/docs/flash-guide.zh-CN.md)），或者买[烧好固件的套件](https://clawtouch.cn/open-source.html#get-hardware)。ESP32-S3 也能用，但一定要加 `--port`。

2. **安装**（Python 3.10 以上）。agent 不需要看屏幕的话，去掉 `[screenshot]`。

   ```bash
   pip install "clawtouch-mcp[screenshot]"
   ```

3. **加到 MCP 客户端里。** 以 Claude Desktop 为例，编辑 `claude_desktop_config.json`：

   ```json
   {
     "mcpServers": {
       "clawtouch": {
         "command": "clawtouch-mcp",
         "args": ["--allow-screenshot"]
       }
     }
   }
   ```

   `--allow-screenshot` 允许 agent 截这块屏，不加就不能截图。Claude Code、Cursor、OpenClaw、Hermes Agent、ChatGPT Desktop、Codex CLI、Cherry Studio 和 Trae 的现成配置见 [INTEGRATIONS.md](examples/integrations/INTEGRATIONS.md)。

4. **重启客户端，试一句：**「帮我截屏，找到搜索框，点一下并输入 hello world。」

串口、权限、输入法这些问题，见 [Windows](docs/windows-setup.md) 和 [macOS](docs/macos-setup.md) 配置指南。

| 参数 | 作用 |
|---|---|
| `--port COM7` | 指定串口。不传就自动找树莓派的板子 |
| `--screen 1920x1080` | 把坐标限制在这个范围内，默认是主屏 |
| `--allow-screenshot` | 开启 `hid.screenshot` 和 `screen.windows` |
| `--mock` | 不需要板子：调用照常返回成功，键鼠不会动 |

其余参数见 `clawtouch-mcp --help`。

## 工具

默认 17 个，加 `--allow-screenshot` 是 19 个：

| 类别 | 工具 |
|---|---|
| 鼠标 | `hid.click` `hid.move` `hid.hover` `hid.drag` `hid.scroll` `hid.mouse_button_down` `hid.mouse_button_up` |
| 键盘 | `hid.type` `hid.key` `hid.key_press` `hid.key_release` `hid.hold_key` |
| 批量、急停 | `hid.batch` `hid.release_all` |
| 板子 | `device.list` `device.info` `device.status` |
| 屏幕（可选） | `hid.screenshot` `screen.windows` |

- 坐标是屏幕像素（Retina 屏的 Mac 上是点）。读不到光标位置时，比如在 Wayland 上，调用会报错，不会乱点。
- `hid.type` 默认一个键一个键地打，只能打 ASCII 字符。中文、emoji、弯引号请加 `method="paste"`（目前只支持 Windows）：server 把文字放进剪贴板（会替换掉原来的内容），再由板子按 Ctrl+V。其他系统请自己放进剪贴板再粘贴。
- 板子操作的是它插着的那台电脑，所以 server 也跑在那里。agent 可以在[另一台机器](docs/usage.zh-CN.md#agent-在另一台机器上)上。

每个工具的细节、移动和点击的原理、怎么自己写循环，见[使用详解](docs/usage.zh-CN.md)。

## 安全

接进来的 agent 能打开程序、执行命令、删除文件。提示词注入或模型出错，都可能让它做出你没要求的事；server 只负责把每次调用转给硬件，不判断该不该做。

- 最好用一台可以随时重装的单独机器，并使用权限最小的账户。
- 别在上面保存密码，也别留着已登录的账号。
- 无法撤销的操作，要有人把关。
- 要彻底停下输入，最可靠的是拔掉板子。`hid.release_all` 会松开按住的键和鼠标按钮。

完整的风险说明、内置限制和更多防护办法，见[安全与可接受用途](docs/safety.zh-CN.md)。

## 可接受用途

为无障碍辅助、RPA、自动化测试和自助终端而做。不用于批量注册账号或多账号运营，不用于绕过平台的反作弊、反滥用和风控，也不用于操作你无权操作的账户。[完整声明](docs/safety.zh-CN.md#可接受用途)说明的是维护者支持的范围，没有给 MIT 协议附加限制。

## 相关项目

如果输入不必来自 USB 设备，[computer-use-mcp](https://github.com/domdomegg/computer-use-mcp)、[computer-control-mcp](https://github.com/AB498/computer-control-mcp) 这类纯软件 server 更省事。[mcp-serial-hid-kvm](https://github.com/sunasaji/mcp-serial-hid-kvm) 也走硬件，用的是 USB-HID 芯片加采集卡；CMU 的 [HIDAgent](https://arxiv.org/abs/2602.00492) 是思路相近的研究工具。本项目的固件和线协议也是开源的，在 [clawtouch-hid](https://github.com/tinqiao-oss/clawtouch-hid)。

## 参与贡献与许可

欢迎提交 Bug 修复、客户端配置、文档、翻译，以及基于现有 HID 动作的新工具，见 [CONTRIBUTING.md](CONTRIBUTING.md)。Python + Node SDK（`clawtouch-bridge-sdk`）在规划中。

MIT © 北京亭桥科技有限公司 — 见 [LICENSE](LICENSE) (英文版, 法定依据) 和 [LICENSE.zh-CN.md](LICENSE.zh-CN.md) (非官方中文翻译, 仅供参考)。

第三方依赖和许可见 [NOTICE](NOTICE). 商标 (ClawTouch、Tinqiao 等亭桥旗下商标, 及本仓库引用的第三方商标) 由 [TRADEMARKS.md](TRADEMARKS.md) 单独规约 —— MIT 协议**不**授予任何商标权利。

由北京亭桥科技维护，也就是 [ClawTouch](https://clawtouch.cn) 的团队。其他问题：`support@tinqiao.com`
