# GEMINI.md - Hướng dẫn Kiến trúc & Vận hành `my-manager.v2`

> Tài liệu kiến trúc toàn diện, cấu trúc thư mục, quy chuẩn code, quản lý môi trường và cẩm nang vận hành cho hệ thống **Redroid Facebook Multi-Account & Automation Manager (`my-manager.v2`)**.

---

## 1. Tổng quan dự án

### 1.1. Mục đích
`my-manager.v2` là hệ thống tự động hóa và quản lý trang trại tài khoản Facebook số lượng lớn trên môi trường Android ảo hóa (**Redroid** - Remote Android in Docker) thông qua **ADB** và **UIAutomator2**.
Hệ thống được thiết kế nhằm thay thế hoàn toàn giải pháp tự động hóa bằng trình duyệt web desktop truyền thống (Playwright, Puppeteer, CloakBrowser), mang lại các ưu thế vượt trội:
- **Chống checkpoint & Trust Score cao**: Sử dụng trực tiếp ứng dụng Facebook Native Android (`com.facebook.katana` / `com.facebook.lite`) trên môi trường Android thật.
- **Giả lập phần cứng trung thực (Hardware Fingerprint Spoofing)**: Mỗi tài khoản sở hữu một hồ sơ thiết bị độc lập (`build.prop`, Android ID, IMEI, MAC Address, Serial, độ phân giải màn hình, DPI).
- **Cách ly mạng tuyệt đối theo container**: Từng instance Redroid được gắn cố định với một HTTP/SOCKS5 xoay thông qua cấu hình Android Global HTTP Proxy hoặc iptables/redsocks2.
- **Tích hợp kho hàng CRM & Gemini AI Content**: Đồng bộ dữ liệu Bất Động Sản trực tiếp từ `crm_server_url` (`src/products/`), đóng dấu watermark bằng Pillow và dùng **Google Gemini AI** tái cấu trúc nội dung đăng bài vào Marketplace và Group Facebook.

### 1.2. Tech Stack

| Thành phần | Công nghệ / Thư viện | Vai trò |
| :--- | :--- | :--- |
| **Ngôn ngữ & Runtime** | Python 3.14.7 (Conda Environment) | Ngôn ngữ phát triển chính |
| **Ảo hóa Android** | Docker + `redroid/redroid` (Android 11 / 12 ARM64 & x86_64) | Khởi chạy máy Android ảo nhẹ, hiệu năng cao |
| **Giao tiếp thiết bị** | `adbutils` (ADB client), `uiautomator2` | Kết nối, điều khiển giao diện cảm ứng, tìm kiếm UI element |
| **Giám sát trực quan** | `scrcpy` + AppleScript / X11 window layout | Trình chiếu và tự động sắp xếp cửa sổ màn hình Android theo lưới |
| **Desktop App** | Tauri v2 (Rust) + React 18 + Tailwind | Giao diện Desktop đa nền tảng, quản lý Sidecar & System Tray |
| **API Sidecar** | FastAPI + Uvicorn + SSE (`EventSource`) | REST API (`/api/*`), `/api/ping`, stream log & trạng thái real-time |
| **Database & Schema** | SQLite 3 (WAL mode) + Pydantic v2 | Lưu trữ thông tin tài khoản, proxy, container, batch jobs |
| **Giao diện CLI** | `typer`, `click`, `rich` | Xây dựng CLI suite mạnh mẽ, bảng hiển thị màu sắc và thanh tiến trình |
| **Bảo mật 2FA** | `pyotp` | Tự động sinh mã xác thực 2 bước (TOTP 6 số) khi đăng nhập |
| **Trí tuệ nhân tạo** | Google Gemini API (gemini-pro / flash) | Viết lại nội dung bài đăng, sinh tiêu đề, đọc hiểu ảnh |
| **Event Broker (Tùy chọn)**| `redis` (Pub/Sub) | Truyền sự kiện tiến trình đa tiến trình/đa terminal theo thời gian thực |
| **Quản lý ảnh / mạng** | `pillow` (PIL), `requests`, `urllib3` | Xử lý ảnh sản phẩm, kiểm tra IP public và gọi API proxy |

### 1.3. Kiến trúc phân tầng (Layered Architecture)

```mermaid
flowchart TD
    subgraph UI_CLI ["1. Giao diện điều khiển (Desktop App & CLI)"]
        DESKTOP["Tauri v2 Desktop (desktop/src-tauri + React UI)"]
        CLI["main-cli.py / scripts/daily_rotation.py"]
        API["FastAPI Sidecar (src/api/server.py :8765 + SSE)"]
        DESKTOP --> API
    end

    subgraph ORCHESTRATION ["2. Tầng điều phối & lập lịch (Orchestration & Jobs)"]
        Session["session_runner.py (Proxy Lease + Container + Cancel + Cleanup)"]
        ExecSvc["execution_service.py / BackgroundTaskManager"]
        Runner["JobRunner (Batch ThreadPoolExecutor + Cancel Event)"]
        DailyRot["DailyRotationScheduler (Phân bổ 7 nhóm theo 7 ngày)"]
        Evictor["LRU Container Evictor (Tối đa 2 macOS / 4 Linux container)"]
        ExecSvc --> Session
        Runner --> Session
    end

    subgraph AUTOMATION_ENGINE ["3. Tầng tự động hóa (Automation Engine)"]
        Router["FBActionRouter (Dispatching)"]
        FBUI["Shared FB UI (gallery_picker | listing_form | group_navigator)"]
        Actions["Login | SingleListing | GroupShare | MarketplaceShare | Discussion | Reel | ScrollFeed"]
        BaseAuto["BaseAutomator (UIAutomator2 + Smart Sleeps + XPath Selector)"]
        CPHandler["FBCheckpointHandler (Phát hiện 282, 956, Upload ID, Video Selfie)"]
        Actions --> FBUI
    end

    subgraph CONTAINER_VIRTUALIZATION ["4. Tầng ảo hóa thiết bị (Device & Container Virtualization)"]
        DockerMgr["RedroidManager + apk_installer + device_tweaks"]
        FpGen["DeviceProfileGenerator (Samsung Galaxy S22/S23, Xiaomi, Pixel templates)"]
        ProxyConf["ContainerProxyConfigurator (ADB Settings Global HTTP Proxy)"]
        ScrcpySuper["ScrcpyManager (Live Supervisor, Auto Tile Window Layout)"]
    end

    subgraph SERVICES_DATA ["5. Tầng dịch vụ mở rộng & Dữ liệu (Services & Data Access)"]
        ProxySvc["ProxyService (proxyxoay.shop API, Lease/Release Pool)"]
        GeminiSvc["GeminiService (Google Generative AI)"]
        CRMProd["CRMProductService (crm_server_url -> crm_dev.db + Watermark)"]
        UIDump["UIDumper (src/diagnostics/ui_dumper.py -> data/dumps/)"]
        RedisTrack["RedisTracker (Pub/Sub Live Events)"]
        Repos["Repositories (AccountRepo, ProxyRepo, JobRepo, RedroidRepo, SettingRepo)"]
        SQLiteDB[("SQLite WAL: data/manager.db")]
    end

    API --> ORCHESTRATION
    CLI --> ORCHESTRATION
    ORCHESTRATION --> AUTOMATION_ENGINE
    ORCHESTRATION --> SERVICES_DATA
    AUTOMATION_ENGINE --> CONTAINER_VIRTUALIZATION
    AUTOMATION_ENGINE --> SERVICES_DATA
    CONTAINER_VIRTUALIZATION --> SQLiteDB
    SERVICES_DATA --> SQLiteDB
```

---

## 2. Cấu trúc thư mục chi tiết và vai trò từng thành phần

```
my-manager.v2/
├── main-cli.py                   # Entrypoint CLI chính của toàn bộ hệ thống
├── pyproject.toml                # Cấu hình dự án, pytest & ruff
├── redroid.yaml                  # Cấu hình máy ảo Lima / VZ Ubuntu VM chạy Redroid trên macOS
├── requirements.txt              # Danh sách thư viện và dependencies Python
├── README.md                     # Tài liệu tổng quan dự án
├── docs/                         # Tài liệu hướng dẫn tập trung
│   ├── CLIDOCS.md                # Cẩm nang chi tiết toàn bộ lệnh CLI
│   ├── CLITESTS.md               # Hướng dẫn test nhanh từng action qua CLI
│   ├── DESKTOP_BUILD.md          # Hướng dẫn cài đặt & đóng gói Desktop App
│   └── SPEC.md                   # Đặc tả kiến trúc Desktop App & Sidecar API
├── data/                         # Thư mục chứa dữ liệu runtime (gitignored)
│   ├── apks/                     # Chứa APK cài đặt (facebook.apk)
│   ├── containers/               # Mount volume data của từng container: <uid>/
│   ├── crm_images/               # Ảnh sản phẩm CRM & ảnh đã đóng watermark
│   ├── crm_dev.db                # Snapshot SQLite đồng bộ từ crm_server_url
│   ├── dumps/                    # Dữ liệu dump UI & ảnh chụp lỗi (XML/JSON/PNG)
│   ├── logos/                    # Logo mặc định cho watermark
│   └── manager.db                # SQLite database chính của my-manager.v2
├── logs/                         # File log hệ thống, sidecar và kết quả đăng nhập
│   ├── manager.log               # Log ghi nhận hoạt động chung
│   ├── sidecar.log               # Stdout/stderr của FastAPI Sidecar
│   ├── login_results.log         # Lịch sử chi tiết quá trình đăng nhập
│   └── login_results.json        # Snapshot JSON trạng thái đăng nhập gần nhất
├── desktop/                      # Ứng dụng Desktop (Tauri v2 + React 18 + Vite)
│   ├── src/                      # Giao diện React (Pages, Components, SSE & API hooks)
│   └── src-tauri/                # Rust shell (Sidecar supervisor, System Tray, Host tools)
├── scripts/                      # Kịch bản thực thi độc lập
│   ├── daily_rotation.py         # Kịch bản xoay vòng tài khoản 7 ngày cho crontab
│   ├── run_group_scrcpy.py       # Chạy Scrcpy theo nhóm xoay vòng (gọi execution_service)
│   ├── run_single_listing.py     # Chạy single_listing theo Property ID hoặc random CRM
│   └── sync_docker_containers.py # Script đối soát & tái cấu trúc DB từ Docker containers
├── tests/                        # Bộ kiểm thử Unit & Integration Tests
│   ├── fixtures/                 # Dữ liệu XML mẫu dùng cho unit tests
│   └── test_*.py                 # Các file kiểm thử tự động (pytest / unittest)
└── src/                          # Mã nguồn chính của dự án
    ├── __init__.py
    ├── core/                     # Lõi hệ thống: constants, device_templates, fingerprint, logger, models
    ├── db/                       # SQLite WAL connection & repositories
    ├── diagnostics/              # Công cụ dump màn hình, XML & error snapshots (`ui_dumper.py`)
    ├── redroid/                  # Điều khiển Container Docker & Scrcpy
    │   ├── manager.py            # Vòng đời Docker container, port allocation, LRU eviction
    │   ├── apk_installer.py      # Đọc manifest APK & cài đặt APK đơn/hàng loạt
    │   ├── device_tweaks.py      # Post-boot fingerprint, tắt animation, bàn phím ảo, quyền app
    │   ├── proxy_configurator.py # Thiết lập Android Global Proxy qua lệnh ADB
    │   ├── scrcpy_manager.py     # Process supervisor tự mở/đóng cửa sổ Scrcpy
    │   └── window_layout.py      # Thuật toán dàn lưới cửa sổ Scrcpy trên màn hình
    ├── products/                 # Đồng bộ CRM & xử lý nội dung BĐS
    │   ├── crm_service.py        # Đồng bộ crm_server_url -> crm_dev.db & tải ảnh
    │   ├── formatter.py          # Chuẩn hóa địa chỉ, danh mục BĐS & format bài đăng
    │   └── watermark.py          # Đóng dấu logo & thông tin liên hệ lên ảnh (Pillow)
    ├── proxy/                    # Quản lý proxy xoay (`service.py`)
    ├── ai/                       # Trí tuệ nhân tạo (`gemini_service.py`, `prompt_helper.py`)
    ├── services/                 # `redis_tracker.py` & shim tương thích `v1_bridge.py`
    ├── utils/                    # Tiện ích TOTP 2FA (`totp.py`)
    ├── api/                      # FastAPI Sidecar (`server.py`, `events.py` SSE, `routes/*`)
    ├── automation/               # Động cơ tự động hóa kịch bản
    │   ├── adb_client.py
    │   ├── base_automator.py
    │   ├── checkpoint_handler.py
    │   ├── session_runner.py     # Lõi điều phối thống nhất: Proxy + Container + Cancel + Cleanup
    │   ├── execution_service.py  # Thực thi Quick-Run & Scrcpy Queue
    │   ├── task_manager.py       # Quản lý background runs & ring-buffer lịch sử
    │   ├── job_runner.py         # Thực thi batch scenario có hỗ trợ hủy từ UI
    │   ├── daily_rotation.py     # Lập lịch xoay vòng tài khoản 7 ngày
    │   └── facebook/
    │       ├── router.py         # Bộ định tuyến action (`FBActionRouter`, `execute_action`)
    │       ├── login.py          # Kịch bản đăng nhập, vượt 2FA, lưu session
    │       ├── marketplace.py    # Kịch bản đăng Marketplace cơ bản
    │       ├── ui/               # Thư viện UI dùng chung: `gallery_picker.py`, `listing_form.py`, `group_navigator.py`
    │       └── actions/          # Các action nghiệp vụ chuyên sâu
    └── cli/                      # Tầng giao diện dòng lệnh (Typer CLI subcommands)

---

## 3. Quy chuẩn code & Quản lý môi trường

### 3.1. Môi trường phát triển & Conda
- **Môi trường Conda chuẩn**: `my-manager.v2`
- **Đường dẫn môi trường**: `/home/dinhbinhnguyen/miniconda3/envs/my-manager.v2`
- **Phiên bản Python**: `Python 3.14.7` (hỗ trợ các phiên bản Python 3.10+)
- **Kích hoạt môi trường**:
  ```bash
  conda activate my-manager.v2
  ```

### 3.2. Cài đặt Dependencies
Dự án sử dụng file `requirements.txt` ghim chính xác phiên bản các thư viện quan trọng:
```bash
pip install -r requirements.txt
```
> [!NOTE]
> Các thư viện trọng yếu:
> - `docker==7.2.0`: Điều khiển Docker daemon quản lý container Redroid.
> - `uiautomator2==3.7.0`: Engine tương tác giao diện Android qua ADB.
> - `adbutils==2.12.0`: Xử lý kết nối ADB song song tốc độ cao.
> - `typer==0.27.2` & `rich==15.0.0`: Xây dựng CLI và render bảng biểu UI.
> - `pydantic==2.13.5`: Xác thực kiểu dữ liệu cho Models.
> - `PyOTP==2.10.0`: Sinh mã 2FA TOTP.

### 3.3. Yêu cầu hệ điều hành & Virtualization
1. **Host Linux (Ubuntu 22.04 LTS khuyến nghị)**:
   - Cần nạp kernel module `binder_linux` và `ashmem_linux` để Redroid hoạt động:
     ```bash
     sudo apt-get install -y linux-modules-extra-$(uname -r) adb scrcpy
     sudo modprobe binder_linux devices="binder,hwbinder,vndbinder"
     sudo chmod 666 /dev/binder*
     ```
2. **Host macOS (Apple Silicon / Intel qua Lima VM)**:
   - Dự án tích hợp sẵn file `redroid.yaml` để chạy máy ảo Ubuntu 22.04 bằng `limactl`:
     - Khởi động: `mm-start`
     - Dừng giải phóng tài nguyên: `mm-stop`
3. **Giới hạn số lượng Container đồng thời (`MAX_CONCURRENT_REDROID_CONTAINERS`)**:
   - Mặc định: **4 containers trên Linux**, **2 containers trên macOS** (tự động phát hiện trong `src/core/constants.py`).

### 3.4. Quy chuẩn viết code (Coding Standards)
- **Type Annotations**: Mọi schema dữ liệu bắt buộc định nghĩa bằng **Pydantic BaseModel** (`src/core/models.py`).
- **Repository Pattern**: Không viết câu lệnh raw SQL rải rác trong tầng Automation hoặc CLI; toàn bộ truy vấn phải đi qua các lớp tại `src/db/repository.py` (`AccountRepository`, `ProxyRepository`, `AutomationJobRepository`, ...).
- **SQLite Concurrency & WAL Mode**: SQLite được cấu hình tự động bật `PRAGMA journal_mode=WAL;` và `PRAGMA foreign_keys=ON;` cùng timeout 30s. Thao tác ghi dữ liệu sử dụng context manager `get_db_cursor()` tự động commit / rollback an toàn.
- **Action Pattern**: Mọi thao tác trên Facebook phải kế thừa hoặc nhận đối tượng `BaseAutomator`, tuân thủ cấu trúc:
  1. Kiểm tra trạng thái đăng nhập/checkpoint.
  2. Bơm delay ngẫu nhiên (`smart_sleep`) tránh phát hiện bot.
  3. Xử lý selector mềm dẻo (tìm theo XPath, Resource-ID, Content-Desc, Text tương đối).
  4. Bắt lỗi không làm crash luồng chính; tự động dump màn hình lỗi vào `data/dumps/` khi gặp sự cố.
- **Dọn dẹp tài nguyên (Resource Lease/Release Cycle)**:
  - Khi bắt đầu một Job: Thuê Proxy (chuyển trạng thái sang `working`) -> Khởi chạy container -> Thực thi action.
  - Khi hoàn thành hoặc gặp ngoại lệ (trong khối `finally`): Giải phóng Proxy về `available` -> Tự động tắt container nếu có cờ `--auto-stop`.

### 3.5. Cơ chế Tối ưu Hiệu năng (Performance Optimizations)
Hệ thống đã tích hợp sẵn các cơ chế tối ưu hiệu năng chuyên sâu cho cả môi trường Linux và macOS:
1. **Giới hạn tốc độ khung hình (FPS Throttling)**: Khởi chạy Redroid với `androidboot.redroid_fps=15` (hoặc cấu hình qua biến môi trường `REDROID_FPS`), giảm ngay 50–60% lượng tính toán đồ họa CPU của SwiftShader.
2. **Tắt Animation hệ điều hành Android**: Tự động đặt `window_animation_scale=0`, `transition_animation_scale=0`, `animator_duration_scale=0` ngay sau khi container khởi động (`create_instance` và `start_instance`), giúp giao diện chuyển cảnh tức thì và rút ngắn 15–25% thời gian chạy action.
3. **Độ phân giải chuẩn hóa `720x1280` (`dpi=320`)**: Giảm 2.25 lần lượng pixel phải render so với `1080x1920` mà vẫn giữ nguyên tỉ lệ 9:16 và tương thích hoàn toàn giao diện Facebook.
4. **Giảm tải Scrcpy & Chống Leak File Handle**: Scrcpy giới hạn ở `--max-size 640 --max-fps 15 --video-bit-rate 2M`, đồng thời đóng file descriptor log ở tiến trình cha sau khi spawn process.
5. **Tối ưu hóa UIAutomator2**: Gộp các mẫu Regex kiểm tra tooltip popup thành 1 mẫu biểu thức duy nhất trong `dismiss_listing_tooltip_popups`, giảm số lượt dump XML từ 14 lần xuống còn 2 lần. Tăng chu kỳ background watcher lên 5.0s tránh nghẽn RPC.
6. **Tối ưu bộ nhớ đệm SQLite**: Bổ sung `PRAGMA synchronous=NORMAL;`, `PRAGMA temp_store=MEMORY;`, `PRAGMA cache_size=-64000;` (64MB RAM cache).
7. **Tùy chọn GPU Host trên Linux**: Hỗ trợ kích hoạt tăng tốc phần cứng thông qua biến môi trường `REDROID_GPU_MODE=host` gắn trực tiếp `--device /dev/dri`.
8. **Đồng bộ dữ liệu Docker**: Kịch bản `scripts/sync_docker_containers.py` đối soát container Redroid đang có trong Docker để tái cấu trúc `data/manager.db`.

---

## 4. Các lệnh chạy, test thường dùng

### 4.1. Cấu hình hệ thống ban đầu (`setting`)
```bash
# Xem toàn bộ cấu hình hiện tại
python main-cli.py setting list

# Đặt API Key của Google Gemini AI
python main-cli.py setting set gemini_api_key "AIzaSy..."

# Đặt URL máy chủ CRM đồng bộ sản phẩm
python main-cli.py setting set crm_server_url "http://192.168.1.12:3000"
```

### 4.2. Quản lý Tài khoản Facebook (`account`)
```bash
# Thêm tài khoản mới kèm 2FA và phân loại BĐS (thuê / bán)
python main-cli.py account add --uid "61599900011122" --password "Pass123" --two-fa "JBSWY3DPEHPK3PXP" --category "real_estate" --transaction-type "rental" --note "Account Cho Thue 1"

# Liệt kê danh sách tài khoản (lọc theo trạng thái live, idle, checkpoint)
python main-cli.py account list
python main-cli.py account list --status live

# Xem thông tin chi tiết một tài khoản
python main-cli.py account show 61599900011122

# Phân bổ lại nhóm (group_id = 0 cho lịch xoay vòng)
python main-cli.py account set-group --to 0 --from -1 --limit 50

# Xóa tài khoản (tự động xóa container docker, data volume trên đĩa và giải phóng proxy)
python main-cli.py account delete 61599900011122
```

### 4.3. Quản lý Proxy xoay (`proxy`)
```bash
# Thêm API proxy xoay mới
python main-cli.py proxy add --name "Proxy_01" --url "https://proxyxoay.shop/api/get.php?key=YOUR_KEY"

# Xem danh sách và trạng thái các proxy
python main-cli.py proxy list

# Đổi trạng thái proxy thủ công
python main-cli.py proxy set-status "Proxy_01" available

# Xóa proxy
python main-cli.py proxy delete "Proxy_01"
```

### 4.4. Quản lý Container Redroid & Cài đặt APK (`redroid`)
```bash
# Tạo container mới cho tài khoản (tự động gán proxy và cài Facebook APK)
python main-cli.py redroid create --uid "61599900011122"

# Xem danh sách các container Redroid đang chạy/đã tạo
python main-cli.py redroid list

# Kiểm tra IP public thực tế bên trong container Android
python main-cli.py redroid check-ip

# Cài đặt Facebook APK cho một tài khoản hoặc toàn bộ tài khoản
python main-cli.py redroid install 61599900011122 --apk data/apks/facebook.apk
python main-cli.py redroid install --all --apk data/apks/facebook.apk

# Dừng container (theo UID, Port hoặc dừng tất cả)
python main-cli.py redroid stop 61599900011122
python main-cli.py redroid stop --all

# Xóa hoàn toàn container và dữ liệu trên đĩa
python main-cli.py redroid remove 61599900011122
```

### 4.5. Giám sát màn hình trực tiếp bằng Scrcpy (`scrcpy`)
```bash
# Khởi chạy Supervisor theo dõi thời gian thực (tự mở scrcpy khi container chạy & tự đóng khi dừng)
python main-cli.py scrcpy

# Mở hoặc đóng cửa sổ Scrcpy cho 1 thiết bị cụ thể (theo Port hoặc UID)
python main-cli.py scrcpy 5555 --open
python main-cli.py scrcpy 5555 --close

# Ẩn bàn phím ảo để tránh che khuất các nút bấm của Facebook
python main-cli.py scrcpy -k

# Paste nội dung clipboard máy host vào thiết bị Android
python main-cli.py scrcpy 61599900011122 -P
```

### 4.6. Chạy kịch bản tự động hóa đơn lẻ (`run`)
```bash
# Đăng nhập tự động + vượt 2FA cho tài khoản
python main-cli.py run action --action login --uids "61599900011122"

# Kiểm tra tình trạng đăng nhập của tài khoản
python main-cli.py check-login --uids "61599900011122"

# Đăng bài vào Group và share chéo N nhóm (dùng dữ liệu v1 + Gemini AI)
python main-cli.py run group-share -u "61599900011122" -g 5857815244230418 -s 5 -t rental --use-ai --v1-prod

# Đăng bài lên Marketplace và share chéo N nhóm
python main-cli.py run marketplace-share -u "61599900011122" -l "Đà Lạt" -s 20 -t sale --use-ai --v1-prod

# Đăng bài thông minh N nhóm (tự nhận diện form Buy/Sell hoặc Thảo luận)
python main-cli.py run single-listing -u "61599900011122" -c 3 -t rental --use-ai --v1-prod

# Lướt Feed nuôi tài khoản
python main-cli.py run action --action scroll_feed --uids "61599900011122" --params '{"max_swipes": 25, "min_delay": 3.0, "max_delay": 8.0, "max_likes": 3}'

# Tương tác Reels (thả tim, xem clip, bình luận)
python main-cli.py run action --action reel_interactions --uids "61599900011122" --params '{"reel_id": "123456789", "like": true, "watch_delay": 15.0}'
```

### 4.7. Quản lý kịch bản hàng loạt theo Batch (`automation`)
```bash
# Tạo một batch scenario nhiều bước
python main-cli.py automation create-batch \
  --tag "daily_warmup" \
  --uids "61599900011122,61599900022233" \
  --actions '[{"action": "scroll_feed", "params": {"max_swipes": 20}}, {"action": "join_group", "params": {"group_id": "5857815244230418"}}]' \
  --name "Kịch bản nuôi tài khoản"

# Chạy batch scenario (tự động điều tiết concurrency = min(số_proxy_rảnh, threads))
python main-cli.py automation run-batch --tag "daily_warmup" --threads 2

# Theo dõi tiến độ thời gian thực
python main-cli.py progress --tag "daily_warmup" --system

# Reset lại các job bị lỗi để chạy lại
python main-cli.py automation reset --tag "daily_warmup" --failed
```

### 4.8. Kịch bản xoay vòng 7 ngày trong tuần (`daily-rotation`)
```bash
# Xem trước phân bổ công việc hôm nay (Dry Run)
python main-cli.py run daily-rotation --dry-run

# Chạy thực tế kịch bản hôm nay (concurrency = 1)
python main-cli.py run daily-rotation --concurrency 1

# Thiết lập Crontab tự động chạy mỗi sáng lúc 08:00 AM:
# 0 8 * * * /home/dinhbinhnguyen/miniconda3/envs/my-manager.v2/bin/python /home/dinhbinhnguyen/Devs/my-manager.v2/scripts/daily_rotation.py >> /home/dinhbinhnguyen/Devs/my-manager.v2/logs/daily_rotation.log 2>&1
```

### 4.9. Chẩn đoán & Dump UI Hierarchy (`dump`)
```bash
# Dump màn hình và lấy selector UI qua Port hoặc UID
python main-cli.py dump --port 5555 --tag "debug_step_login"
python main-cli.py dump --uid "61599900011122"

# Kết quả xuất ra tại data/dumps/<tag>_<timestamp>/:
# - dumped_screen.png: Ảnh chụp màn hình
# - dumped_view.xml: Cây phân cấp UI gốc từ UIAutomator2
# - dumped_view.json: Danh sách interactive elements kèm toạ độ và suggested selector
```

### 4.10. Chạy Kiểm thử Unit Tests & Build Desktop
```bash
# Chạy toàn bộ bộ test (cấu hình sẵn testpaths trong pyproject.toml)
python -m pytest

# Chạy riêng từng file test
python -m pytest tests/test_login_action.py
python -m pytest tests/test_api_and_task_manager.py

# Build frontend & kiểm tra Tauri desktop
cd desktop && npm run build && cd src-tauri && cargo check
```

---

## 5. Luồng xử lý dữ liệu và Database Schema tóm tắt

### 5.1. Luồng xử lý công việc tự động (Data & Execution Flow)

```mermaid
sequenceDiagram
    autonumber
    actor User as Quản trị viên (CLI)
    participant Runner as JobRunner
    participant ProxyMgr as ProxyService
    participant RedroidMgr as RedroidManager
    participant ADBAuto as BaseAutomator / UIAutomator2
    participant V1AI as V1Bridge & GeminiService
    participant FBApp as Facebook App (Redroid)
    participant DB as SQLite (manager.db)

    User->>Runner: Kích hoạt Batch Job / Action
    Runner->>DB: Lấy thông tin tài khoản & hồ sơ thiết bị
    Runner->>ProxyMgr: Yêu cầu thuê Proxy (Trạng thái: AVAILABLE -> WORKING)
    ProxyMgr-->>Runner: Cung cấp HTTP Proxy (IP:PORT:USER:PASS)
    Runner->>RedroidMgr: Khởi động container (Kiểm tra LRU Eviction <= Max Containers)
    RedroidMgr->>RedroidMgr: Áp dụng Android Global Proxy qua ADB
    RedroidMgr-->>Runner: Container sẵn sàng (ADB Port mở)
    Runner->>ADBAuto: Khởi tạo kết nối UIAutomator2
    ADBAuto->>FBApp: Mở Facebook App (Deeplink fb://feed)
    
    alt Chưa đăng nhập
        ADBAuto->>FBApp: Điền UID & Password
        ADBAuto->>FBApp: Trích xuất Secret Key -> Sinh OTP qua PyOTP -> Nhập mã 2FA
    end

    opt Nếu Action yêu cầu dữ liệu BĐS
        Runner->>V1AI: Lấy thông tin BĐS từ V1 DB
        V1AI->>V1AI: Gemini AI viết lại tiêu đề, mô tả, hashtag
        Runner->>ADBAuto: Push ảnh sản phẩm vào /sdcard/DCIM/
    end

    ADBAuto->>FBApp: Thực thi Action (Post Group / Marketplace / Reels / Feed)
    FBApp-->>ADBAuto: Kiểm tra Checkpoint Handler (282, 956, Upload ID)

    alt Checkpoint phát hiện
        ADBAuto->>DB: Cập nhật status tài khoản = CHECKPOINT
    else Thành công
        ADBAuto->>DB: Cập nhật status tài khoản = LIVE & Job = FINISHED
    end

    Runner->>ProxyMgr: Giải phóng Proxy (WORKING -> AVAILABLE)
    opt Nếu có cờ --auto-stop
        Runner->>RedroidMgr: Tắt container Redroid
    end
```

---

### 5.2. Database Schema tóm tắt (`data/manager.db`)

Cơ sở dữ liệu SQLite được tổ chức tinh gọn, gồm các bảng chính:

#### 1. Bảng `accounts` (Tài khoản Facebook)
Quản lý thông tin định danh, bảo mật, phân nhóm và hồ sơ thiết bị.
- `id`: Khóa chính tự tăng.
- `uid`: Mã Facebook UID duy nhất (bắt buộc).
- `username`: Tên đăng nhập (nếu có).
- `password`: Mật khẩu tài khoản.
- `two_fa`: Khóa bí mật 2FA (Secret Key để tính mã TOTP).
- `email`, `email_password`: Thông tin email khôi phục.
- `status`: Trạng thái (`idle`, `live`, `checkpoint`, `banned`, `warmup`, `error`).
- `group_id`: Mã nhóm phân bổ (mặc định: `0` cho daily rotation).
- `category`: Lĩnh vực kinh doanh (`real_estate`, `tire`, `fashion`).
- `transaction_type`: Loại giao dịch mặc định (`rental`, `sale`).
- `proxy_id`: ID proxy đang liên kết.
- `container_id`: ID container Redroid tương ứng.
- `device_profile_id`: ID hồ sơ thiết bị phần cứng gán cho tài khoản.
- `created_at`, `updated_at`: Dấu thời gian.

#### 2. Bảng `proxies` (Quản lý Proxy xoay)
Quản lý danh mục link API xoay IP từ `proxyxoay.shop`.
- `id`: Khóa chính tự tăng.
- `name`: Tên gợi nhớ của proxy.
- `url`: Link API xoay proxy duy nhất.
- `status`: Trạng thái (`available`: rảnh, `working`: đang dùng, `unavailable`: lỗi/hết hạn).
- `current_proxy_http`: Chuỗi `IP:PORT:USER:PASS` thực tế đang cấp.
- `assigned_account_uid`: UID tài khoản đang thuê proxy này.
- `last_rotated_at`: Lần xoay IP gần nhất.
- `created_at`: Dấu thời gian tạo.

#### 3. Bảng `device_profiles` (Hồ sơ phần cứng thiết bị)
Lưu trữ thông số giả lập phần cứng trung thực gắn với từng account.
- `id`: Mã UUID hồ sơ.
- `brand`, `manufacturer`, `model`, `product`, `device`, `board`, `hardware`: Các trường định danh `build.prop`.
- `fingerprint`: Chuỗi Build Fingerprint chính thống của Android.
- `android_id`: Chuỗi định danh 64-bit Hex Android ID.
- `imei`: Mã IMEI 15 số hợp lệ.
- `mac_address`: Địa chỉ MAC card mạng ảo.
- `serial`: Số serial phần cứng.
- `width`, `height`, `dpi`: Kích thước và mật độ điểm ảnh màn hình.
- `locale`, `timezone`: Mặc định `vi-VN` và `Asia/Ho_Chi_Minh`.

#### 4. Bảng `redroid_instances` (Container Android ảo)
Theo dõi trạng thái và cổng ADB/Scrcpy của từng container Docker.
- `container_id`: Docker Container ID (Khóa chính).
- `container_name`: Tên container (`redroid_fb_<uid>`).
- `adb_port`: Cổng ADB host mở ra (ví dụ: `5555`, `6555`).
- `scrcpy_port`: Cổng Scrcpy host ánh xạ.
- `status`: Trạng thái Docker (`running`, `stopped`, `creating`, `error`).
- `account_uid`: UID Facebook liên kết.
- `proxy_url`: Proxy đang được gán.
- `device_profile_id`: Hồ sơ thiết bị được container nạp lúc `docker run`.

#### 5. Bảng `automation_jobs` (Kịch bản công việc theo lượt)
Quản lý các công việc chạy theo batch, theo dõi tiến độ chi tiết từng bước.
- `id`: Khóa chính tự tăng.
- `name`: Tên mô tả công việc.
- `group_tag`: Nhãn nhóm kịch bản để quản lý batch (`--tag`).
- `account_uid`: UID tài khoản chịu trách nhiệm chạy job.
- `actions_json`: Chuỗi JSON định nghĩa chuỗi các hành động cần chạy.
- `current_step_index`: Bước hiện tại đang thực hiện.
- `current_action`: Tên hành động hiện tại.
- `status`: Trạng thái job (`pending`, `running`, `finished`, `failed`).
- `container_id`: Container ID đang phục vụ job.
- `result_message`: Thông điệp lỗi hoặc kết quả hoàn thành.
- `created_at`, `started_at`, `finished_at`: Dấu thời gian tiến trình.

#### 6. Bảng `settings` (Cấu hình hệ thống)
Cấu hình dạng Key-Value cho phép thay đổi linh hoạt không cần sửa code.
- `id`: Khóa chính.
- `name`: Tên cài đặt duy nhất (`gemini_api_key`, `crm_server_url`, `redroid_adb_host`, `container`, `contact_name`, `contact_phone`).
- `value`: Giá trị cài đặt.
- `created_at`, `updated_at`: Dấu thời gian.

#### 7. Bảng `automation_tasks` (Nhiệm vụ đơn lẻ kế thừa)
Lưu trữ nhật ký các tác vụ đơn lẻ rời rạc trong hệ thống.
- `id`: Khóa chính tự tăng.
- `action_name`: Tên action thực hiện.
- `account_uid`: UID tài khoản.
- `status`: Trạng thái (`pending`, `running`, `completed`, `failed`).
- `result_message`: Kết quả thực thi.
- `params`: Tham số truyền vào dạng JSON string.
- `created_at`, `completed_at`: Dấu thời gian.

---
*Tài liệu được sinh tự động và chuẩn hóa bởi **Antigravity** vào ngày 03/11/2026.*
