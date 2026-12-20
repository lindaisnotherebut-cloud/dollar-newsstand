# DollarNewsstand

全景式美国社会收入阶层 Mediascape 实证模拟器。基于 U.S. Census Bureau 美国家庭年收入分位（P10 至 P99，默认 P50 中位数）与 Pew / Nielsen / Edison Research / Reuters Institute 实证受众数据，每日由 GitHub Actions 自动完成 **30 个真实视觉信源首页实景截屏（WebP）+ 39 个真实 RSS 图文与播客流抓取**，并部署至 GitHub Pages。

## 核心特性

- **开场引入落地页：** 纯黑背景 + 白色 Helvetica 居中大字申明项目初衷与社会学主旨，并附有媒介鸿沟与阶层分化核心文献（Knowledge Gap Hypothesis、Bourdieu、Currid-Halkett、Pew、Reuters Institute 等）；进入展区后点击左上角 `DollarNewsstand` 可随时返回。
- **极简暗房外壳：** 零工程冗余信息，顶部仅保留品牌标识与 9 档 US 年收入分位坐标轴（`P10 $18k` – `P99 $650k+`，默认 `P50 $81k US MEDIAN`，支持点击、`←` / `→` 方向键与 `#p90` 锚点分享）。
- **实体媒介质地桌面：** 按真实载体比例与物理边框呈现（手机、16:9 电视、桌面浏览器、平板、大报、杂志、书评、机构简报、博朗风音频机）；内部采用上半屏当日官网实景截屏 + 下半屏全量真实 RSS 图文流，点击直跳原信源网站。
- **防仓库膨胀机制：** 每日快照通过单次覆盖提交部署至独立 `gh-pages` 分支，历史二进制截屏不累积，`main` 分支永远轻量化。

## 目录结构

```text
dollar-newsstand/
├── index.html                           # 落地页 + 暗房极简前端 + 底部悬浮播放器
├── requirements.txt                     # Python 依赖（feedparser / playwright / Pillow 等）
├── data/
│   ├── manifest.json                    # 初始种子数据（首次运行 Actions 后自动替换为实时数据）
│   └── captures/                        # 云端每日生成的 WebP 网站实景截屏
├── scripts/
│   ├── sources_config.json              # 9 档分位 × 6 实体实证矩阵配置
│   └── build_snapshot.py                # 双轨抓取引擎（RSS 清洗 + Playwright 实景截屏与反爬容错）
└── .github/
    └── workflows/
        └── update-newsstand.yml         # 每日 UTC 13:00（北京时间 21:00）自动抓取并部署 gh-pages
```

## 4 步部署到全新 GitHub 仓库

### 1. 新建仓库
在 GitHub 新建一个公开仓库（Public），建议命名为 `dollar-newsstand`。

### 2. 推送源码到 main 分支
解压压缩包后，在终端**进入 `dollar-newsstand` 文件夹内部**运行（把 `<你的用户名>` 替换成你的 GitHub 用户名）：

```powershell
cd dollar-newsstand
git init -b main
git add .
git commit -m "init DollarNewsstand"
git remote add origin https://github.com/<你的用户名>/dollar-newsstand.git
git push -u origin main
```

### 3. 开启写入权限并触发首次云端抓取
1. 进入仓库 **Settings → Actions → General**，拉到底部 **Workflow permissions**，勾选 **Read and write permissions** 并点击 **Save**。
2. 点击顶部 **Actions** → 左侧选 **Update DollarNewsstand Snapshot** → 点击右侧 **Run workflow**。
3. 等待约 2–3 分钟，任务变绿后会自动生成 `gh-pages` 分支。

### 4. 开启 GitHub Pages
进入仓库 **Settings → Pages**：
- **Source：** `Deploy from a branch`
- **Branch：** 选择 **`gh-pages`**（注意不是 `main`），目录保持 `/ (root)`，点击 **Save**。

等待 1 分钟后刷新页面，即可通过 `https://<你的用户名>.github.io/dollar-newsstand/` 访问。
