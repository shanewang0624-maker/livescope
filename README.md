# 观播台 · LiveScope

> ## ⚠️ 严禁商业用途
>
> 本项目**仅供个人学习、研究与内部测试**。**严禁任何形式的商业使用、二次打包分发、付费转售**。
> 使用、复制、修改本仓库代码即视为同意 [LICENSE](./LICENSE) 全部条款。

面向抖音直播场景的**本地桌面监控台**：一个窗口里同时看直播画面、实时弹幕、小黄车商品与实时话术，数据全部落在本机，不上传任何服务器。

![主界面](./docs/screenshot.png)

---

## 这是什么

一个 Electron 风格的本地桌面应用，但用的是 **Python + WebView2** 的轻量组合：

- **不依赖云端**：后端跑在本机 `127.0.0.1:18766`，数据存 `%LOCALAPPDATA%\LiveScope\`
- **零环境依赖**：发行版内置 Python 运行时与带网络的 FFmpeg，解压即用
- **只读采集**：通过本机 Chrome + Playwright 读取公开直播间页面，不注入、不发送任何内容

### 功能

| 模块 | 说明 |
| --- | --- |
| 直播状态 | 房间在线/下播、实时在线人数、直播标题与封面 |
| 实时弹幕 | WebSocket 直连弹幕流，虚拟滚动，支持关键词高亮与吸底 |
| 小黄车 | 在售商品列表、价格、库存、商品图，支持导出 |
| 实时话术 | 抓取音频流 → 本地 ASR 转写，滚动显示成交话术（延迟约 1 秒） |
| 历史与报表 | 场次归档、弹幕/商品导出为 Excel/CSV |
| 自动更新 | 顶栏版本胶囊，检查 → 下载 → SHA256 校验 → 重启替换 |

---

## 技术栈

| 层 | 选型 |
| --- | --- |
| 桌面壳 | `pywebview`（Windows 上走 WebView2 / Edge Chromium） |
| 后端 | Python 3.13 · `aiohttp`（HTTP + SSE 推送） |
| 前端 | React 18 · TypeScript · Vite · Tailwind CSS · `react-virtuoso` |
| 采集 | Playwright 连接本机 Chrome（CDP），读取直播间 DOM 与 WebSocket |
| 音频/ASR | FFmpeg 拉流 → `faster-whisper`（主环境）／Qwen3-ASR（外部子进程，可选） |
| 授权 | Ed25519 离线验签，一机一码，无需联网校验 |
| 分发 | GitHub Releases + `manifest.json` 自动更新 |

---

## 目录结构

```
livescope-desktop/
├─ backend/                 # aiohttp 服务、数据层、授权与更新
│  ├─ server.py             # HTTP 路由与 SSE 流
│  ├─ engine_host.py        # 引擎装配层（FFmpeg 探测、运行时环境注入）
│  ├─ license.py            # Ed25519 授权校验（只有公钥）
│  ├─ license_pubkey.py     # 硬编码公钥，可安全公开
│  ├─ updater.py            # manifest 拉取、下载、SHA256、替换重启
│  ├─ paths.py              # 数据目录与用户配置
│  └─ engines/              # 采集/弹幕/商品/录音/ASR/报表等业务引擎
├─ desktop/
│  ├─ main.py               # 桌面入口：后台起后端 + 打开 WebView 窗口
│  └─ updater_worker.py     # 独立进程完成文件替换（主进程退出后运行）
├─ frontend/                # React + Vite 前端
├─ tools/
│  ├─ build_release.py      # 一键打包：Embedded Runtime + 首装包 + 增量包 + manifest
│  ├─ publish_release.py    # 通过 GitHub REST API 发布 Release
│  └─ ghnet.py              # 网络适配（代理/直连自动探测）
└─ VERSION                  # 当前版本号，前端顶栏显示用
```

---

## 本地开发

### 环境要求

- Windows 10/11（WebView2 Runtime 通常已预装）
- Python 3.11+（开发用 3.13）
- Node.js 18+
- 本机安装 Google Chrome（采集依赖真实浏览器环境）
- FFmpeg **必须带网络协议支持**（`ffmpeg -protocols` 输出含 `http`/`https`）
  > 很多裁剪版 FFmpeg 编译时带 `--disable-network`，拉不了直播流，这是最常见的坑。
  > 程序会自动探测并优先使用包内/指定路径的合格 FFmpeg，也可用环境变量显式指定：
  > `set LIVESCOPE_FFMPEG=D:\Tools\ffmpeg\ffmpeg.exe`

### 启动

```bash
# 1. 后端依赖
pip install aiohttp pywebview cryptography playwright faster-whisper

# 2. 前端构建
cd frontend && npm install && npm run build && cd ..

# 3. 启动桌面壳（会自动拉起 18766 后端并打开窗口）
python desktop/main.py
```

只调后端时可单独运行，然后用浏览器访问 `http://127.0.0.1:18766/`。

### 调试用环境变量

| 变量 | 作用 |
| --- | --- |
| `LIVESCOPE_FFMPEG` | 指定 FFmpeg 可执行文件路径 |
| `LIVESCOPE_REMOTE_DEBUG_PORT` | 给 WebView2 开 CDP 调试端口（截图/自动化用） |
| `LIVESCOPE_UPDATE_URL` | 覆盖更新源（指向本地 `manifest.json` 便于演练） |
| `LIVESCOPE_MIRROR_PREFIX` | GitHub 加速前缀，如 `https://ghfast.top/` |

### 数据目录

默认在 `%LOCALAPPDATA%\LiveScope\`，但可以用 `config.json` 的 `data_root`
把数据整体搬到别的盘（C 盘只留这个几百字节的配置文件）：

```jsonc
{
  "asr_workers": 1,
  "mirror_prefix": "",
  "release_repo": "",
  "data_root": "F:\\LiveScopeData"   // 留空 = %LOCALAPPDATA%\LiveScope
}
```

```
F:\LiveScopeData\                 ← data_root 指向的位置
├─ chrome-profile\                # 抖音登录态（约 560 MB）
├─ data\
│   ├─ livescope.db               # 话术 / 弹幕 / 场次 / 商品
│   └─ media\<场次>\<商品>.webp    # 商品图原图（约 1.6 GB）
├─ updates\                       # 更新包与备份
└─ tmp\                           # 音频切片（转写后即删）
```

命令行迁移（会自动备份、校验文件数与字节数）：

```bash
python tools/move_data_root.py --target F:\LiveScopeData --dry-run
python tools/move_data_root.py --target F:\LiveScopeData
```

> **商品图存原图**：抖音 CDN 用 `~tplv-resize:200:0` 控制出图尺寸，程序会把它
> 换成 `~tplv-resize:0:0` 取原图（实测 2324×2324 / 约 130 KB），而不是 200px 缩略图。

> 升级只替换程序文件，**不会**触碰上述目录。

### 从旧版迁移历史数据

旧版「抖音直播监控台」的场次与商品可以迁进来（只迁三张表，不动弹幕/话术/录像，旧库全程只读）：

```bash
# 先看会迁多少
python tools/migrate_legacy_products.py --dry-run

# 真跑（自动备份目标库到 %LOCALAPPDATA%\LiveScope\backup\）
python tools/migrate_legacy_products.py

# 只迁某个时间段 / 某些房间
python tools/migrate_legacy_products.py --since 2026-11-01
python tools/migrate_legacy_products.py --rooms <room_id>,<room_id>
```

迁移是幂等的，可反复跑；商品图由后台循环按「最近场次优先」逐张补齐。

---

## 打包与发布

```bash
# 构建 vX.Y.Z：产出首装包 + 增量包 + manifest.json
python tools/build_release.py --version 0.1.4 --repo <owner>/livescope-releases

# 发布到 GitHub Release（需 GH_TOKEN，Contents: Read and write）
python tools/publish_release.py --repo <owner>/livescope-releases --version 0.1.4 \
  --app dist_release/livescope-app-v0.1.4.zip \
  --manifest dist_release/manifest.json \
  --setup dist_release/LiveScope-Setup-v0.1.4.zip
```

产物说明：

| 文件 | 用途 |
| --- | --- |
| `LiveScope-Setup-vX.Y.Z.zip` | 首次安装用，含 Embedded Python 运行时与内置 FFmpeg（约 94 MB） |
| `livescope-app-vX.Y.Z.zip` | 自动更新用，只含 `app/`（约 0.26 MB） |
| `manifest.json` | 版本、下载地址、SHA256、最低支持版本 |

客户端读取的永久地址：
`https://github.com/<owner>/livescope-releases/releases/latest/download/manifest.json`

---

## 授权说明

授权采用 **Ed25519 离线验签**，一机一码：

- 客户端只内置**公钥**（`backend/license_pubkey.py`），只能验签、无法签发
- 机器码由本机硬件信息派生，激活弹窗内可一键复制
- 授权码与机器码绑定，**更新软件不会丢失授权**
- 私钥与签发工具（`tools/keygen.py`）**不在本仓库**，仅发行方持有

---

## 免责声明

本项目通过自动化方式读取**公开可见**的直播页面数据，仅用于个人学习与研究：

- 与抖音及其关联方无任何关系，不代表其立场
- 请遵守目标平台的服务条款，控制访问频率，**不得用于爬取、存储或传播他人隐私数据**
- 因使用本项目产生的任何法律责任与后果，由使用者自行承担

---

## 相关仓库

- **发布仓库（下载安装包）**：https://github.com/shanewang0624-maker/livescope-releases

---

<p align="center"><sub>仅供个人学习与内部测试 · 严禁商业用途及二次分发</sub></p>
