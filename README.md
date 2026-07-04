# Douyin Hotkey

一个 Windows 桌面热键小工具，用来实现下面这个流程：

1. 角色死亡后，按 `D+Y`。
2. 工具通过屏幕像素采样判断当前 HUD 是否匹配“死亡/观战”状态。
3. 如果匹配，就在屏幕右侧打开一个独立的抖音浏览器窗口。
4. 工具继续低频采样可见 HUD 区域。
5. 当检测到下一回合开始/购买阶段 HUD 时，自动关闭抖音窗口，并尝试把焦点切回 VALORANT。

本工具不会读取游戏内存、不会注入进程、不会抓取网络包、不会自动操作游戏，也不会与 VALORANT/Vanguard 交互。所有判断都只基于屏幕截图中的像素。

## 运行环境

- Windows 10 或 Windows 11
- Python 3.8 或更新版本
- Microsoft Edge 或 Google Chrome
- 建议 VALORANT 使用无边框窗口或窗口化全屏，确保抖音窗口打开后，游戏 HUD 仍有一部分可见

不需要安装任何第三方 Python 包。当前版本使用像素采样，不依赖 OCR、Tesseract 或云端 API。

## 首次校准

校准结果与设备强相关。分辨率、屏幕比例、HUD 缩放、亮度、滤镜、HDR、游戏窗口模式都会影响像素签名，所以每台设备都应该单独校准。

1. 进入 VALORANT，并让画面处于真实死亡/观战状态。
2. 双击 `calibrate_dead_screen.bat`。
3. 在倒计时结束前切回死亡/观战画面。
4. 下一回合开始或购买阶段时，双击 `calibrate_round_start_screen.bat`。
5. 在倒计时结束前切回下一回合/购买阶段 HUD。
6. 可选但建议：角色存活时运行一次 `calibrate_alive_screen.bat`，用于降低误判。

校准会在脚本同目录生成 `screen_gate.json`。这是本机配置文件，已经被 `.gitignore` 忽略，不应该提交到 GitHub。

## 启动工具

双击：

```bat
run_ad_douyin_hotkey.bat
```

或者在终端中运行：

```bat
python ad_douyin_hotkey.py
```

运行时需要保持终端窗口打开。停止工具时，在该窗口中按 `Ctrl+C`，或直接关闭窗口。

## 检测测试

测试当前屏幕是否匹配死亡/观战状态：

```bat
check_screen_gate.bat
```

测试当前屏幕是否匹配下一回合/购买阶段：

```bat
check_round_start_gate.bat
```

等价的终端命令：

```bat
python ad_douyin_hotkey.py --check death
python ad_douyin_hotkey.py --check round-start
```

## 行为说明

- 热键：`D+Y`
- 打开网页：`https://www.douyin.com/`
- 抖音会以独立 Edge/Chrome app 窗口打开
- 独立浏览器配置目录：`douyin_browser_profile/`
- 抖音窗口默认放在屏幕右侧
- 热键冷却时间：8 秒
- 下一回合检测间隔：0.75 秒
- 下一回合确认条件：连续 2 次匹配

注意：自动关闭依赖“截屏中还能看到游戏 HUD”。如果抖音窗口把所有采样区域都盖住，工具就无法判断下一回合是否开始。

## 参数调节

如果识别过严或过松，可以编辑 `screen_gate.json` 中的这些字段：

```json
{
  "match_threshold": 0.82,
  "alive_margin": 0.03,
  "round_start_poll_seconds": 0.75,
  "round_start_required_matches": 2
}
```

说明：

- `match_threshold` 越高，误触越少，但也更容易漏检。
- `alive_margin` 越高，死亡检测越保守。
- `round_start_poll_seconds` 控制下一回合检测频率。
- `round_start_required_matches` 越高，自动关闭越稳，但响应会更慢。

## GitHub 发布建议

建议提交：

- `ad_douyin_hotkey.py`
- `run_ad_douyin_hotkey.bat`
- `calibrate_dead_screen.bat`
- `calibrate_round_start_screen.bat`
- `calibrate_alive_screen.bat`
- `check_screen_gate.bat`
- `check_round_start_gate.bat`
- `README.md`
- `.gitignore`

不要提交：

- `screen_gate.json`
- `douyin_browser_profile/`
- `__pycache__/`

## 重要说明

这个项目应被描述为“桌面热键工具”或“HUD 截屏检测工具”。不建议把它宣传为 VALORANT 插件、作弊工具、反作弊绕过工具或自动游戏辅助工具。
