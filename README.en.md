# NTE-AutoMusic —— Brings a more immersive driving experience

> Auto-play your local music while driving in *Neverness to Everness* (异环) — **pure screen-capture detection**, no injection, no game files touched.

**English** | [中文](README.md)

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)]()
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-lightgrey)]()
[![License](https://img.shields.io/badge/License-MIT-green)]()

---

## What it does

A small Windows desktop utility. When it detects the **in-car dashboard** in *Neverness to Everness*, it starts playing your local music. When you leave the car (the dashboard disappears), it fades out automatically.

- Detection is done by **screen capture + template matching** (multi-checkpoint weighted voting). No DLL injection, no reading/writing the game process.
- Playback is built on pygame: mp3 / flac / ogg / wav, ID3 tags, embedded cover art, lyrics (`.lrc` sidecar or embedded).
- NetEase-Cloud-Music-inspired UI: playlists, favourites, context menu, drag-to-reorder, now-playing page with a rotating vinyl, queue popup.
- Tray resident, auto-start on boot, auto-launch when the game starts.

## Screenshots

| Playlist | Settings |
|---|---|
| ![playlist](docs/ui-preview.png) | ![settings](docs/ui-settings.png) |

| Now playing | Training / calibration |
|---|---|
| ![now playing](docs/ui-nowplaying.png) | ![training](docs/ui-train.png) |

## Quick start (from source)

```powershell
git clone <this-repo>
cd NTE-AutoMusic

python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt

python run.py
```

### Build a standalone exe

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
# output: dist\NTE-AutoMusic\NTE-AutoMusic.exe  (onedir; the folder is the portable app)
```

## Usage

1. Drop your music into `Music\` (or set a folder in Settings)
2. Launch the game and sit inside a car (the dashboard appears)
3. Open the **Training** page → **one-click auto-calibration**
   (required once per resolution/quality; different graphics settings need their own templates)
4. From then on: get in the car → music starts; get out → fades out

> The repository ships **no game screenshots and no templates** (copyright), so you have to
> calibrate once on your own machine. Calibration simply captures a few frames of your game
> and synthesises the templates automatically.

## How detection works

```
Screen capture (DXGI Desktop Duplication, falls back to GDI / mss)
        ↓ resize to 1280 px wide
Multi-checkpoint template matching (grayscale / Canny edge / high-pass)
   · dashboard              weight 1
   · safety hint text       weight 2
   · in-car music bar       weight 1
   · right-side prompts     weight 3  (single hit can decide)
        ↓ weighted vote ≥ required_weight
"in car" → start playback
        ↓ N consecutive misses + buffer
"out of car" → fade out and stop
```

Each checkpoint can carry **multiple resolution variants** (different template widths),
so 1280 / 1920 / 2560 all work.

## Project layout

```
src/nte_music/
├─ __main__.py      entry point, CLI, watch mode, single instance
├─ app.py           application wiring, config, actions
├─ ui.py            Tkinter UI (playlist / settings / training / log)
├─ capture.py       screen capture (DXGI → GDI → mss)
├─ detector.py      template matching
├─ checkpoints.py   checkpoint definitions and template loading
├─ training.py      sample store, evaluation, template synthesis
├─ engine.py        state machine: driving detection → playback control
├─ player.py        pygame player (fade in/out, seek)
├─ playlist.py      playlists and play modes
├─ nowplaying.py    now-playing page (rotating vinyl + lyrics)
├─ queuepanel.py    queue popup
├─ tray.py          native Shell_NotifyIcon tray
├─ autostart.py     autostart (registry / scheduled task)
├─ lyrics.py        lyric parsing (LRC / embedded / NetEase JSON)
├─ trackinfo.py     tags, covers, mojibake repair
├─ render.py        antialiased icon rendering
├─ shortcuts.py     hotkey definitions and matching
└─ winutil.py       Win32 helpers (windows, processes, integrity)
```

## Tests

```powershell
.\.venv\Scripts\python.exe tests\test_checkpoints.py   # 36 checks: detection / voting / thresholds
.\.venv\Scripts\python.exe tests\test_training.py      # 15 checks: evaluation / synthesis
.\.venv\Scripts\python.exe tests\test_player.py        # 9 checks: play / pause / fade
.\.venv\Scripts\python.exe tests\ui_smoke.py           # UI smoke test (incl. tray self-check)
```

## Known limitations

- **Windows only** (DXGI / Win32 / Tkinter)
- Detection depends on templates; changing resolution or graphics quality requires re-calibration
- The exe is not code-signed, so Windows SmartScreen / antivirus may warn on first run
- Tray icons are owned by Explorer: if `explorer.exe` runs elevated in your system, a normal-privilege
  process is rejected (`Shell_NotifyIcon` error 5). Run the app as administrator in that case

## Disclaimer

- Personal hobby project, **not affiliated** with *Neverness to Everness* or its developers/publishers
- Does not modify, inject into, or read the game's files or memory — only screen capture + local playback
- This repository contains **no game assets, screenshots or templates** (please calibrate your own)
- This repository contains **no music files**
- Follow the game's terms of service and your local laws. Use at your own risk

## License

[MIT](LICENSE) for the code. Third-party dependencies keep their own licenses.
