# 异环·车载音乐 (NTE-AutoMusic)

> 《异环》开车时自动播放本地音乐 —— **纯屏幕识别**，不注入、不读写游戏文件。

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)]()
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-lightgrey)]()
[![License](https://img.shields.io/badge/License-MIT-green)]()

---

## 这是什么

一个借助AI开发的 Windows 桌面小工具：检测到游戏《异环》里**车内视角的行车仪表盘**时，自动播放你本地的音乐；下车（仪表盘消失）后自动淡出。

- 检测靠**截屏 + 模板匹配**（多检查点加权投票），不注入游戏、不读写游戏进程
- 播放器基于 pygame，支持 mp3 / flac / ogg / wav，读取 ID3 标签、内嵌封面与歌词（`.lrc` / 内嵌）
- 界面仿网易云：歌单、收藏、右键菜单、拖拽排序、正在播放页、播放列表浮层
- 托盘常驻、开机自启、启动游戏时自动拉起

## 制作目的
在开车时能更加随心所欲的播放想播放的音乐，同时不用手动打开音乐软件进行设置，随着上车下车自动开始播放与停止播放

## 界面

| 歌单 | 设置 |
|---|---|
| ![歌单](docs/ui-preview.png) | ![设置](docs/ui-settings.png) |

| 正在播放 | 训练 / 标定 |
|---|---|
| ![正在播放](docs/ui-nowplaying.png) | ![训练](docs/ui-train.png) |

## 快速开始

### 从源码运行

```powershell
git clone <this-repo>
cd NTE-AutoMusic

python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt

python run.py
```

### 打包成 exe

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
# 产物：dist\NTE-AutoMusic\NTE-AutoMusic.exe（onedir，整个文件夹即为绿色版）
```

## 使用步骤

1. 把音乐丢进 `Music\`（或在设置里指定目录）
2. 打开游戏，坐在车内（出现仪表盘）
3. **训练页 → 一键自动标定**（首次使用必须做一次；不同分辨率/画质各标定一次）
4. 之后上车自动放歌，下车自动淡出

> 仓库不附带游戏截图/模板（版权原因），所以首次运行需要自己标定一次。
> 标定就是让程序截几张你机器上的游戏画面，自动算出模板。

## 检测原理

```
截屏（DXGI 桌面复制，失败回退 GDI/mss）
        ↓ 缩到 1280 宽
多检查点模板匹配（灰度 / Canny 边缘 / 高通滤波）
   · 仪表盘（weight 1）
   · 安全提示文字（weight 2）
   · 车载音乐条（weight 1）
   · 右侧操作提示（weight 3，可一票通过）
        ↓ 加权投票 ≥ required_weight
判定「在车上」→ 开始播放
        ↓ 连续 N 帧未命中 + 缓冲
判定「下车」→ 淡出停止
```

模板支持**多分辨率变体**（每个检查点可挂多张不同宽度的模板），所以 1280/1920/2560 都能用。

## 项目结构

```
src/nte_music/
├─ __main__.py      入口、命令行、监听模式、单实例
├─ app.py           应用组装、配置、业务动作
├─ ui.py            Tkinter 界面（歌单/设置/训练/日志）
├─ capture.py       截屏（DXGI → GDI → mss）
├─ detector.py      模板匹配检测
├─ checkpoints.py   检查点定义与模板加载
├─ training.py      样本库、评估、模板合成
├─ engine.py        状态机：行车判定 → 播放控制
├─ player.py        pygame 播放器（淡入淡出/跳转）
├─ playlist.py      歌单与播放模式
├─ nowplaying.py    正在播放页（旋转黑胶 + 歌词）
├─ queuepanel.py    播放列表浮层
├─ tray.py          原生 Shell_NotifyIcon 托盘
├─ autostart.py     自启动（注册表 / 计划任务）
├─ lyrics.py        歌词解析（LRC / 内嵌 / 网易云 JSON）
├─ trackinfo.py     标签、封面、中文乱码修复
├─ render.py        抗锯齿图标绘制
├─ shortcuts.py     快捷键定义与匹配
└─ winutil.py       Win32 工具（窗口、进程、权限）
```

## 测试

```powershell
.\.venv\Scripts\python.exe tests\test_checkpoints.py   # 36 项：检测/投票/阈值
.\.venv\Scripts\python.exe tests\test_training.py      # 15 项：评估/合成
.\.venv\Scripts\python.exe tests\test_player.py        # 9 项：播放/暂停/淡出
.\.venv\Scripts\python.exe tests\ui_smoke.py           # 界面冒烟（含托盘自检）
```

## 已知限制

- **仅 Windows**（依赖 DXGI / Win32 / Tkinter）
- 检测依赖模板，换分辨率或画质差异过大时需要重新标定
- 未签名的 exe 首次运行会触发 SmartScreen / 杀软提示（开发者没有代码签名证书）
- 托盘图标由资源管理器托管：若系统里 `explorer.exe` 以管理员权限运行，普通权限的本程序会被拒绝（`Shell_NotifyIcon` 错误码 5），此时需以管理员身份运行

## 免责声明

- 本项目为**个人兴趣项目**，与《异环》及其开发商、发行商无关
- 不修改、不注入、不读写游戏文件与内存，仅做屏幕截图与本地音乐播放
- 仓库**不包含**任何游戏素材、游戏截图或模板（首次使用请自行标定）
- 仓库**不包含**任何音乐文件；示例曲目仅存在于本地发布包中
- 请遵守游戏用户协议与当地法律，使用风险自负

## 许可

代码采用 [MIT License](LICENSE)。第三方依赖遵循各自许可。
