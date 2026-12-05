# Redroid Facebook Multi-Account & Automation Manager (`my-manager.v2`)

A high-performance system for managing Facebook accounts using containerized Android instances (**Redroid**) via Docker, ADB, and UIAutomator2 — controllable via both a **Typer CLI** and a **Tauri v2 + React Desktop App** backed by a **FastAPI Sidecar**.

---

## Key Features & Architecture

- **Native Android Runtime**: Runs Facebook's official Android app (`com.facebook.katana` / `com.facebook.lite`) inside isolated Redroid Docker containers.
- **Hardware Device Fingerprint Generator**: Generates realistic Android device profiles (`build.prop` parameters, Android ID, IMEI, MAC Address, Serial, Resolution/DPI) per account.
- **Isolated Network per Container**: Routes each Redroid instance through a dedicated rotating HTTP proxy (`proxyxoay.shop`) via Android Global HTTP Proxy.
- **CRM Product Sync & Gemini AI**: Synchronizes real-estate listings and images from `crm_server_url` (`src/products/`), applies Pillow watermarks, and rewrites posts with Google Gemini AI.
- **Unified Automation Engine**:
  - `session_runner.py` + `execution_service.py` + `JobRunner`: Shared proxy lease, Redroid lifecycle, cooperative cancellation, and guaranteed cleanup.
  - Facebook actions (`src/automation/facebook/actions/` + shared `ui/`): Login + 2FA TOTP, Feed Scroll, Single Listing, Group Share, Marketplace Share, Discussion Group, Join Group, Reel Interactions, Check Login / Group Limit.
- **Dual Interface**:
  - **CLI Suite**: `python main-cli.py` (`typer` + `rich`).
  - **Desktop App**: `desktop/` (Tauri v2 Rust shell + React 18 + SSE live monitor + Scrcpy control).

---

## Quick Start

### 1. Prerequisites
- Docker, ADB (`android-platform-tools`), and `scrcpy`
- Conda environment `my-manager.v2` (Python 3.10+)

### 2. Install Python Dependencies
```bash
pip install -r requirements.txt
```

### 3. Common Commands
```bash
# Account management
python main-cli.py account list
python main-cli.py account add --uid "61599900011122" --password "SecretPass123" --two-fa "JBSWY3DPEHPK3PXP"

# Redroid container management
python main-cli.py redroid create --uid "61599900011122"
python main-cli.py redroid list
python main-cli.py redroid stop --all

# Automation & Daily Rotation
python main-cli.py run action --action login --uids "61599900011122"
python main-cli.py run daily-rotation --dry-run

# Start FastAPI Sidecar manually (or launch desktop app)
python main-cli.py api --port 8765

# Run test suite
python -m pytest
```

---

## Portable Data Migration (AppImage & macOS `.app`)

Because the Desktop binary (`AppImage` on Linux, `.app`/`.dmg` on macOS) does **not** bundle `data/` or `manager.db`, use `scripts/migrate_data.py` when moving the app to a new folder or machine:

### 1. Export from Old Workspace
```bash
# Export manager.db, crm_dev.db, and logos/
python scripts/migrate_data.py export -o my_manager_export.tar.gz

# Optional: also include APKs and/or 11GB+ container volumes
python scripts/migrate_data.py export -o my_manager_export.tar.gz --include-apks --include-containers
```

### 2. Import on Linux (AppImage)
```bash
python scripts/migrate_data.py import my_manager_export.tar.gz \
  --target-dir /path/to/new-workspace \
  --appimage "/path/to/My Manager v2_2.0.0_amd64.AppImage"

# Launch via generated helper (sets MY_MANAGER_BASE_DIR automatically)
/path/to/new-workspace/run-appimage.sh
```

### 3. Import & Run on macOS (`.app` / `.dmg`)
1. Ensure Conda env `my-manager.v2`, `android-platform-tools`, `scrcpy`, and Lima VM (`mm-start`) are ready (see [docs/DESKTOP_BUILD.md](docs/DESKTOP_BUILD.md)).
2. Copy the repo (`main-cli.py`, `src/`, `scripts/`) and `my_manager_export.tar.gz` to your macOS directory, then run import:
   ```bash
   conda activate my-manager.v2
   python scripts/migrate_data.py import my_manager_export.tar.gz --target-dir /path/to/my-manager.v2
   ```
   *(If containers live inside a custom path or Lima VM mount, pass `--containers-dir /path/to/containers`.)*
3. Launch the macOS `.app` pointing to that workspace:
   ```bash
   # Option A: Launch from Terminal with MY_MANAGER_BASE_DIR
   MY_MANAGER_BASE_DIR=/path/to/my-manager.v2 open -a "/Applications/My Manager v2.app"

   # Option B: Persist MY_MANAGER_BASE_DIR for Finder / Spotlight launches
   launchctl setenv MY_MANAGER_BASE_DIR /path/to/my-manager.v2
   ```

---

## Project Structure

```text
my-manager.v2/
├── main-cli.py                   # CLI entrypoint
├── pyproject.toml                # Project & pytest/ruff configuration
├── requirements.txt              # Python dependencies
├── redroid.yaml                  # Lima VM config for macOS
├── docs/                         # Detailed documentation
│   ├── CLIDOCS.md
│   ├── CLITESTS.md
│   ├── DESKTOP_BUILD.md
│   └── SPEC.md
├── data/                         # Runtime DBs, APKs, containers, CRM cache & UI dumps (gitignored)
├── logs/                         # Runtime & sidecar logs
├── scripts/                      # Standalone cron / CLI runner scripts
├── desktop/                      # Tauri v2 + React Desktop App
├── tests/                        # Unit & integration tests + XML fixtures
└── src/
    ├── core/                     # Constants, device templates, fingerprint, logger, models
    ├── db/                       # SQLite WAL connection & repositories
    ├── redroid/                  # Docker lifecycle (manager, apk_installer, device_tweaks, scrcpy, layout)
    ├── products/                 # CRM sync, Vietnamese listing formatter & Pillow watermark
    ├── diagnostics/              # UI hierarchy dumper & error snapshots (data/dumps/)
    ├── ai/                       # Gemini AI service & prompts
    ├── proxy/                    # Rotating proxy API pool
    ├── services/                 # Redis tracker & compatibility shims
    ├── utils/                    # TOTP 2FA helper
    ├── api/                      # FastAPI Sidecar & SSE event bus
    ├── automation/               # Session runner, JobRunner, DailyRotation, FB router/ui/actions
    └── cli/                      # Typer CLI subcommands
```

---

## Documentation
- CLI Reference: [docs/CLIDOCS.md](docs/CLIDOCS.md)
- CLI Action Tests: [docs/CLITESTS.md](docs/CLITESTS.md)
- Desktop Build Guide: [docs/DESKTOP_BUILD.md](docs/DESKTOP_BUILD.md)
- Desktop Architecture Spec: [docs/SPEC.md](docs/SPEC.md)
