# Social Uploader (YouTube, Facebook Page, TikTok via Cookies)

CLI standalone untuk auto-upload + schedule video vertikal sekaligus ke **YouTube Shorts**, **Facebook Page Reels (Meta Business Suite)**, dan **TikTok** menggunakan browser cookies (tanpa perlu setup OAuth / Meta Developer App).

## 1. Setup Cookies
Export cookies dari Chrome (pakai ekstensi *Get cookies.txt LOCALLY* untuk `.txt` atau *Cookie-Editor* untuk `.json`), lalu simpan di folder `credentials/`:

- `credentials/youtube_cookies.txt` (dari `https://studio.youtube.com`)
- `credentials/facebook_cookies.txt` (dari `https://business.facebook.com`)
- `credentials/tiktok_cookies.txt` (dari `https://www.tiktok.com`)

Jika punya lebih dari 1 Facebook Page, tambahkan di `.env`:
```env
FB_PAGE_ID="123456789012345"
```

Cek apakah cookies terbaca dengan benar:
```bash
python3 upload.py --check-cookies
```

## 2. Cara Pakai

Cara paling singkat — cukup berikan folder episode dan tanggal/jadwal (video `.mp4`, `thumbnail.png`, judul & caption per platform dari `social-metadata.txt` otomatis terdeteksi):
```bash
python3 upload.py /Users/auri/fuad/PROJECT/YT/remotion-vertical/output/series-01-otak-kita/episode-04-aroma-memori "2026-12-12 19:30"
```
Atau dengan flag eksplisit (`--dir`, `--schedule`, `--headed`):
```bash
python3 upload.py \
  --dir /Users/auri/fuad/PROJECT/YT/remotion-vertical/output/series-01-otak-kita/episode-04-aroma-memori \
  --schedule "tomorrow malam" \
  --headed
```

Upload manual dengan `--video`, `--title`, `--caption`:
```bash
python3 upload.py \
  --video /Users/auri/fuad/PROJECT/YT/remotion-vertical/output/video.mp4 \
  --title "Judul Video #Shorts" \
  --caption "Deskripsi video lengkap #Shorts #Tips" \
  --upload all \
  --schedule "tomorrow malam"
```

Upload ke platform tertentu saja (bisa pakai singkatan `yt`, `fb`, `tt`):
```bash
python3 upload.py --video video.mp4 --title "Judul" --upload yt,fb --schedule "2026-12-12 19:30"
```

Jalankan dengan browser terlihat (disarankan saat tes pertama kali):
```bash
python3 upload.py --video video.mp4 --title "Judul" --upload yt --schedule "+2h" --headed
```

## Catatan
- Script otomatis memakai Python venv dari `/Users/auri/fuad/PROJECT/YT/auto-short/.venv`.
- Jika terjadi error UI saat upload YouTube/Facebook, screenshot otomatis disimpan di folder `logs/` untuk memudahkan pengecekan.
- Batas jadwal: TikTok (20 menit – 10 hari), Facebook Meta Business Suite (20 menit – 29 hari), YouTube Studio (kelipatan 15 menit).
