# 发布到 GitHub 的步骤

## Publishing to GitHub (English summary)

`github-repo\` is a ready-to-publish repository (no `git` / `gh` needed to prepare it).
Pick whichever is easier:

1. **Web upload** — <https://github.com/new> → name `NTE-AutoMusic`, Public, no README →
   "uploading an existing file" → drag everything **inside** `github-repo\` → Commit.
2. **Git CLI** — install Git, then:
   `git init && git add . && git commit -m "init" && git branch -M main`,
   `git remote add origin <url>`, `git push -u origin main`.
3. **GitHub Desktop** — Add local repository → Publish repository.

After uploading:
- Description: `Auto-play local music while driving in Neverness to Everness — pure screen capture, no injection`
- Topics: `python` `tkinter` `pygame` `screen-capture` `template-matching` `windows`
- Put the portable zip (≈175 MB) under **Releases**, never commit it into git
- The repo intentionally contains **no game assets and no music files**

---

> 这台机器**没有安装 git / gh**，所以仓库已经整理好放在 `github-repo\` 目录里，
> 你任选下面一种方式上传即可。

---

## 准备：仓库里有什么

```
github-repo\
├─ README.md            项目介绍（已写好，含截图、原理、免责声明）
├─ LICENSE              MIT
├─ .gitignore           已排除 data/、Music/、assets 原图、releases
├─ 部署文档.md          面向普通用户的部署/排错手册
├─ CHANGELOG.md         版本历史
├─ requirements.txt
├─ run.py / build.ps1 / NTE-AutoMusic.spec
├─ check_tray.* / unlock.* / 加入杀软白名单.txt
├─ src\nte_music\       25 个模块，约 8300 行
├─ tests\               12 个测试脚本
├─ tools\               图标/预设/示例音频生成脚本
├─ assets\              占位图标（原美术图未包含，版权原因）
└─ docs\                6 张界面截图
```

**特意没有包含**：`data\`（配置/日志/训练样本）、`Music\`（音乐版权）、
游戏截图与模板（游戏素材版权）、`dist\`、`backups\`。

---

## 方式一：网页上传（零安装，最省事）

1. 打开 <https://github.com/new>
2. Repository name 填 `NTE-AutoMusic`，选 **Public**，**不要**勾选 "Add a README file"
3. 创建后点 **uploading an existing file**
4. 把 `github-repo\` 里的**所有内容**（不是这个文件夹本身）拖进浏览器
5. Commit changes

> 注意：网页上传对文件数有限制（单次 100 个）。本项目约 90 个文件，一次能传完；
> 若提示超限，分两次：先传 `src\`，再传其余。

---

## 方式二：装 Git 后命令行推送（推荐，后续好维护）

1. 安装 Git：<https://git-scm.com/download/win>（一路默认即可）
2. 打开 PowerShell：

```powershell
cd "D:\新建文件夹 (2)\deepseek-harness\default-workspace\nte-auto-music\github-repo"

git init
git add .
git commit -m "feat: 初始版本 v0.15.4（异环车载音乐）"
git branch -M main
git remote add origin https://github.com/<你的用户名>/NTE-AutoMusic.git
git push -u origin main
```

3. 首次 push 会要求登录：用 **Personal Access Token**（GitHub → Settings →
   Developer settings → Personal access tokens → Tokens (classic) → 勾 `repo`），
   或安装 GitHub CLI 后 `gh auth login`。

---

## 方式三：GitHub Desktop（图形化）

1. 安装 <https://desktop.github.com/>
2. File → Add local repository → 选 `github-repo` 目录
3. 提示 "not a git repository" → 点 **create a repository**
4. Publish repository（取消勾选 "Keep this code private"）

---

## 上传后建议改的几处

1. **README 里的截图**：`docs/ui-*.png` 已经能直接显示，若想换自己的图，替换同名文件即可
2. **仓库描述 / Topics**：
   - Description：`《异环》开车自动播放本地音乐 — 纯屏幕识别，不注入游戏`
   - Topics：`python` `tkinter` `pygame` `screen-capture` `template-matching` `windows` `music-player`
3. **Releases**：把便携包传到 Releases（不要提交进 git 仓库，`*.zip` 已被忽略）
   ```
   标签：v0.15.4
   附件：NTE-AutoMusic-v0.15.4-便携版-20261129.zip（174.5 MB）
   ```
   说明里务必写明：**不含游戏素材、示例音乐仅供测试**。
4. **Issue 模板**（可选）：`.github/ISSUE_TEMPLATE/bug_report.md`，让用户附上
   `data\logs\nte-automusic.log` 与 `托盘检查结果.txt`

---

## 需要我做的

- 想把 `assets` 换成通用图标 → 已经放了占位图标（唱片造型），
  运行 `tools\make_icon.py` 或直接替换 `assets\app.png` / `app.ico`
- 想加 CI（自动跑三个测试）→ 说一声，我加 `.github/workflows/tests.yml`
- 想加英文 README → 说一声，我补 `README.en.md`

---

## 已有仓库时如何更新（日常改动）

### A. 网页更新（不需要装任何东西）

1. 打开你的仓库页 → **Add file → Upload files**
2. 把 `github-repo\` 里**改动过的文件**拖进去（同名会覆盖）
   - 改代码：拖 `src\`
   - 改文档：拖 `README.md` / `CHANGELOG.md` / `部署文档.md` 等
3. 下面填一句说明（例如 `fix: 修 Alt 误判，快捷键生效`）→ **Commit changes**

> 网页上传只覆盖、不删除。要删文件得单独进文件页点删除。

### B. Git 命令行（推荐，一条命令搞定）

首次：

```powershell
winget install --id Git.Git -e --source winget      # 装 Git（一次）
cd "…\nte-auto-music\github-repo"
git init
git add .
git commit -m "feat: 初始版本 v0.16.4"
git branch -M main
git remote add origin https://github.com/<用户名>/NTE-AutoMusic.git
git push -u origin main
```

之后每次更新：

```powershell
cd "…\nte-auto-music\github-repo"
git add -A
git commit -m "fix: 快捷键 Alt 误判 / 全局键标红"
git push
```

首次 push 会弹浏览器登录 GitHub（Git Credential Manager 会自动装好并记住），
或用 Personal Access Token 当密码（GitHub → Settings → Developer settings →
Personal access tokens → Tokens (classic) → 勾 `repo`）。

### C. 用本仓库自带的 zip

`backups\NTE-AutoMusic-开源仓库-20261129.zip` 就是 `github-repo\` 的打包，
解压后内容一致，适合直接拖进网页或拷到别的机器上推。