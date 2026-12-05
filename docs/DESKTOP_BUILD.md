# Hướng dẫn Cài đặt & Đóng gói Đa nền tảng (`My Manager v2 Desktop`)

Ứng dụng sử dụng **Tauri v2** (Rust + WebView gốc) kết hợp **Python FastAPI Sidecar** chạy từ môi trường Conda `my-manager.v2`.

---

## 1. Chuẩn bị Môi trường Chung
1. Cài đặt **Conda** và tạo môi trường `my-manager.v2`:
   ```bash
   conda create -n my-manager.v2 python=3.14 -y
   conda activate my-manager.v2
   pip install -r requirements.txt
   ```
2. Cài đặt **Node.js >= 20** và **Rust stable** (`rustup`).
3. Cài đặt dependencies frontend:
   ```bash
   cd desktop && npm install
   ```

---

## 2. Hướng dẫn theo từng Hệ điều hành

### A. Linux (Ubuntu 22.04 / 24.04+)
1. Cài đặt thư viện hệ thống cho Tauri v2, ADB & Scrcpy:
   ```bash
   sudo apt update && sudo apt install -y \
     pkg-config libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev libssl-dev \
     adb scrcpy wmctrl xclip
   ```
2. Chế độ Development / Đóng gói `.deb` & `.AppImage`:
   ```bash
   cd desktop
   npm run tauri dev
   npm run tauri build
   ```
   Bản build xuất ra tại `desktop/src-tauri/target/release/bundle/deb/` và `.../bundle/appimage/`.

### B. macOS (Apple Silicon / Intel)
1. Cài đặt Xcode Command Line Tools và công cụ bổ trợ:
   ```bash
   xcode-select --install
   brew install android-platform-tools scrcpy lima
   ```
2. Đóng gói `.app` / `.dmg`:
   ```bash
   cd desktop
   npm run tauri build
   ```
   Bản build xuất ra tại `desktop/src-tauri/target/release/bundle/dmg/`.

### C. Windows 10 / 11
1. Cài đặt:
   - **Microsoft Edge WebView2** (có sẵn trên Windows 11).
   - **Visual Studio Build Tools** (chọn workload *Desktop development with C++*).
   - **ADB & Scrcpy**: Tải `scrcpy-win64` (kèm `adb.exe`) và thêm vào `PATH`.
   - **Docker / Redroid**:
     - *Chế độ 1 (Local)*: Docker Desktop + WSL2 kernel hỗ trợ `CONFIG_ANDROID_BINDER_IPC=y`.
     - *Chế độ 2 (Remote LAN)*: Kết nối tới máy chủ Linux chạy Redroid bằng cách đặt `redroid_adb_host` trong trang **Proxy & Hệ thống** (hoặc biến môi trường `REDROID_ADB_HOST=<IP_LINUX>` + `DOCKER_HOST=tcp://<IP_LINUX>:2375`).
2. Đóng gói `.exe` (NSIS) / `.msi`:
   ```powershell
   cd desktop
   npm run tauri build
   ```
   Bản build xuất ra tại `desktop\src-tauri\target\release\bundle\nsis\` và `...\bundle\msi\`.

---

## 3. Lưu ý Vận hành
- Nếu môi trường Conda đặt ở ổ đĩa ngoài hoặc thư mục không chuẩn, bạn có thể nhập trực tiếp đường dẫn `python` / `python.exe` ngay trên màn hình chào hoặc qua biến môi trường `MY_MANAGER_PYTHON`.
- Đóng cửa sổ chính sẽ thu nhỏ ứng dụng xuống **System Tray**; chọn **Thoát hoàn toàn (Quit)** trên khay hệ thống để dừng sạch tiến trình Python Sidecar.
