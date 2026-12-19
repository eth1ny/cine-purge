<div align="center">

<img src="static/logo.jpg" width="88" height="88" alt="Cine-Purge Logo" />

# Cine-Purge

**本地优先的网盘低分影视资源辅助清理工具**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Web%20App-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Privacy](https://img.shields.io/badge/Data-100%25%20Local-10B981?style=flat-square)](#)

[简体中文](README.md) · [English](README.en.md)

</div>

---

**Cine-Purge** 是一个运行在你自己电脑上的本地 Web 应用。它通过连接你部署好的 **AList** 服务（或导入网盘目录树），自动识别电影与剧集名称，并结合 **IMDb** 与 **豆瓣** 的公开评分，帮你快速找出占空间又不想留的低分影视文件。

> **隐私与安全承诺**：所有文件索引、离线评分库以及可选的 API Key / Cookie **全部保存在本地 `data/` 目录**，绝不上传云端。扫描过程为纯只读操作，只有当你主动勾选并确认时，才会将文件移入网盘隔离区或删除。
<img width="1460" height="820" alt="cine-purge" src="https://github.com/user-attachments/assets/eb53bcb9-57fe-4204-83f3-06f6896a0dfa" />

## ✨ 核心亮点

- **多网盘统一管理**：借助 AList 挂载主流网盘（百度网盘、阿里云盘、夸克网盘、115 网盘、天翼云盘、迅雷网盘、UC 网盘、蓝奏云、PikPak、Google Drive、OneDrive 等），也支持直接导入网盘导出的本地目录树文件。
- **剧集智能合并**：自动识别同目录下命名规律的连续剧集（如 `01 / 02 / 03`、`S01E01`、`第X集`），将整部剧汇总为一条，无需一集一集手动勾选。
- **双平台评分参考**：同时展示 **IMDb** 与 **豆瓣** 评分，支持单独开启或关闭任意一个平台，也支持按评分、体积、年份排序及阈值筛选。
- **本地极速离线库**：支持在界面内一键下载构建 IMDb 官方离线索引，上万条文件扫描可在数秒内完成。
- **三层通用片名识别**：
  1. 自动清洗压制组/分辨率等杂乱后缀，支持中英日多语种片名、纯数字片名以及拼音/中拼混杂命名识别；
  2. 对未识别条目提供二次补全（Wikipedia / Wikidata 桥接与可选 TMDB / OMDb API）；
  3. 支持可选配置 OpenAI 兼容的 AI 模型，用于极少数疑难命名文件的语义解析兜底。
- **安全隔离机制**：支持导出 CSV / Markdown 清单，清理时优先将文件移入对应网盘根目录下的 `_cine_purge_trash` 隔离文件夹，确认无误后再彻底删除。

---

## 🚀 小白零基础使用教程

### 第一步：准备基础环境

1. **安装 Python（3.10 或更高版本）**
   - 前往 [Python 官网](https://www.python.org/downloads/) 下载安装。
   - **Windows 用户注意**：安装界面最下方务必勾选 **`Add python.exe to PATH`**。
2. **准备 AList（如果你要在线扫描网盘）**
   - 前往 [AList GitHub](https://github.com/AlistGo/alist) 或 [AList 官方文档](https://alistgo.com/zh/) 了解安装与挂载网盘教程。
   - 确保你的 AList 已经在本地或局域网正常运行，并在 AList 中挂载好了需要清理的网盘。
   - 记住你的 **AList 访问地址**、登录账号密码（或 Token）。
   - *提示：如果暂不想连接 AList，也可以直接用网盘自带的“导出目录树”功能生成 `.txt` 文件后导入。*

### 第二步：下载项目并安装依赖

打开终端（Windows 可在项目文件夹空白处右键 → **在终端中打开**，macOS/Linux 打开 Terminal）：

```bash
# 1. 克隆仓库到本地
git clone https://github.com/eth1ny/cine-purge.git
cd cine-purge

# 2. 创建并激活虚拟环境（推荐）
python -m venv .venv
```

激活虚拟环境：
- **Windows (PowerShell)**：
  ```powershell
  .\.venv\Scripts\Activate.ps1
  ```
- **macOS / Linux**：
  ```bash
  source .venv/bin/activate
  ```

安装所需依赖：
```bash
pip install -r requirements.txt
```

### 第三步：启动 Cine-Purge

在已激活虚拟环境的终端中运行：

```bash
python main.py
```

看到终端提示服务启动后，打开浏览器访问终端中输出的本地地址（默认 `http://127.0.0.1:8765`）。

### 第四步：界面操作 4 步走

1. **连接数据源**
   - 点击右上角 **「设置」** → **「AList 登录」**，填入你的 AList 服务地址和账号密码（或 Token）。
   - 或者点击 **「导入目录树」**，填入本地导出的目录树文件路径。
2. **构建本地 IMDb 离线库（强烈推荐）**
   - 在 **「设置」** 弹窗中点击 **「构建索引」**，等待下载和建库完成（仅需一次，之后扫描几乎零等待）。
   - *可选*：如需提高冷门片或豆瓣查分覆盖率，可在同一弹窗中按内置教程选填 TMDB Key、OMDb Key、豆瓣 Cookie 或 AI 接口。
3. **选择目录并扫描**
   - 点击右上角 **「选择路径并扫描」**，逐级点选你想检查的具体文件夹后开始扫描。
   - 扫描完成后，可点击「补全豆瓣」或设置中的「二次补全」进一步补充缺失条目。
4. **筛选与安全清理**
   - 顶部可按 **路径 / 排序方式（评分、体积、年份）/ 评分阈值** 快速筛选，点击行内 **片名与年份** 可直接复制搜索文本。
   - 勾选不需要的影视条目后，点击底部悬浮栏的 **「移入隔离区」**，去网盘 `_cine_purge_trash` 确认无误后再决定是否彻底删除。

---

## 📁 项目结构

```text
cine-purge/
├── main.py                  # 启动入口（Uvicorn 本地服务）
├── requirements.txt         # Python 依赖列表
├── cine_purge/
│   ├── server.py            # FastAPI 路由与后台扫描任务
│   ├── alist_client.py      # 只读 AList 接口封装与剧集文件夹合并
│   ├── title_parser.py      # 多语种与拼音片名解析器
│   ├── tree_parser.py       # 离线目录树文本解析器
│   ├── db.py                # 本地 SQLite 存储（data/）
│   └── ratings/             # IMDb 离线索引、豆瓣、TMDB、Wiki 与 AI 兜底
├── static/
│   └── index.html           # 单文件 Liquid Glass 前端界面
└── tests/
    └── test_core.py         # 单元测试与接口测试
```
