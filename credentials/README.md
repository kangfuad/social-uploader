# Setup Cookies (YouTube, Facebook, TikTok)

Taruh file cookies hasil export browser Chrome ke folder `credentials/` ini.
Format yang didukung: **Netscape `.txt`** (rekomendasi, dari ekstensi Chrome *Get cookies.txt LOCALLY*) atau **JSON `.json`** (dari *Cookie-Editor*).

## File yang Dibutuhkan
1. **YouTube:** `credentials/youtube_cookies.txt` (atau `.json`)
   - Buka `https://studio.youtube.com` dalam kondisi sudah login di Chrome, lalu export cookies.
2. **Facebook Page:** `credentials/facebook_cookies.txt` (atau `.json`)
   - Buka `https://business.facebook.com` dalam kondisi sudah login di Chrome, lalu export cookies.
3. **TikTok:** `credentials/tiktok_cookies.txt`
   - Buka `https://www.tiktok.com` dalam kondisi sudah login di Chrome, lalu export cookies (bisa juga copy langsung dari `auto-quotes/credentials/tiktok_cookies.txt`).

## Opsional (`.env`)
Jika kamu punya lebih dari 1 Facebook Page, tambahkan ID Page di file `.env` di root `social-uploader/`:
```env
FB_PAGE_ID="123456789012345"
```
(Lihat angka `asset_id=` di URL saat membuka Meta Business Suite.)
