# Cine-Purge

基于本地 **AList** 的网盘低分影视资源辅助清理工具（Local Web App）。  
所有扫描索引、离线评分库与可选配置（Cookie / API Key）均**仅保存在本地 `data/` 目录**，绝不上传云端。

## 核心特性

- **多网盘只读扫描**：通过本地 AList（`http://localhost:5244`）遍历网盘目录，也支持导入百度网盘导出的目录树文本。
- **剧集智能合并**：自动识别同目录连续剧集（`01/02/03`、`S01E01`、`第X集`），整部剧汇总为一条，避免逐集勾选。
- **IMDb + 豆瓣双平台查分**：
  - 支持一键下载构建 **IMDb 官方离线索引**（`title.basics.tsv.gz` + `title.ratings.tsv.gz`），万级文件扫描毫秒级匹配。
  - 支持 IMDb / 豆瓣独立开关，双开时按 `60% 豆瓣 + 40% IMDb` 隐形加权排序。
  - 按上映年份分级提示（`< 2010` 白色不建议轻删、`2010–2019` 黄色可清理、`>= 2020` 红色建议清理）。
- **三层通用识别引擎**：
  1. 本地多语种解析 + 拼音/中拼混杂匹配（`pypinyin`）+ 严格年份校验；
  2. 未识别条目二次补全（Wikipedia / Wikidata 桥接 + IMDb 中文检索 + 可选 TMDB / OMDb）；
  3. 可选 OpenAI 兼容 AI 辅助解析兜底。
- **安全清理流程**：支持导出 CSV / Markdown 清单，优先移入网盘 `/_cine_purge_trash` 隔离区，确认无误后再彻底删除。

## 快速开始

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
python main.py
```

启动后在浏览器访问 `http://127.0.0.1:8765` 即可使用。
