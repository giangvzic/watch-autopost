# watch-autopost

Mỗi sáng: chọn thương hiệu kế tiếp → tìm tin (RSS) và ảnh thật → Gemini viết 3 phiên bản → gửi Telegram.
Bạn bấm **Duyệt** → bài vào hàng chờ Buffer → lên Threads, TikTok. Facebook cá nhân thì bot gửi sẵn chữ và ảnh để bạn đăng tay. Không có gì được đăng khi chưa duyệt.

## Nguồn ảnh, theo thứ tự ưu tiên
1. `library/<thương hiệu>/`: ảnh/video bạn tự chụp, đã xin phép, hoặc press kit. Khai báo trong `library/credits.yaml`.
2. Wikimedia Commons: chỉ CC0, phạm vi công cộng, CC BY, CC BY-SA. Tự ghi tên tác giả.
3. `official_links` trong `config.yaml`: đăng link trang chính hãng, nền tảng tự hiện ảnh xem trước. Không áp dụng cho TikTok.

Bộ lọc loại các file Wikimedia được gắn nhãn AI, logo, bản vẽ. Nó không nhận ra ảnh AI không gắn nhãn, nên hãy nhìn ảnh trước khi duyệt.

## Cài đặt
1. Tạo repo GitHub **public** và đưa thư mục này lên. Public để dùng Pages và Actions miễn phí; ai cũng xem được bài nháp và ảnh trong `library/`.
2. Settings → Pages → Deploy from a branch → `main`, thư mục `/ (root)`.
3. Buffer: nối Threads, TikTok (và Facebook Page nếu có, khi đó đổi `manual: []` trong `config.yaml`); đặt lịch đăng cho từng kênh; tạo API key.
4. Telegram: tạo bot bằng @BotFather, nhắn cho bot một tin, mở `https://api.telegram.org/bot<TOKEN>/getUpdates` để lấy `chat.id`.
5. Gemini: tạo key ở Google AI Studio, không bật thanh toán.
6. Settings → Environments → `github-pages` → Environment secrets (hoặc Repository secrets), thêm: `GEMINI_API_KEY`, `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `BUFFER_API_KEY`.
7. Actions → autopost → Run workflow → `check`. Ổn thì chạy `prepare`, bấm Duyệt trong Telegram, rồi chạy `publish`.
8. Khi mọi thứ ổn, bật lịch tự động: Settings → Secrets and variables → Actions → tab **Variables**, thêm `AUTOPOST_ENABLED` = `true`. Xoá biến này để tạm dừng.

Kiểm thử: `pip install -r requirements.txt pytest && python -m pytest`

## Việc phải làm trước 14/4/2027
Buffer sẽ bỏ cách gửi ảnh/video bằng `url` vào ngày đó, thay bằng tải file lên rồi gửi `id`.
Bản này đang dùng `url`; cần sửa `Buffer.create` trong `autopost/services.py` trước hạn, nếu không bài có ảnh sẽ báo lỗi.
