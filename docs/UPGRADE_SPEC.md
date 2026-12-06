# Technical Upgrade Specification (`UPGRADE_SPEC.md`)
# Lộ trình Nâng cấp AI, Chống Checkpoint & Quản trị Kho hàng BĐS cho `my-manager.v2`

> **Hướng dẫn sử dụng**: Chỉnh sửa trực tiếp các tùy chọn tại **Mục 0 (Bảng Cấu Hình Thực Thi)** bên dưới theo nhu cầu thực tế của bạn, sau đó yêu cầu Agent thực thi theo file spec này (toàn bộ hoặc từng Phase).

---

## 0. Bảng Cấu Hình Thực Thi (Editable Spec Config)

> Bạn chỉ cần sửa giá trị trong khối `yaml` và danh sách tích chọn `[x]` / `[ ]` dưới đây. Agent sẽ đọc chính xác cấu hình này làm nguồn sự thật duy nhất (Single Source of Truth) khi viết code.

### 0.1. Chọn các Giai đoạn (Phases) cần thực thi
- [x] **Phase 1**: Nâng cấp Tầng AI (Gemini 3.8 / Gemini 4, chọn Model động trên UI/CLI, Fallback tự động, `responseSchema`, đồng bộ Contact trong Prompt)
- [x] **Phase 2**: Ổn định Điều phối (Cố định lịch xoay vòng 7 ngày không bị xô lệch & Khóa Proxy nguyên tử đa tiến trình + Auto-Recovery)
- [x] **Phase 3**: Gia cố Chống Checkpoint (Kiểm tra IP Proxy bắt buộc + chặn QUIC UDP 443, sửa MAC OUI máy ảo + Deep Fingerprint SIM VN, chống trùng pHash ảnh)
- [x] **Phase 4**: Theo dõi Lịch sử Đăng BĐS (`post_history`, chống đăng lặp Group & ưu tiên phủ căn ít bài trên CRM)

### 0.2. Tham số cấu hình chi tiết (Chỉnh sửa trực tiếp tại đây)

```yaml
# ==============================================================================
# 1. CẤU HÌNH TRÍ TUỆ NHÂN TẠO (GEMINI API - CẬP NHẬT 12/2026)
# ==============================================================================
# Danh sách model khả dụng thực tế trên API Key của dự án để tham khảo thay thế:
# - Dòng Gemini 4 mới nhất : gemini-4-hydrogen | gemini-4-neon | gemini-4-carbon | gemini-4-argon
# - Dòng Gemini 3.x Flash  : gemini-3.8-flash | gemini-3.7-flash | gemini-3.6-flash | gemini-3.5-flash
# - Dòng Siêu nhẹ / Giá rẻ : gemini-3.5-flash-lite | gemini-3.1-flash-lite
# - Dòng Đa phương thức/Ảnh: gemini-omni-1.2-flash | gemini-nano-banana-2.1 | gemini-3.1-flash-image
# - Alias tự động mới nhất : gemini-flash-latest | gemini-flash-lite-latest | gemini-pro-latest

ai:
  # Model chính dùng để viết lại Tiêu đề & Mô tả BĐS (Marketplace & Group)
  primary_text_model: "gemini-3.8-flash"

  # Model dùng để đọc hiểu hình ảnh BĐS (generate_discussion_from_image)
  vision_multimodal_model: "gemini-4-hydrogen"

  # Model dự phòng tự động kích hoạt khi model chính gặp lỗi 429 (Quota), 503 hoặc Timeout
  fallback_model: "gemini-3.5-flash-lite"

  # Thời gian chờ tối đa mỗi lần gọi API (giây) trước khi chuyển sang fallback_model
  request_timeout_sec: 25.0

  # Độ sáng tạo văn phong viết bài BĐS (0.0 -> 1.0)
  listing_temperature: 0.85

  # Gắn cố định giọng văn (Persona) theo UID để các tài khoản không có văn phong giống hệt nhau
  enable_per_account_persona: true

# ==============================================================================
# 2. THÔNG TIN LIÊN HỆ MẶC ĐỊNH (ĐỒNG BỘ CẢ PROMPT AI & WATERMARK ẢNH)
# ==============================================================================
contact_defaults:
  contact_name: "Đ. Bình"
  contact_phone: "0375155525"
  contact_telegram: "@dinhbinhnguyen"
  include_telegram_on_sale_posts: true   # true = hiện cả Telegram ở bài Mua Bán lẫn Cho Thuê

# ==============================================================================
# 3. ĐIỀU PHỐI LỊCH XOAY VÒNG 7 NGÀY & QUẢN LÝ KHÓA PROXY (PHASE 2)
# ==============================================================================
orchestration:
  # Cách neo cố định ngày đăng bài (0=Thứ 2 .. 6=Chủ Nhật) để nick bị checkpoint không làm lệch lịch dàn nick:
  # - "explicit_column": Thêm cột rotation_day (0..6) vào bảng accounts (mặc định gán id % 7, cho phép sửa tay từng nick)
  # - "account_id"     : Tính cố định theo (acc.id % 7) trước khi lọc status='live'
  # - "uid_modulo"     : Tính cố định theo (int(acc.uid) % 7)
  rotation_anchor_mode: "explicit_column"

  # Tự động giải phóng Proxy kẹt 'working' và đánh dấu 'failed' các Job mồ côi khi khởi động Sidecar/CLI
  auto_recover_orphan_locks_on_startup: true

# ==============================================================================
# 4. CHỐNG CHECKPOINT: MẠNG, FINGERPRINT & CHỐNG TRÙNG HASH ẢNH (PHASE 3)
# ==============================================================================
anti_checkpoint:
  # Kiểm tra IP public thực tế từ bên trong container Android trước khi mở app Facebook.
  # Nếu container không ra được mạng hoặc rò IP thật của máy chủ -> Dừng phiên ngay lập tức (Fail-Closed).
  strict_verify_container_ip_before_launch: true

  # Dùng iptables trong container chặn UDP port 443 (ép app Facebook tắt giao thức QUIC, đi 100% TCP qua Proxy)
  block_quic_udp_443: true

  # Sửa OUI MAC máy ảo Xen (00:16:3e) sang OUI phần cứng thật (Samsung/Xiaomi/Google) + giả lập nhà mạng VN
  deep_hardware_and_sim_spoofing: true
  allowed_vn_carriers:
    - { name: "Viettel", numeric: "45204", iso: "vn" }
    - { name: "Vinaphone", numeric: "45202", iso: "vn" }
    - { name: "Mobifone", numeric: "45201", iso: "vn" }

  # Tạo biến thể vi mô cho ảnh BĐS mỗi phiên đăng (crop nhẹ 1-2%, dịch nhẹ watermark, chỉnh sáng ±1.5%)
  # giúp mỗi tài khoản đăng cùng 1 căn BĐS đều có mã băm MD5 & Perceptual Hash (pHash) hoàn toàn mới.
  per_session_image_perturbation: true

  # Ghi thông tin EXIF Camera (Make/Model khớp DeviceProfile của nick) vào ảnh trước khi adb push
  inject_device_camera_exif: true

# ==============================================================================
# 5. LỊCH SỬ ĐĂNG BÀI & PHÂN PHỐI KHO HÀNG CRM (PHASE 4)
# ==============================================================================
inventory_distribution:
  # Không đăng lặp lại cùng 1 mã BĐS (property_id) vào cùng 1 Group trong vòng N ngày
  dedup_same_property_in_group_days: 7

  # Không để cùng 1 tài khoản đăng lặp lại cùng 1 mã BĐS trong vòng N ngày
  dedup_same_property_per_account_days: 14

  # Ưu tiên lấy các căn BĐS đang bán/cho thuê có ít lượt đăng nhất trong 7 ngày qua thay vì RANDOM() thuần túy
  prioritize_least_posted_properties: true
```

---

## 1. Kiến trúc Nâng cấp Tổng thể

```mermaid
flowchart TD
    subgraph CONFIG ["Cấu hình Tập trung (SQLite settings + Desktop UI)"]
        S_AI["gemini_model | gemini_vision_model | gemini_fallback_model"]
        S_CONTACT["contact_name | contact_phone | contact_telegram"]
        S_SEC["strict_ip_verify | image_perturbation"]
    end

    subgraph P1_AI ["Phase 1: AI Content Engine v2"]
        MODEL_API["GET /v1beta/models (Live Discovery + Cache)"]
        PRIMARY["Primary Model (vd: gemini-3.8-flash / gemini-4-hydrogen)"]
        FALLBACK["Fallback Model (vd: gemini-3.5-flash-lite)"]
        SCHEMA["Structured JSON Schema + Per-Account Persona"]
        PRIMARY -->|"429 / 503 / Timeout"| FALLBACK
        PRIMARY --> SCHEMA
        FALLBACK --> SCHEMA
    end

    subgraph P2_ORCH ["Phase 2: Orchestration & Atomic Locks"]
        ROT["Fixed 7-Day Anchor (rotation_day / id % 7)"]
        PLOCK["SQLite BEGIN IMMEDIATE + RETURNING Proxy Lease"]
        RECOV["Startup Orphan Lock & Stale Job Recovery"]
    end

    subgraph P3_SEC ["Phase 3: Anti-Checkpoint Shield"]
        NET["iptables Drop UDP:443 (No QUIC Leak) + Pre-FB IP Guard"]
        FP["Real Brand MAC OUI + VN Carrier Props + Persistent Profile"]
        IMG["Per-Session Micro-Jitter Watermark + Device EXIF"]
    end

    subgraph P4_CRM ["Phase 4: Smart CRM Distribution"]
        HIST[("Table: post_history")]
        PICKER["Least-Posted Property Selector + Group Dedup"]
        STATS["Dashboard Coverage Analytics"]
        PICKER <--> HIST
        HIST --> STATS
    end

    CONFIG --> P1_AI
    CONFIG --> P3_SEC
    P2_ORCH --> P3_SEC
    P3_SEC --> P4_CRM
    P1_AI --> P4_CRM
```

---

## 2. Đặc tả Kỹ thuật Chi tiết Từng Phase

### Phase 1: Nâng cấp Tầng AI (`src/ai/`, Sidecar API & Desktop UI)

#### 1.1. Cập nhật Schema Settings (`src/db/database.py`)
Bổ sung các khóa mặc định trong `init_db()` (dùng `ON CONFLICT(name) DO NOTHING` để không ghi đè cài đặt sẵn có):
- `gemini_model`: Lấy theo `ai.primary_text_model` tại Mục 0.2.
- `gemini_vision_model`: Lấy theo `ai.vision_multimodal_model` tại Mục 0.2.
- `gemini_fallback_model`: Lấy theo `ai.fallback_model` tại Mục 0.2.
- `contact_telegram`: Lấy theo `contact_defaults.contact_telegram` tại Mục 0.2.

#### 1.2. Tái cấu trúc `GeminiService` (`src/ai/gemini_service.py`)
1. **Truy vấn danh sách Model trực tiếp (`list_available_models`)**:
   - Gọi `GET https://generativelanguage.googleapis.com/v1beta/models?key={api_key}&pageSize=100`.
   - Lọc các model có `"generateContent"` trong `supportedGenerationMethods` và loại bỏ các model chuyên biệt chỉ phát âm thanh (`tts`, `lyria`, `robotics`, `transcribe`).
   - Cache kết quả trong RAM `300s` (cho phép truyền `force_refresh=True` khi bấm nút làm mới trên UI).
   - Chuẩn hóa tên model: chấp nhận cả `"gemini-3.8-flash"` lẫn `"models/gemini-3.8-flash"`.
2. **Cơ chế gọi API kèm Fallback tự động (`_generate_with_fallback`)**:
   - Thử gọi `primary_model` trước (timeout theo `ai.request_timeout_sec`).
   - Nếu gặp lỗi mạng, timeout, hoặc HTTP status thuộc `{404, 429, 500, 502, 503, 504}` và `fallback_model != primary_model`: ghi `logger.warning` và tự động gọi sang `fallback_model`.
3. **Ép kiểu `responseSchema` chuẩn cho `rewrite_real_estate_listing`**:
   - Khai báo `responseMimeType: "application/json"` kèm `responseSchema`:
     ```json
     {
       "type": "OBJECT",
       "properties": {
         "title": { "type": "STRING" },
         "description": { "type": "STRING" }
       },
       "required": ["title", "description"]
     }
     ```
   - Giữ lại bộ parser fallback an toàn hiện có phòng trường hợp một số model preview trả kèm markdown fence.
   - Bổ sung tham số tùy chọn `account_uid: Optional[str] = None` để truyền xuống `AIPromptHelper`.
4. **Hàm kiểm tra kết nối & đo tốc độ (`test_connection`)**:
   - Nhận `model_override: Optional[str]`, chạy thử một mẫu tin BĐS ngắn, trả về `{ok, model_used, fallback_triggered, latency_ms, sample_title, sample_description, error}`.

#### 1.3. Đồng bộ Contact & Persona theo Tài khoản (`src/ai/prompt_helper.py`)
1. Xóa toàn bộ chuỗi SĐT/Telegram hardcode trong `build_real_estate_rewrite_prompt` và `build_real_estate_listing_prompt`.
2. Truy xuất động `contact_name`, `contact_phone`, `contact_telegram` từ `SettingRepository` (fallback về giá trị tại Mục 0.2).
3. Nếu `ai.enable_per_account_persona == true` và có `account_uid`: chọn góc nhìn (`REAL_ESTATE_ANGLES`) kết hợp sắc thái câu từ ổn định theo băm của `account_uid` + ngày hiện tại, giúp cùng 1 căn BĐS đăng trên 5 tài khoản sẽ ra 5 cấu trúc bài khác hẳn nhau.

#### 1.4. Mở rộng Sidecar API & Giao diện Desktop + CLI
- **Backend Routes (`src/api/routes/settings_proxies.py`)**:
  - `GET /api/ai/models?refresh=false`: Trả về danh sách model khả dụng từ API Key hiện tại kèm danh mục gợi ý phân nhóm (`Gemini 4`, `Gemini 3.x Flash`, `Flash-Lite`).
  - `POST /api/ai/test`: Test sinh nội dung trực tiếp với model đang chọn hoặc vừa nhập trên form.
- **Desktop UI (`desktop/src/pages/SettingsProxiesPage.tsx`)**:
  - Bổ sung khu vực cấu hình AI trực quan: Dropdown chọn `Primary Text Model`, `Vision Model`, `Fallback Model` (tự động nạp từ `/api/ai/models`, vẫn cho phép nhập mã model tùy chỉnh), ô `Contact Telegram`, nút **Refresh Models** và nút **Test AI Generation** hiển thị kết quả mẫu + độ trễ (`ms`).
- **CLI (`src/cli/setting_cmd.py`)**:
  - Thêm lệnh `python main-cli.py setting ai-models` (liệt kê các model khả dụng trên key hiện tại) và `python main-cli.py setting test-ai`.

---

### Phase 2: Ổn định Lịch Xoay Vòng 7 Ngày & Khóa Tài Nguyên Đa Tiến Trình

#### 2.1. Neo cố định nhóm ngày trong `daily_rotation.py` & `accounts`
- **Vấn đề gốc**: Chia nhóm sau khi lọc `status='live'` bằng `enumerate(accs)` làm dịch chuyển ngày đăng của toàn bộ dàn nick mỗi khi 1 tài khoản đổi trạng thái.
- **Giải pháp theo `orchestration.rotation_anchor_mode`**:
  - Nếu `"explicit_column"` (mặc định):
    - Migration tự động trong `src/db/database.py`: Thêm cột `rotation_day INTEGER` vào bảng `accounts` và chạy backfill `UPDATE accounts SET rotation_day = (id % 7) WHERE rotation_day IS NULL;`.
    - Khi thêm tài khoản mới (`AccountRepository.add` / `bulk_import`): tự động gán `rotation_day = id % 7` nếu chưa truyền.
    - Trong `partition_accounts_by_weekday` (`src/automation/daily_rotation.py`): phân vào giỏ `acc.rotation_day` (hoặc `(acc.id or 0) % 7` nếu trống), sau đó mới áp bộ lọc `status_filter`. Nhờ vậy lịch từng tài khoản cố định tuyệt đối và còn cho phép người vận hành đổi ngày đăng của từng nick nếu muốn.
  - Nếu `"account_id"` hoặc `"uid_modulo"`: tính trực tiếp từ `acc.id % 7` hoặc `int(acc.uid) % 7` trước khi lọc `status_filter`.

#### 2.2. Khóa Proxy Nguyên Tử Đa Tiến Trình (`src/db/repository.py`)
- Cập nhật `ProxyRepository.acquire_available_proxy(account_uid)`:
  - Mở kết nối SQLite với `BEGIN IMMEDIATE` (chặn ghi chéo giữa các tiến trình CLI, Cronjob và FastAPI Sidecar trong thời gian chờ `timeout=30s` của SQLite WAL).
  - Thực hiện `UPDATE ... WHERE id = (SELECT id FROM proxies WHERE status = 'available' AND (assigned_account_uid IS NULL OR assigned_account_uid = '') ORDER BY id ASC LIMIT 1) RETURNING *` trong một bước nguyên tử duy nhất.
- **Tự động phục hồi khóa mồ côi (`Startup Crash Recovery`)**:
  - Tạo hàm `recover_orphan_resources()` gọi khi khởi động FastAPI Sidecar (`src/api/server.py`) và trước khi chạy `daily-rotation` / `run-batch`:
    - Đối chiếu các container đang thực sự chạy và các task active trong `task_manager`; giải phóng proxy bị kẹt `working` không gắn với phiên chạy thực tế nào và chuyển các `automation_jobs` bị treo `running` từ phiên crash cũ sang `failed` (`"Interrupted by process restart"`).

---

### Phase 3: Gia cố Chống Checkpoint (Mạng, Fingerprint & Hình ảnh)

#### 3.1. Chống rò IP/QUIC & Kiểm tra IP Bắt buộc trước khi mở Facebook
- **`src/redroid/proxy_configurator.py`**:
  - Nếu `anti_checkpoint.block_quic_udp_443 == true`: chạy lệnh root trong container (`docker exec -u 0 <container> sh -c "iptables -C OUTPUT -p udp --dport 443 -j REJECT 2>/dev/null || iptables -I OUTPUT -p udp --dport 443 -j REJECT"`) để buộc Facebook App fallback từ HTTP/3 (QUIC UDP) về HTTP/2 trên TCP (đi qua HTTP Proxy).
  - Bổ sung hàm `verify_container_public_ip(container_name, expected_proxy_host=None) -> Tuple[bool, str]`: thực thi truy vấn kiểm tra IP gọn nhẹ từ bên trong container Android, xác nhận kết nối mạng qua proxy hoạt động và **không trùng với IP gốc của máy host**.
- **`src/automation/session_runner.py`**:
  - Nếu `anti_checkpoint.strict_verify_container_ip_before_launch == true` và `use_proxy == True`: kiểm tra IP ngay trong `ensure_container_running()`. Nếu rớt mạng hoặc lộ IP host -> ném ngoại lệ an toàn để hủy phiên trước khi mở `com.facebook.katana`.

#### 3.2. Deep Hardware & Vietnam SIM Carrier Spoofing
- **`src/core/fingerprint.py`**:
  - Thay dải OUI máy ảo Xen `00:16:3e` trong `generate_random_mac()` bằng bảng OUI thực tế theo `brand` của `DeviceProfile` (ví dụ Samsung `fc:aa:b6` / `d0:c5:f3`, Xiaomi `64:cc:2e` / `28:6c:07`, Google `3c:5a:b4`).
  - Mở rộng `DeviceProfile`: thêm `sim_operator_name`, `sim_operator_numeric`, `sim_country_iso` chọn ngẫu nhiên từ `anti_checkpoint.allowed_vn_carriers`, cố định gắn liền với hồ sơ thiết bị của tài khoản trong bảng `device_profiles`.
  - Mở rộng `to_build_prop_dict()`: bổ sung `ro.product.board`, `ro.hardware`, `persist.sys.timezone`, `persist.sys.locale`, `gsm.sim.operator.alpha`, `gsm.sim.operator.numeric`, `gsm.sim.operator.iso-country`.
- **`src/redroid/manager.py`**:
  - Khi tạo container cho tài khoản đã từng có `device_profile_id` trong DB (ví dụ xóa container tạo lại), **tái sử dụng đúng `DeviceProfile` cũ của tài khoản đó** thay vì sinh thiết bị mới tinh (tránh hiện tượng 1 nick liên tục đổi điện thoại mới gây checkpoint lạ).

#### 3.3. Chống trùng lặp Hash Ảnh theo Phiên đăng (`src/products/watermark.py` & `crm_service.py`)
- Thêm chế độ `unique_session: bool = True` (theo cấu hình `anti_checkpoint.per_session_image_perturbation`):
  - Thay vì trả về lại cùng một file ảnh cache cố định cho mọi tài khoản, xuất ra file tạm theo phiên (hoặc hậu tố `_{uid}_{nonce}.jpg` được dọn dẹp sau khi push vào Android):
    1. Crop ngẫu nhiên vi mô từ `0.8%` đến `2.0%` lề ảnh rồi giữ tỉ lệ tự nhiên.
    2. Điều chỉnh vi mô độ sáng & độ tương phản trong ngưỡng `0.985 – 1.015` (mắt thường không phân biệt được nhưng thay đổi hoàn toàn ma trận pixel & pHash).
    3. Xê dịch nhẹ vị trí logo/nhãn liên hệ `±4..10px` và chất lượng nén JPEG ngẫu nhiên `88..94`.
    4. Nếu `inject_device_camera_exif == true`: ghi header EXIF cơ bản (`Make`, `Model`, `DateTimeOriginal` gần thời điểm hiện tại) khớp với `DeviceProfile` của tài khoản đang chạy.

---

### Phase 4: Quản lý Lịch sử Đăng BĐS & Độ phủ Kho hàng (`post_history`)

#### 4.1. Bảng `post_history` & `PostHistoryRepository` (`src/db/database.py`, `src/db/repository.py`)
```sql
CREATE TABLE IF NOT EXISTS post_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_uid TEXT NOT NULL,
    property_id TEXT NOT NULL,
    product_code TEXT,
    action_name TEXT NOT NULL,
    target_group TEXT,
    post_type TEXT,          -- 'listing' | 'discussion' | 'marketplace'
    title TEXT,
    status TEXT DEFAULT 'published',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_post_history_prop_created ON post_history(property_id, created_at);
CREATE INDEX IF NOT EXISTS idx_post_history_acc_created ON post_history(account_uid, created_at);
```

#### 4.2. Tích hợp Chọn Sản phẩm Thông minh & Ghi nhận Lịch sử
- **`src/products/crm_service.py`**:
  - Nâng cấp `get_random_crm_property(..., account_uid=None, target_group=None)`:
    - Loại trừ các `property_id` mà `account_uid` đã đăng trong `dedup_same_property_per_account_days` ngày qua, hoặc đã đăng vào `target_group` trong `dedup_same_property_in_group_days` ngày qua (tự động nới lỏng fallback nếu kho hàng ít căn).
    - Khi `prioritize_least_posted_properties == true`: ưu tiên chọn ngẫu nhiên trong nhóm Top các căn có số lần xuất hiện trong `post_history` (7 ngày gần nhất) thấp nhất.
- **Các Action đăng bài (`single_listing.py`, `list_group_share.py`, `list_marketplace_share.py`, `post_group.py`)**:
  - Ghi bản ghi vào `PostHistoryRepository.record_post(...)` ngay sau mỗi lần bấm Đăng / Publish thành công.
- **Dashboard & API (`src/api/routes/dashboard.py`, `desktop/src/pages/OverviewPage.tsx`)**:
  - Bổ sung thống kê `posts_today`, `posts_7d` và danh sách ngắn các mã BĐS vừa đăng gần nhất trên trang Overview.

---

## 3. Danh mục File Tạo mới / Chỉnh sửa Dự kiến

| Phase | File | Thao tác | Nội dung chính |
| :---: | :--- | :---: | :--- |
| **P1** | `src/db/database.py` | Sửa | Thêm default settings cho Gemini models & Telegram |
| **P1** | `src/ai/gemini_service.py` | Sửa | Live model discovery, Primary/Fallback retry, `responseSchema`, `test_connection` |
| **P1** | `src/ai/prompt_helper.py` | Sửa | Đọc động thông tin liên hệ từ DB & Per-Account Persona |
| **P1** | `src/api/routes/settings_proxies.py` | Sửa | Thêm `GET /api/ai/models` và `POST /api/ai/test` |
| **P1** | `desktop/src/pages/SettingsProxiesPage.tsx` | Sửa | UI chọn Model động, nút Refresh Models & Test AI |
| **P1** | `src/cli/setting_cmd.py` | Sửa | Lệnh CLI `setting ai-models` & `setting test-ai` |
| **P2** | `src/automation/daily_rotation.py` | Sửa | Neo cố định `rotation_day` / `id % 7`, không lệch lịch khi nick checkpoint |
| **P2** | `src/db/repository.py` | Sửa | Khóa Proxy nguyên tử `BEGIN IMMEDIATE` + `RETURNING` & hàm recovery |
| **P2** | `src/api/server.py` | Sửa | Chạy `recover_orphan_resources()` lúc khởi động Sidecar |
| **P3** | `src/redroid/proxy_configurator.py` | Sửa | Chặn QUIC UDP 443 bằng `iptables` & hàm `verify_container_public_ip` |
| **P3** | `src/automation/session_runner.py` | Sửa | Chốt chặn kiểm tra IP container trước khi mở Facebook |
| **P3** | `src/core/fingerprint.py` & `src/redroid/manager.py` | Sửa | OUI MAC thật theo hãng, SIM Carrier VN & giữ cố định `DeviceProfile` cũ của nick |
| **P3** | `src/products/watermark.py` & `crm_service.py` | Sửa | Biến thiên vi mô ảnh theo phiên (đổi MD5/pHash) + gắn EXIF thiết bị |
| **P4** | `src/db/repository.py` & `crm_service.py` | Sửa | `PostHistoryRepository`, chọn căn ít phủ nhất & chống trùng Group |
| **P4** | `src/automation/facebook/actions/*.py` | Sửa | Ghi log lịch sử đăng bài thành công vào `post_history` |
| **P4** | `src/api/routes/dashboard.py` & `OverviewPage.tsx` | Sửa | Hiển thị chỉ số phủ tin BĐS hôm nay / 7 ngày trên Overview |
| **Test** | `tests/test_upgrade_phases.py` | Tạo mới | Bộ kiểm thử tự động cho cả 4 Phase |

---

## 4. Tiêu chí Nghiệm thu (Acceptance Criteria)

1. **Tương thích ngược 100%**: Toàn bộ lệnh `python main-cli.py ...` và giao diện Tauri v2 Desktop hoạt động bình thường với dữ liệu hiện có trong `data/manager.db` mà không cần xóa DB tạo lại.
2. **Kiểm chứng AI**: Đổi qua lại giữa `gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-4-neon` trên UI/CLI và bấm Test trả về đúng JSON `{title, description}` tiếng Việt sạch, đúng số điện thoại trong `settings`; khi giả lập lỗi `429`/`503` trên model chính, hệ thống tự động gọi sang `fallback_model` thành công.
3. **Kiểm chứng Điều phối**: Đổi trạng thái 1 tài khoản bất kỳ từ `live` sang `limited` không làm thay đổi danh sách tài khoản của bất kỳ ngày nào khác trong `python main-cli.py run daily-rotation --dry-run`.
4. **Kiểm chứng Chống Checkpoint**:
   - Hai lần xuất ảnh cho cùng 1 căn BĐS sinh ra 2 file có mã SHA256/MD5 và pHash khác nhau, kích thước hiển thị đẹp, rõ nét.
   - Địa chỉ MAC của `DeviceProfile` mới không còn tiền tố máy ảo `00:16:3e`.
   - Container bị lỗi proxy sẽ bị chặn ngay trước bước mở app Facebook.
5. **Build & Test**:
   - `pytest` vượt qua 100% test cases (cả bộ test cũ và `tests/test_upgrade_phases.py`).
   - `cd desktop && npm run build` biên dịch TypeScript & Vite thành công không lỗi.
