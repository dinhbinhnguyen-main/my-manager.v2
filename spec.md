# Technical Specification (`spec.md`)
# Triển khai Ứng dụng Đa nền tảng Tauri v2 cho `my-manager.v2`
**(Rust Desktop Core + React/Tailwind Web UI + Python FastAPI Sidecar — Hỗ trợ macOS, Linux, Windows)**

---

## 1. Mục đích & Kết quả Đầu ra

### 1.1. Mục đích (Objectives)
1. **Thao tác trực quan 1-Click**: Thay thế hoàn toàn việc nhớ tham số dòng lệnh, chuỗi JSON trong `main-cli.py` và các script rời (`scripts/run_group_scrcpy.py`, `scripts/run_single_listing.py`, `scripts/daily_rotation.py`) bằng giao diện Desktop tập trung.
2. **Tối ưu tài nguyên phần cứng**: Sử dụng **Tauri v2** (nhân Rust + WebView gốc của hệ điều hành) tiêu thụ chỉ ~20–35 MB RAM cho giao diện, nhường tối đa RAM/CPU cho Docker Redroid và `scrcpy`.
3. **Giữ nguyên 100% lõi tự động hóa Python & An toàn SQLite**: Tận dụng toàn bộ hệ sinh thái `uiautomator2`, `FBActionRouter`, `ProxyRepository`, `V1DatabaseBridge` và `GeminiService` qua một đầu mối **Python FastAPI Sidecar** duy nhất — không viết lại nghiệp vụ sang Rust, triệt tiêu lỗi `database is locked` trên SQLite WAL.
4. **Vận hành xuyên suốt trên cả 3 hệ điều hành (`macOS`, `Linux`, `Windows`)**: Chuẩn hóa quản lý tiến trình, đường dẫn tệp, dò môi trường Conda, điều khiển cửa sổ `scrcpy` và kết nối Docker/ADB trên cả 3 nền tảng.

### 1.2. Kết quả Đầu ra (Deliverables)
- **Ứng dụng Desktop Native đa nền tảng**:
  - **macOS**: `My Manager v2.app` / `.dmg` (`WKWebView`).
  - **Linux**: `.deb` / `.AppImage` (`webkit2gtk-4.1` + System Tray AppIndicator).
  - **Windows**: `.exe` (NSIS Setup) / `.msi` (`Edge WebView2`).
- **Python FastAPI Sidecar (`src/api/`) & Background Task Engine (`src/automation/task_manager.py`)**: Hỗ trợ chạy đa luồng không chặn (non-blocking), hủy tác vụ giữa chừng (`cancel_event`) tự động tắt container & trả proxy về `available`, phát tiến trình thời gian thực qua **SSE (`/api/events/stream`)**.
- **Bộ bản vá tương thích đa nền tảng cho lõi hiện tại**: Khắc phục toàn bộ lệnh gọi đặc thù POSIX đang gây lỗi trên Windows trong `scrcpy_manager.py`, `window_layout.py` và `constants.py`.
- **Tương thích ngược 100%**: Toàn bộ lệnh CLI `python main-cli.py ...` và cronjob/Task Scheduler vẫn hoạt động song song trên cùng cơ sở dữ liệu `data/manager.db`.

---

## 2. Kiến trúc Tổng thể & Phân định Ranh giới

```mermaid
flowchart LR
    subgraph DESKTOP ["Tauri v2 Desktop App (macOS / Linux / Windows)"]
        UI["React + Vite + TypeScript + Tailwind UI"]
        RUST["Rust Core (src-tauri)"]
        TRAY["System Tray & Native OS Notification"]
    end

    subgraph SIDECAR ["Python FastAPI Sidecar (Conda: my-manager.v2)"]
        API["FastAPI REST (127.0.0.1:8765)"]
        SSE["SSE Stream (/api/events/stream)"]
        TM["BackgroundTaskManager + ExecutionService"]
        CORE["Repositories + RedroidManager + FBActionRouter + V1Bridge"]
    end

    subgraph INFRA ["Hạ tầng Thiết bị & Dữ liệu"]
        DOCKER["Docker Engine (Linux Native / macOS Lima / Windows WSL2 hoặc Remote TCP)"]
        SCRCPY["Native Scrcpy Windows (macOS / Linux / Windows)"]
        SQLITE[("SQLite WAL: data/manager.db & data/crm_dev.db")]
    end

    UI <-->|"Tauri IPC invoke()"| RUST
    RUST --- TRAY
    RUST -->|"Spawn / Healthcheck / Graceful Kill"| API
    RUST -->|"Env Check / Open Explorer-Finder"| INFRA
    UI <-->|"HTTP JSON + SSE"| API
    SSE --> UI
    API --> TM
    TM --> CORE
    CORE --> DOCKER
    CORE --> SCRCPY
    CORE --> SQLITE
```

### Quy tắc Ranh giới Trách nhiệm (Bắt buộc tuân thủ)
1. **Single Database Access Point**: Chỉ **Python Sidecar** được phép đọc/ghi `data/manager.db` và `data/crm_dev.db` thông qua `src/db/repository.py`. Tầng Rust **tuyệt đối không** mở kết nối SQLite song song.
2. **Rust Core (`desktop/src-tauri/`) chỉ đảm nhiệm**:
   - Tìm trình thông dịch Python hợp lệ theo từng OS, khởi chạy ngầm FastAPI Sidecar, kiểm tra `/api/health`, tự khởi động lại khi crash, và dọn sạch cây tiến trình con khi thoát ứng dụng.
   - Quản lý System Tray (thu nhỏ chạy ngầm khi đóng cửa sổ chính), gửi thông báo đẩy của hệ điều hành (Checkpoint, hoàn tất Batch).
   - Cung cấp tiện ích cấp hệ điều hành: kiểm tra công cụ (`docker`, `adb`, `scrcpy`, `limactl`/`wsl`), mở thư mục dữ liệu/log bằng Finder (macOS) / Explorer (Windows) / `xdg-open` (Linux).
3. **Web UI (`desktop/src/`)**: Giao diện SPA gọn nhẹ giao tiếp dữ liệu qua REST + SSE của Sidecar và gọi tiện ích hệ thống qua Tauri IPC.

---

## 3. Đặc tả Tương thích Đa nền tảng (macOS / Linux / Windows)

### 3.1. Ma trận Khác biệt Hệ điều hành

| Hạng mục | Linux (Ubuntu/Debian) | macOS (Apple Silicon / Intel) | Windows (Windows 10 / 11) |
| :--- | :--- | :--- | :--- |
| **Môi trường chạy Redroid** | Native Docker + kernel `binder_linux` | Lima Ubuntu VM (`redroid.yaml`) | **Chế độ 1**: Docker Desktop / WSL2 (kernel bật `CONFIG_ANDROID_BINDER_IPC=y`).<br>**Chế độ 2**: Kết nối Docker/ADB tới máy chủ Linux qua LAN (`DOCKER_HOST` + `REDROID_ADB_HOST`). |
| **Đường dẫn Python trong Conda** | `<conda>/envs/my-manager.v2/bin/python` | `<conda>/envs/my-manager.v2/bin/python` | `<conda>\envs\my-manager.v2\python.exe` *(không có thư mục `bin/`)* |
| **Tên file thực thi ngoại vi** | `adb`, `scrcpy`, `docker` | `adb`, `scrcpy`, `docker`, `limactl` | `adb.exe`, `scrcpy.exe`, `docker.exe`, `wsl.exe` |
| **Spawn tiến trình nền (Ẩn cửa sổ)** | `Command::new` / `start_new_session=True` | `Command::new` / `start_new_session=True` | Bắt buộc gắn cờ `CREATE_NO_WINDOW` (`0x08000000`) & `CREATE_NEW_PROCESS_GROUP` để không bung cửa sổ `cmd.exe` đen. |
| **Dừng cây tiến trình Sidecar** | `SIGTERM` -> chờ 3s -> `SIGKILL` | `SIGTERM` -> chờ 3s -> `SIGKILL` | Gửi `POST /api/system/shutdown` -> chờ 3s -> `taskkill /PID <pid> /T /F`. |
| **Lấy độ phân giải màn hình** | `xdotool` / `xrandr` | `osascript` (Finder desktop bounds) | Win32 API `ctypes.windll.user32.GetSystemMetrics(0, 1)`. |
| **Sắp xếp lại cửa sổ `scrcpy` đang mở** | `wmctrl -r ... -e ...` | `osascript` (`System Events`) | Win32 API `EnumWindows` + `GetWindowTextW` + `MoveWindow` qua `ctypes`. |
| **Đọc Clipboard máy host** | `xclip` / `wl-paste` | `pbpaste` | `powershell -NoProfile -Command Get-Clipboard` (hoặc Win32 Clipboard API). |
| **Mở thư mục Log / Dump** | `xdg-open <path>` | `open <path>` | `explorer.exe <path>` (hoặc `tauri-plugin-opener`). |
| **Giới hạn Container mặc định** | `4` | `2` | `2` (WSL2 local) hoặc cấu hình qua `settings` (`max_concurrent_containers`). |

### 3.2. Các điểm bắt buộc nâng cấp trong mã nguồn Python hiện tại để chạy trên Windows
Trước hoặc trong Giai đoạn 1, cần cập nhật 3 file lõi đang chứa lệnh phụ thuộc POSIX:

1. **`src/redroid/scrcpy_manager.py`**:
   - **Lỗi hiện tại**: Dùng `preexec_fn=os.setpgrp` khi gọi `subprocess.Popen` (ném `ValueError`/`AttributeError` ngay lập tức trên Windows), dùng `ps -eo pid,args` để tìm PID `scrcpy`, `os.kill(pid, signal.SIGTERM)` và chỉ hỗ trợ `pbpaste`/`xclip`.
   - **Cách sửa chuẩn đa nền tảng**:
     - Khi spawn `scrcpy`: Nếu `sys.platform == "win32"` dùng `creationflags=subprocess.CREATE_NEW_PROCESS_GROUP`; nếu POSIX dùng `start_new_session=True` (bỏ `preexec_fn`).
     - Khi dò PID `scrcpy` (`get_running_scrcpy_pids`): Trên Windows dùng PowerShell/CIM (`powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='scrcpy.exe'\" | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"`) hoặc đối chiếu trực tiếp từ `self._active_processes`.
     - Khi đóng `scrcpy` (`close_scrcpy`): Ưu tiên `proc.terminate()` trên đối tượng `Popen`; với PID ngoài dùng `subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"])` trên Windows và `os.kill(pid, signal.SIGTERM)` trên POSIX.
     - Bổ sung nhánh `sys.platform == "win32"` cho `get_host_clipboard()` bằng `powershell -NoProfile -Command Get-Clipboard`.

2. **`src/redroid/window_layout.py`**:
   - Bổ sung nhánh `sys.platform == "win32"` trong `get_screen_resolution()`:
     ```python
     user32 = ctypes.windll.user32
     return (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
     ```
   - Bổ sung nhánh `sys.platform == "win32"` trong `reposition_scrcpy_window(port, bounds)` dùng `ctypes.windll.user32` (`EnumWindows`, `GetWindowTextW` khớp chuỗi `str(port)`, và `MoveWindow`) — không phát sinh thêm thư viện `pywin32`.

3. **`src/core/constants.py` & Kết nối ADB/Docker từ xa**:
   - Bổ sung hằng số `REDROID_ADB_HOST = os.getenv("REDROID_ADB_HOST", "127.0.0.1")` (và đọc được từ bảng `settings`) thay vì gắn cứng `127.0.0.1` ở mọi nơi. Nhờ đó máy Windows/macOS có thể điều khiển Redroid chạy trên WSL2 cục bộ (`127.0.0.1`) **hoặc** điều khiển dàn Redroid chạy trên máy chủ Linux rời trong mạng LAN chỉ bằng cách đổi cấu hình trên UI.
   - Mọi thao tác đường dẫn trong `src/` bắt buộc dùng `pathlib.Path`, chuyển sang chuỗi POSIX (`Path.as_posix()`) khi trả URL ảnh qua API.

### 3.3. Thuật toán Tự động Dò tìm Python Conda trong Rust (`sidecar.rs`)
Khi ứng dụng Tauri khởi động, nhân Rust dò tìm trình thông dịch Python theo thứ tự ưu tiên:
1. Biến môi trường `MY_MANAGER_PYTHON` hoặc đường dẫn người dùng đã lưu trong cấu hình local của Tauri.
2. Biến môi trường `CONDA_PREFIX` (nếu mở từ môi trường đã kích hoạt sẵn).
3. Quét danh sách thư mục Conda phổ biến theo từng hệ điều hành cho môi trường `my-manager.v2`:
   - **macOS**:
     - `~/miniconda3/envs/my-manager.v2/bin/python`
     - `~/anaconda3/envs/my-manager.v2/bin/python`
     - `/opt/homebrew/Caskroom/miniconda/base/envs/my-manager.v2/bin/python`
     - `/Volumes/*/miniconda3/envs/my-manager.v2/bin/python` *(hỗ trợ ổ gắn ngoài như `/Volumes/KINGSTON/miniconda3/...`)*
   - **Linux**:
     - `~/miniconda3/envs/my-manager.v2/bin/python`
     - `~/anaconda3/envs/my-manager.v2/bin/python`
     - `/opt/conda/envs/my-manager.v2/bin/python`
   - **Windows**:
     - `%USERPROFILE%\miniconda3\envs\my-manager.v2\python.exe`
     - `%USERPROFILE%\anaconda3\envs\my-manager.v2\python.exe`
     - `%LOCALAPPDATA%\miniconda3\envs\my-manager.v2\python.exe`
     - `C:\ProgramData\miniconda3\envs\my-manager.v2\python.exe`
     - `<Ổ đĩa D:, E:...>\miniconda3\envs\my-manager.v2\python.exe`
4. Gọi thử `conda info --json` (nếu `conda` có trong `PATH`) để lấy đường dẫn `envs` chính xác.
5. Nếu chưa tìm thấy: Hiển thị hộp thoại chọn đường dẫn `python` / `python.exe` ngay trên màn hình chào của Tauri và lưu lại cho các lần mở sau.

---

## 4. Đặc tả Chi tiết Từng Thành phần Mới

### 4.1. Tầng Điều phối Nền Python (`src/automation/`)

#### A. `src/automation/execution_service.py`
Tách toàn bộ logic nghiệp vụ đang nằm trong `src/cli/run_cmd.py` và `scripts/run_group_scrcpy.py` thành lớp dịch vụ thuần Python (không phụ thuộc `typer` hay `rich.console`):
- `run_account_action(uid, action, params, auto_stop, cancel_event=None, on_progress=None) -> Dict`:
  - Kiểm tra `cancel_event.is_set()` trước mỗi giai đoạn (thuê proxy -> bật container -> kết nối UIAutomator2 -> chạy action).
  - Khối `finally` luôn đảm bảo: đóng kết nối `automator`, dừng container (nếu `auto_stop=True` hoặc bị hủy), và gọi `ProxyRepository.release_proxy_by_id()`.
- `run_group_scrcpy_queue(group_id, target_day, status_filter, max_concurrency, open_fb, cancel_event, on_progress)`:
  - Thực thi luồng cuốn chiếu: thuê proxy rảnh -> bật container -> mở cửa sổ `scrcpy` -> chờ người dùng đóng cửa sổ (hoặc bấm nút *Skip/Stop* trên UI) -> tự tắt container, nhả proxy và lấy tài khoản kế tiếp trong hàng đợi.

#### B. `src/automation/task_manager.py` (`BackgroundTaskManager`)
Singleton quản lý tất cả các lô tác vụ đang chạy nền:
- Mỗi lần người dùng bấm chạy (Quick Action, Batch Scenario, Daily Rotation, Batch APK Install, Group Scrcpy Queue) sinh ra một `ManagedRun`:
  - `run_id: str` (UUID ngắn), `run_type: str`, `title: str`, `status: pending | running | cancelling | finished | cancelled | failed`.
  - `cancel_event: threading.Event` truyền xuống các worker con.
  - `started_at`, `finished_at`, `progress: {total, completed, failed, active_uids}`.
- Phương thức `cancel_run(run_id, force_stop_containers=True)`:
  - Bật `cancel_event.set()`.
  - Đóng các cửa sổ `scrcpy` và dừng các container thuộc `active_uids` đang chạy trong `run_id` đó, giải phóng toàn bộ proxy về `available`.

---

### 4.2. Tầng API & Realtime SSE (`src/api/`)

Khởi chạy trên `127.0.0.1` với cổng cấu hình được (mặc định `8765`, tự động chọn cổng trống nếu bận khi chạy dưới Tauri).

#### Danh mục Endpoints chính
| Nhóm | Method & Đường dẫn | Chức năng |
| :--- | :--- | :--- |
| **System** | `GET /api/health` | Trả trạng thái DB, Redis, Docker, OS platform (`darwin`/`linux`/`win32`), số task đang chạy. |
| | `POST /api/system/shutdown` | Hủy an toàn các worker đang chạy và tắt Sidecar. |
| | `GET /api/events/stream` | **SSE Stream**: Đẩy realtime `job_update`, `task_update`, `container_status`, `log_line`, `notification`. |
| **Dashboard & Rotation** | `GET /api/dashboard/summary` | Thống kê số lượng nick theo status, proxy theo status, container đang chạy / giới hạn tối đa. |
| | `GET /api/rotation/plan` | Lấy bảng phân bổ 7 nhóm Thứ 2 -> CN từ `get_daily_rotation_plan(group_id, day, status)`. |
| | `POST /api/rotation/start-scrcpy` | Chạy nền hàng đợi mở `scrcpy` cuốn chiếu cho nhóm ngày đã chọn. |
| | `POST /api/rotation/start-listing` | Chạy nền `single_listing` cho nhóm ngày đã chọn (theo `property_id` hoặc ngẫu nhiên). |
| | `POST /api/rotation/start-full` | Chạy nền trọn bộ lịch xoay vòng ngày (`single_listing` + `scroll_feed`). |
| **Accounts** | `GET /api/accounts` | Tìm kiếm (`q`), lọc (`status`, `group_id`, `category`, `transaction_type`), phân trang (`page`, `page_size`). |
| | `POST /api/accounts` / `PUT` / `DELETE` | Thêm mới, cập nhật, xóa nick (kèm cờ `purge_container=true`). |
| | `POST /api/accounts/bulk-import` | Nhập hàng loạt từ chuỗi `UID|PASS|2FA|EMAIL|NOTE` (tự động lọc trùng/cập nhật). |
| | `POST /api/accounts/bulk-group` | Chuyển `group_id` hàng loạt theo danh sách UID hoặc từ nhóm nguồn. |
| | `GET /api/accounts/{uid}/totp` | Sinh mã 2FA 6 số hiện tại + số giây còn lại trong chu kỳ 30s (`totp.py`). |
| **Devices & Scrcpy** | `GET /api/devices` | Danh sách container kèm trạng thái Docker live, ADB port, cấu hình thiết bị, trạng thái cửa sổ `scrcpy`. |
| | `POST /api/devices/{target}/start` | Khởi chạy container (tự gán proxy nếu chọn). |
| | `POST /api/devices/{target}/stop` | Dừng 1 container hoặc `target=all` dừng tất cả + giải phóng proxy. |
| | `POST /api/devices/create` | Tạo mới container cho UID & cài APK. |
| | `POST /api/devices/install-apk` | Chạy nền cài APK đa luồng cho danh sách UID hoặc toàn bộ nick. |
| | `POST /api/devices/{port}/scrcpy` | Hành động: `open`, `close`, `tile_all`, `hide_keyboard`, `paste_text`. |
| | `POST /api/devices/{target}/dump` | Chụp ảnh màn hình & xuất cây XML (`dump_view.py`), trả đường dẫn ảnh xem trực tiếp. |
| **Automation** | `POST /api/automation/quick-run` | Chạy nền ngay 1 Action (`login`, `check_login`, `check_limit`, `single_listing`, `marketplace_share`...) cho 1 hoặc nhiều UID. |
| | `GET /api/automation/jobs` | Liệt kê danh sách `automation_jobs` theo `tag`, `status`. |
| | `POST /api/automation/batches` | Tạo lô kịch bản nhiều bước (`create-batch`). |
| | `POST /api/automation/batches/run` | Kích hoạt `JobRunner` chạy nền cho `tag` với số `threads`. |
| | `POST /api/automation/jobs/reset` | Reset các job `failed`/toàn bộ về `pending` + dọn proxy treo. |
| | `GET /api/automation/runs` | Danh sách các tiến trình đang chạy trong `BackgroundTaskManager`. |
| | `POST /api/automation/runs/{id}/cancel`| Hủy giữa chừng một tiến trình đang chạy. |
| **CRM Products & AI** | `POST /api/products/sync` | Đồng bộ CSDL BĐS mới nhất từ CRM Server (`192.168.1.12:3000`). |
| | `GET /api/products` | Tìm kiếm & lọc danh sách BĐS từ `crm_dev.db` (theo mã căn, giao dịch, loại hình, khu vực, khoảng giá) kèm danh sách URL ảnh `/media/crm-images/...`. |
| | `POST /api/products/{id}/ai-preview` | Gọi `GeminiService` viết thử tiêu đề & nội dung bán hàng để duyệt trước khi đăng. |
| **Proxies & Settings**| `GET/POST/DELETE /api/proxies` | Quản lý danh sách API proxy xoay, nhập hàng loạt nhiều dòng. |
| | `POST /api/proxies/release-stale` | Giải phóng proxy treo (`release_stale_proxies` / `release_all_proxies`). |
| | `POST /api/proxies/{id}/test-rotate`| Gọi thử API xoay IP & kiểm tra kết nối thực tế. |
| | `GET/PUT /api/settings` | Đọc/lưu cấu hình (`gemini_api_key`, `crm_server_url`, `data_source`, `v1_db_path`, `redroid_adb_host`, `max_concurrent_containers`). |

---

### 4.3. Nhân Rust Tauri v2 (`desktop/src-tauri/`)

#### Các Module Rust
1. **`sidecar.rs` (Quản lý tiến trình Python)**:
   - Xác định thư mục gốc dự án (`BASE_DIR`) và đường dẫn Python Conda theo Mục 3.3.
   - Trước khi bật: Kiểm tra nếu cổng nội bộ đã có Sidecar của phiên cũ còn sống hoặc bị treo thì dọn dẹp sạch.
   - Khởi chạy `python -m uvicorn src.api.server:app --host 127.0.0.1 --port <port>` với thư mục làm việc là `BASE_DIR` và biến môi trường `PYTHONUNBUFFERED=1`, `PYTHONIOENCODING=utf-8` (tránh lỗi Unicode tiếng Việt trên Windows).
   - Luồng watchdog kiểm tra định kỳ: nếu tiến trình con thoát bất ngờ khi ứng dụng chưa đóng, tự động khởi chạy lại và phát sự kiện báo cho Frontend.
2. **`host_tools.rs` (Kiểm tra hạ tầng & Tiện ích OS)**:
   - Tauri Command `check_host_environment()`: Kiểm tra sự tồn tại và phiên bản của `docker`, `adb`, `scrcpy`, trạng thái Docker daemon, Lima VM (trên macOS) hoặc WSL2 (trên Windows), trả về bảng chẩn đoán trực quan cho người dùng.
   - Tauri Command `open_in_file_manager(path)`: Mở thư mục `logs/`, `tests/dumps/`, hoặc `data/containers/<uid>` đúng chuẩn từng hệ điều hành.
   - Tauri Command `set_python_path(path)` & `get_sidecar_config()`: Cho phép đổi đường dẫn Python hoặc cổng API ngay trên giao diện nếu máy cài Conda ở vị trí đặc biệt.
3. **`tray.rs` (System Tray & Cửa sổ)**:
   - Bắt sự kiện đóng cửa sổ (`WindowEvent::CloseRequested`): thu nhỏ xuống System Tray thay vì tắt ngang khi đang có tác vụ chạy nền.
   - Menu chuột phải trên Tray: *Mở bảng điều khiển*, *Dừng tất cả Container Redroid*, *Khởi động lại Python Sidecar*, *Thoát hoàn toàn (Quit)*.

---

### 4.4. Giao diện Web UI (`desktop/src/`)

- **Công nghệ**: Vite + React 18 + TypeScript + TailwindCSS + Lucide Icons (không dùng thư viện UI nặng nề, ưu tiên tốc độ render nhanh và bảng dữ liệu mật độ cao).
- **Bố cục chung (App Shell)**:
  - **Sidebar trái thu gọn được**: 6 mục điều hướng chính (`Tổng quan & Xoay vòng`, `Tài khoản`, `Thiết bị & Scrcpy`, `Tự động hóa`, `Kho BĐS & AI`, `Proxy & Hệ thống`).
  - **Thanh trạng thái đáy (Status Bar)**: Đèn báo kết nối Sidecar (`Online / Reconnecting`), Hệ điều hành hiện tại, Container đang chạy (`2/2`), Proxy rảnh (`5/6`), và khay tiến trình nền đang chạy (bấm vào mở ngăn kéo Live Logs SSE mọi lúc).
- **6 Màn hình Nghiệp vụ**:
  1. **Overview & Daily Rotation**: Thẻ KPI + Bảng chia 7 thứ trực quan + 3 nút hành động 1-Click cho lịch hôm nay (Mở Scrcpy cuốn chiếu / Đăng BĐS nhóm hôm nay / Chạy Full xoay vòng).
  2. **Accounts Manager**: Tìm kiếm tức thì, lọc đa chiều, checkbox chọn nhiều dòng, đồng hồ đếm ngược mã **2FA 6 số** bấm 1 chạm copy vào clipboard, modal nhập nick hàng loạt (`UID|PASS|2FA...`), chuyển nhóm nhanh và menu thao tác nhanh từng nick.
  3. **Devices & Scrcpy Grid**: Hiển thị dạng lưới thẻ điện thoại; nút bật/tắt container, mở/đóng/xếp lưới cửa sổ `scrcpy`, ẩn bàn phím ảo, dán văn bản vào máy ảo, cài APK hàng loạt, nút chụp màn hình trực tiếp lên thẻ.
  4. **Automation & Live Monitor**:
     - *Quick Action*: Chọn Action -> hiển thị đúng các ô nhập tham số của Action đó (có gợi ý mặc định thông minh).
     - *Scenario Batch*: Ghép nhiều bước hành động theo thứ tự bằng giao diện trực quan (không phải viết JSON tay), quản lý chạy/reset theo `tag`.
     - *Live Monitor*: Xem tiến trình từng bước realtime, nút **Hủy / Dừng khẩn cấp**, xem ảnh lỗi chụp tự động khi step thất bại.
  5. **CRM Products & AI Studio**: Nút đồng bộ CRM, bộ lọc BĐS (Cho thuê / Bán / Sang nhượng, Phường, Giá, Loại hình), lưới xem ảnh sản phẩm, khung thử nghiệm viết lại nội dung bằng Gemini AI và nút *Đưa vào đăng bài ngay*.
  6. **Proxies & System Settings**: Nhập danh sách link xoay proxy, test xoay IP & đo phản hồi, nút giải phóng proxy kẹt, cấu hình khóa Gemini API / đường dẫn CRM / `REDROID_ADB_HOST` và bảng kiểm tra sức khỏe môi trường máy trạm (Docker, ADB, Scrcpy, Conda).

---

## 5. Cấu trúc Thư mục Triển khai

```text
my-manager.v2/
├── spec.md                            # Tài liệu đặc tả kỹ thuật đa nền tảng (file này)
├── main-cli.py                        # Giữ nguyên CLI + thêm subcommand `api` khởi chạy nhanh Sidecar
├── requirements.txt                   # Bổ sung fastapi, uvicorn, python-multipart
├── src/
│   ├── core/
│   │   └── constants.py               # Cập nhật REDROID_ADB_HOST & chuẩn hóa hằng số đa OS
│   ├── redroid/
│   │   ├── scrcpy_manager.py          # Vá tương thích Windows (process flags, PID scan, clipboard, kill)
│   │   └── window_layout.py           # Bổ sung Win32 ctypes screen size & MoveWindow
│   ├── automation/
│   │   ├── execution_service.py       # [MỚI] Dịch vụ chạy action đơn & Scrcpy queue đa luồng có cancel_event
│   │   └── task_manager.py            # [MỚI] Quản lý vòng đời Background Runs & thu hồi tài nguyên an toàn
│   └── api/                           # [MỚI] Python FastAPI Sidecar
│       ├── __init__.py
│       ├── server.py                  # FastAPI app, CORS, Static media mounts, Lifespan cleanup
│       ├── events.py                  # SSE Event Bus kết nối TaskManager, RedisTracker & Log stream
│       └── routes/
│           ├── dashboard.py
│           ├── accounts.py
│           ├── devices.py
│           ├── automation.py
│           ├── products.py
│           └── settings_proxies.py
├── desktop/                           # [MỚI] Ứng dụng Desktop Tauri v2
│   ├── package.json
│   ├── vite.config.ts
│   ├── index.html
│   ├── src/
│   │   ├── main.tsx
│   │   ├── App.tsx
│   │   ├── lib/                       # API client, SSE hook, Tauri IPC wrapper
│   │   ├── components/                # Layout, StatusBar, LiveLogDrawer, TotpBadge, Modal...
│   │   └── pages/                     # 6 trang nghiệp vụ tương ứng 6 phân hệ
│   └── src-tauri/
│       ├── Cargo.toml
│       ├── tauri.conf.json
│       ├── capabilities/default.json  # Phân quyền bảo mật Tauri v2
│       └── src/
│           ├── main.rs
│           ├── lib.rs
│           ├── sidecar.rs             # Dò Conda đa OS, bật/giám sát/dọn tiến trình Python Sidecar
│           ├── host_tools.rs          # Chẩn đoán Docker/ADB/Scrcpy/Lima/WSL & mở File Manager
│           └── tray.rs                # System Tray & đóng cửa sổ chạy ngầm
└── tests/
    ├── test_cross_platform_scrcpy.py  # [MỚI] Kiểm thử logic đa OS (win32/darwin/linux)
    └── test_api_and_task_manager.py   # [MỚI] Kiểm thử API endpoints, SSE & hủy tác vụ an toàn
```

---

## 6. Lộ trình Thực thi & Tiêu chí Nghiệm thu (Checklist)

### Giai đoạn 1: Vá Đa nền tảng Lõi Python + Task Manager + FastAPI Sidecar
- [ ] Chuẩn hóa `scrcpy_manager.py`, `window_layout.py`, `constants.py` tương thích `win32`, `darwin`, `linux` (không còn lệnh `os.setpgrp` trần).
- [ ] Mở rộng `AccountRepository` (search, pagination, count theo status, bulk import) và `V1DatabaseBridge` (liệt kê/lọc danh sách BĐS từ `crm_dev.db`).
- [ ] Xây dựng `execution_service.py` và `task_manager.py` hỗ trợ chạy nền và hủy giữa chừng (`cancel_event`), đảm bảo CLI cũ gọi lại tầng này vẫn hoạt động y hệt trước.
- [ ] Hoàn thiện `src/api/server.py`, các router REST và luồng SSE `/api/events/stream`.
- **Nghiệm thu GĐ 1**: Khởi chạy `uvicorn src.api.server:app`, gọi `/api/health`, `/api/accounts`, `/api/rotation/plan`, kích hoạt và hủy thử một task nền thành công, proxy được trả về `available` 100%, bộ unit test cũ + mới đều pass.

### Giai đoạn 2: Khởi tạo Tauri v2 Rust Core & Quản lý Sidecar Đa Hệ điều hành
- [ ] Cài đặt Rust toolchain (`rustup` stable) và khởi tạo khung `desktop/` với Tauri v2 + Vite + React + TypeScript + TailwindCSS.
- [ ] Triển khai `sidecar.rs` tự dò Conda `my-manager.v2` trên macOS/Linux/Windows, ẩn cửa sổ console trên Windows (`CREATE_NO_WINDOW`), tự kết nối cổng trống và tự dọn tiến trình con khi Quit.
- [ ] Triển khai `host_tools.rs` (kiểm tra Docker/ADB/Scrcpy/Lima/WSL) và `tray.rs` (System Tray + Notification).
- [ ] Dựng App Shell (Sidebar, Status Bar realtime kết nối SSE).
- **Nghiệm thu GĐ 2**: Chạy `npm run tauri dev` mở cửa sổ Desktop mượt mà, tự động bật Python Sidecar lên đèn xanh trong vòng < 3 giây, đóng cửa sổ thu xuống Tray, chọn Quit tắt sạch hoàn toàn tiến trình Python ngầm.

### Giai đoạn 3: Xây dựng 6 Phân hệ Giao diện Nghiệp vụ
- [ ] Trang **Overview & Daily Rotation** (KPI + Bảng 7 thứ + 3 nút chạy nhanh lịch ngày).
- [ ] Trang **Accounts Manager** (Tìm kiếm/lọc, Bulk Import, chuyển nhóm, huy hiệu mã 2FA 6 số tự nhảy & copy, nút thao tác nhanh từng nick).
- [ ] Trang **Devices & Scrcpy** (Thẻ trạng thái Docker live, điều khiển Scrcpy & dàn lưới cửa sổ, cài APK hàng loạt, chụp & xem màn hình/dump lỗi).
- [ ] Trang **Automation & Live Monitor** (Form Quick Action động, trình ghép bước Scenario Batch, khay Live Log SSE & nút Hủy tác vụ).
- [ ] Trang **CRM Products & AI Studio** (Sync CRM, lọc mã căn, xem bộ ảnh watermark, test Gemini AI viết bài & chuyển sang đăng ngay).
- [ ] Trang **Proxies & System Settings** (Quản lý/test xoay Proxy, giải phóng proxy treo, cấu hình hệ thống & bảng chẩn đoán công cụ máy trạm).
- **Nghiệm thu GĐ 3**: Thực hiện trọn vẹn quy trình vận hành thực tế trên giao diện không cần mở Terminal.

### Giai đoạn 4: Kiểm thử Chịu tải, Hướng dẫn Build Đa OS & Hoàn thiện
- [ ] Viết và chạy pass toàn bộ test trong `tests/test_cross_platform_scrcpy.py` và `tests/test_api_and_task_manager.py`.
- [ ] Kiểm tra đóng gói bản phân phối (`npm run tauri build`) và bổ sung hướng dẫn cài đặt/build cho cả **macOS**, **Linux**, và **Windows** (bao gồm cấu hình GitHub Actions hoặc script build tương ứng từng OS) vào tài liệu dự án.
- **Nghiệm thu GĐ 4**: Ứng dụng build thành công, tiêu thụ RAM thấp, không rò rỉ tiến trình zombie hay khóa ghi SQLite khi chạy đa luồng.
