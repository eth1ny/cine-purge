<div align="center">

<img src="static/logo.jpg" width="88" height="88" alt="Cine-Purge Logo" />

# Cine-Purge

**Local-First Cloud Drive Media Rating & Cleanup Tool**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Web%20App-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Privacy](https://img.shields.io/badge/Data-100%25%20Local-10B981?style=flat-square)](#)

[简体中文](README.md) · [English](README.en.md)

</div>

---

**Cine-Purge** is a local-first web application that connects to your **AList** instance (or reads an exported directory tree) to scan cloud-drive media files, match them against **IMDb** and **Douban** ratings, and help you safely identify low-rated large files to reclaim storage space.

> **Privacy & Safety First**: All scan indexes, offline rating databases, and optional API keys / cookies are stored **100% locally in `data/`** and never sent to any third-party cloud. Scanning is strictly read-only; files are only moved to quarantine or deleted when you explicitly select and confirm them.
<img width="1460" height="820" alt="cine-purge" src="https://github.com/user-attachments/assets/bb85a7aa-05d7-4066-8b3d-bfe006cd8afc" />

## ✨ Key Features

- **AList & Offline Tree Support**: Works with major cloud drives mounted in your AList server (Baidu Netdisk, Aliyun Drive, Quark, 115, Tianyi Cloud, Thunder/Xunlei, UC Drive, Lanzou, PikPak, Google Drive, OneDrive, etc.), or from a locally exported directory tree file.
- **Smart Episode Grouping**: Automatically collapses sequential episode files (`01/02/03`, `S01E01`, etc.) in the same folder into a single TV series entry.
- **Dual-Platform Rating View**: Displays both **IMDb** and **Douban** ratings with independent toggles, flexible sorting (rating, file size, release year), and threshold filtering.
- **Fast Offline IMDb Index**: One-click download and SQLite indexing of IMDb's official public datasets for near-instant local matching across tens of thousands of files.
- **Three-Layer Title Recognition**:
  1. Rule-based release-tag cleanup, multilingual extraction, and pinyin/mixed-pinyin matching;
  2. Secondary enrichment via Wikipedia/Wikidata bridging and optional TMDB / OMDb APIs;
  3. Optional OpenAI-compatible LLM fallback for heavily obfuscated filenames.
- **Safe Quarantine Workflow**: Export candidate lists to CSV/Markdown, move unwanted items to `/_cine_purge_trash` on the drive first, and permanently delete only after review.

---

## 🚀 Beginner Quick Start

### 1. Prerequisites

- **Python 3.10+**: Download from [python.org](https://www.python.org/downloads/). On Windows, make sure to check **`Add python.exe to PATH`** during installation.
- **AList (for live drive scanning)**: See the [AList GitHub](https://github.com/AlistGo/alist) or [AList Documentation](https://alistgo.com/) to set up AList and mount your cloud drives. Make sure your AList instance is running, and have your **AList server URL** and credentials/token ready. *(Alternatively, you can import a local directory tree text export without connecting AList.)*

### 2. Installation

```bash
git clone https://github.com/eth1ny/cine-purge.git
cd cine-purge

python -m venv .venv
# Windows (PowerShell):
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 3. Launch

```bash
python main.py
```

Open the local URL printed in the terminal (by default `http://127.0.0.1:8765`) in your browser.

### 4. Step-by-Step Usage

1. **Connect AList or Import Tree**: Open **Settings** → **AList Login** and enter your AList server URL and credentials/token (or use **Import Tree**).
2. **Build Local IMDb Index (Recommended)**: Inside **Settings**, click **Build Index** once so bulk scans resolve IMDb titles locally in seconds. Optionally add TMDB, OMDb, Douban Cookie, or an OpenAI-compatible API key for secondary enrichment.
3. **Pick a Folder & Scan**: Click **Select Path & Scan**, navigate to the folder you want to inspect, and start scanning.
4. **Review & Quarantine**: Sort by rating, size, or year, check the items you no longer want, and click **Move to Quarantine** (`_cine_purge_trash`) before deciding on permanent deletion.

---

## 📁 Project Structure

```text
cine-purge/
├── main.py                  # Entry point (Uvicorn local server)
├── requirements.txt         # Python dependencies
├── cine_purge/
│   ├── server.py            # FastAPI routes & background scan tasks
│   ├── alist_client.py      # Read-only AList API client & folder grouping
│   ├── title_parser.py      # Multilingual & pinyin filename parser
│   ├── tree_parser.py       # Offline directory tree parser
│   ├── db.py                # Local SQLite storage (data/)
│   └── ratings/             # IMDb offline index, Douban, TMDB, Wiki & AI fallback
├── static/
│   └── index.html           # Single-file Liquid Glass frontend UI
└── tests/
    └── test_core.py         # Unit & API tests
```
