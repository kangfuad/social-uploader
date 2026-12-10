"""TikTok Video Uploader using tiktok-uploader / Playwright.

Handles session cookie authentication, direct local MP4 upload,
thumbnail generation, and native server-side scheduling.
"""

import datetime
import logging
import os
from pathlib import Path
import subprocess
from typing import Any, Dict, Optional, Union

from dotenv import load_dotenv
import pytz  # type: ignore[untyped-import]

from src.cookies import load_playwright_cookies, save_session_cookies
from src.schedule_manager import ScheduleInfo

logger = logging.getLogger(__name__)

# Patch pytz.UTC.localize to safely handle already-aware datetimes without raising ValueError
_orig_utc_localize = getattr(pytz.UTC, "localize")


def _safe_utc_localize(dt: datetime.datetime, is_dst: bool = False) -> datetime.datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(pytz.UTC)
    return _orig_utc_localize(dt, is_dst=is_dst)


setattr(pytz.UTC, "localize", _safe_utc_localize)


def _generate_thumbnail(video_path: Path) -> Optional[Path]:
    """Generates a high-quality JPG thumbnail frame from video using FFmpeg."""
    base_dir = Path(__file__).resolve().parent.parent
    cache_dir = base_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    thumb_path = cache_dir / f"thumb_{video_path.stem}.jpg"
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        "00:00:03",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(thumb_path),
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        if thumb_path.exists() and thumb_path.stat().st_size > 0:
            return thumb_path
    except Exception as e:
        logger.warning("[TIKTOK] Could not generate thumbnail with ffmpeg: %s", e)
    return None


def get_tiktok_auth_config(credentials_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Resolves TikTok authentication via sessionid or cookies file.

    Priority:
    1. credentials/tiktok_cookies.txt (Netscape cookies format)
    2. credentials/tiktok_cookies.json
    3. .env TIKTOK_SESSION_ID or TIKTOK_COOKIES_PATH
    """
    base_dir = Path(__file__).resolve().parent.parent
    creds_dir = credentials_dir or (base_dir / "credentials")
    creds_dir.mkdir(parents=True, exist_ok=True)

    # 1. Check cookies file in credentials dir (.txt or .json)
    cookie_txt = creds_dir / "tiktok_cookies.txt"
    if cookie_txt.exists() and cookie_txt.stat().st_size > 0:
        logger.info("[TIKTOK] Menggunakan file cookies: %s", cookie_txt.name)
        return {"cookies": str(cookie_txt)}

    cookie_json = creds_dir / "tiktok_cookies.json"
    if cookie_json.exists() and cookie_json.stat().st_size > 0:
        cookies = load_playwright_cookies(cookie_json)
        cache_dir = base_dir / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        converted_txt = cache_dir / "tiktok_cookies_from_json.txt"
        lines = ["# Netscape HTTP Cookie File"]
        for c in cookies:
            domain = c["domain"]
            include_sub = "TRUE" if domain.startswith(".") else "FALSE"
            path = c.get("path", "/")
            secure = "TRUE" if c.get("secure") else "FALSE"
            expires = str(int(c.get("expires", 0)))
            lines.append(f"{domain}\t{include_sub}\t{path}\t{secure}\t{expires}\t{c['name']}\t{c['value']}")
        converted_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
        logger.info("[TIKTOK] Menggunakan cookies dari %s (%d entries)", cookie_json.name, len(cookies))
        return {"cookies": str(converted_txt)}

    # 2. Check .env
    env_file = base_dir / ".env"
    if env_file.exists():
        load_dotenv(env_file)

    cookies_env = os.getenv("TIKTOK_COOKIES_PATH", "").strip()
    if cookies_env and Path(cookies_env).exists():
        logger.info("[TIKTOK] Menggunakan cookies dari TIKTOK_COOKIES_PATH: %s", cookies_env)
        return {"cookies": str(Path(cookies_env).resolve())}

    session_id = os.getenv("TIKTOK_SESSION_ID", "").strip()
    if session_id:
        logger.info("[TIKTOK] Menggunakan TIKTOK_SESSION_ID dari .env")
        return {"sessionid": session_id}

    raise ValueError(
        "[TIKTOK] Kredensial TikTok belum diatur!\n\n"
        "Pilih salah satu cara setup berikut:\n"
        "1. Tambahkan di file .env:\n"
        '   TIKTOK_SESSION_ID="sessionid_anda_dari_browser"\n\n'
        "   (Cara ambil: Buka tiktok.com di Chrome > F12 > Tab 'Application' > 'Cookies' > salin nilai 'sessionid')\n\n"
        "2. ATAU letakkan file cookies hasil export di:\n"
        f"   {cookie_txt}"
    )


def upload_tiktok_video(
    video_path: Union[str, Path],
    caption: str,
    thumbnail_path: Optional[Union[str, Path]] = None,
    schedule_info: Optional[ScheduleInfo] = None,
    credentials_dir: Optional[Path] = None,
    headless: bool = True,
) -> Dict[str, Any]:
    """Uploads a video to TikTok with optional scheduling.

    Args:
        video_path: Path to MP4 video.
        caption: Caption text including quote, lyrics, and hashtags (max 2200 chars).
        schedule_info: Optional ScheduleInfo object.
        credentials_dir: Optional custom credentials folder.
        headless: Run browser in headless mode (default True).

    Returns:
        Dict with status ('published' or 'scheduled'), platform, and url.
    """
    v_file = Path(video_path).resolve()
    if not v_file.exists():
        raise FileNotFoundError(f"Video file not found for TikTok upload: {v_file}")

    auth_kwargs = get_tiktok_auth_config(credentials_dir=credentials_dir)

    # Lazy import to avoid loading browser dependencies unless TikTok upload is triggered
    try:
        from tiktok_uploader.upload import upload_video  # type: ignore[missing-import]
    except ImportError as e:
        raise ImportError(
            f"[TIKTOK] Dependensi tiktok-uploader belum terpasang: {e}.\n"
            "Jalankan: uv pip install tiktok-uploader playwright"
        )

    # Generate high-res cover frame
    thumb_file = _generate_thumbnail(v_file)

    # Format caption: ensure "Follow" instead of "Subscribe" and "#TikTok"
    formatted_caption = (
        caption.strip()
        .replace("Like dan Subscribe", "Like dan Follow")
        .replace("like dan subscribe", "like dan follow")
        .replace("Subscribe", "Follow")
        .replace("subscribe", "follow")
        .replace("#Shorts", "#TikTok")
        .replace("#shorts", "#tiktok")
    )
    if len(formatted_caption) > 2200:
        formatted_caption = formatted_caption[:2197] + "..."

    # Schedule validation
    schedule_dt: Optional[datetime.datetime] = None
    is_scheduled = schedule_info is not None

    if is_scheduled and schedule_info is not None:
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        max_tiktok_date = now_utc + datetime.timedelta(days=10)
        min_tiktok_date = now_utc + datetime.timedelta(minutes=20)

        if schedule_info.utc_dt > max_tiktok_date:
            raise ValueError(
                f"[TIKTOK] Batas maksimal jadwal TikTok adalah 10 hari ke depan.\n"
                f"  Jadwal yang diminta : {schedule_info.display_24h}\n"
                f"  Batas maksimal      : {max_tiktok_date.astimezone(schedule_info.local_dt.tzinfo).strftime('%Y-%m-%d %H:%M %Z')}\n"
                f"  Saran               : Gunakan tanggal dalam rentang 10 hari (contoh: '2026-10-05')."
            )
        if schedule_info.utc_dt < min_tiktok_date:
            raise ValueError(
                f"[TIKTOK] Jadwal TikTok harus minimal 20 menit dari sekarang.\n"
                f"  Jadwal yang diminta: {schedule_info.display_24h}"
            )

        # Pass naive local datetime so tiktok_uploader converts it safely via schedule.astimezone(timezone)
        # without triggering pytz.UTC.localize on an already-aware datetime.
        schedule_dt = schedule_info.local_dt.replace(tzinfo=None)

        logger.info(
            "[TIKTOK] Menjadwalkan di server TikTok:\n"
            "  Waktu Tayang    : %s (%s)\n"
            "  Target UTC      : %s\n"
            "  Slot            : %s",
            schedule_info.display_24h,
            schedule_info.display_12h,
            schedule_info.youtube_publish_at,
            schedule_info.slot_name,
        )
    else:
        logger.info("[TIKTOK] Mode: Langsung Publish")

    logger.info("[TIKTOK] Mengunggah Video (%s, %.2f MB)...", v_file.name, v_file.stat().st_size / (1024 * 1024))

    # Patch tiktok_uploader to auto-dismiss TikTok tutorial joyride popups
    import tiktok_uploader.upload as tu  # type: ignore[missing-import]

    _orig_remove_cookies = getattr(tu, "_remove_cookies_window", None)
    _orig_set_desc = getattr(tu, "_set_description", None)
    _orig_set_schedule = getattr(tu, "_set_schedule_video", None)
    _orig_set_cover = getattr(tu, "_set_cover", None)
    _orig_post_video = getattr(tu, "_post_video", None)
    _orig_complete_upload_form = getattr(tu, "complete_upload_form", None)

    def _dismiss_modals(page: Any) -> None:
        """Safely close any popups, joyride overlays, or blocking dialogs."""
        try:
            from tiktok_uploader import config as t_config  # type: ignore[missing-module-attribute]
            exit_xpath = getattr(t_config.selectors.upload.cover, "exit_cover_container", "//div[@class='jsx-3186560874']")
            close_selectors = [
                "//div[@role='dialog']//button[@aria-label='Close' or contains(@class, 'close')]",
                "//div[@role='dialog']//button[contains(., 'Cancel') or contains(., 'Batal') or contains(., 'Discard') or contains(., 'Keluar') or contains(., 'Tinggalkan')]",
                "//button[contains(@class, 'modal-close') or @aria-label='Close']",
                f"xpath={exit_xpath}",
            ]
            for sel in close_selectors:
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible(timeout=500):
                        btn.click(timeout=500)
                except Exception:
                    pass

            try:
                page.keyboard.press("Escape")
            except Exception:
                pass

            page.evaluate("""() => {
                // Click any leave / discard / ok button in floating dialogs
                document.querySelectorAll('div[data-floating-ui-portal] button, div[role=\"dialog\"] button, .common-modal-footer button').forEach(b => {
                    const txt = (b.innerText || '').toLowerCase().trim();
                    if (txt.includes('leave') || txt.includes('discard') || txt.includes('tinggalkan') || txt.includes('buang') || txt.includes('keluar') || txt.includes('ya') || txt.includes('yes')) {
                        b.click();
                    }
                });
                const joyride = document.getElementById('react-joyride-portal');
                if (joyride) joyride.remove();
                const overlays = document.querySelectorAll('[data-floating-ui-portal], .react-joyride__overlay, [data-test-id=\"overlay\"], .tiktok-modal__mask');
                overlays.forEach(el => el.remove());
                const videoEditor = document.querySelector('.ScreenGestureOverlay__root');
                if (videoEditor) {
                    const dlg = videoEditor.closest('[role=\"dialog\"]') || videoEditor.parentElement;
                    if (dlg) dlg.remove();
                }
                const dialogs = document.querySelectorAll('div[role=\"dialog\"]');
                dialogs.forEach(d => d.remove());
                document.body.style.overflow = 'auto';
            }""")
        except Exception:
            pass

    def _safe_remove_cookies_and_overlays(page: Any) -> None:
        if _orig_remove_cookies:
            try:
                _orig_remove_cookies(page)
            except Exception:
                pass
        _dismiss_modals(page)

    def _safe_set_cover(page: Any, cover_path: str) -> None:
        import time
        from tiktok_uploader import config as t_config  # type: ignore[missing-module-attribute]

        if not cover_path or not Path(cover_path).exists():
            return

        logger.info("[TIKTOK] Memeriksa opsi custom cover thumbnail: %s", Path(cover_path).name)
        confirmed = False

        try:
            _dismiss_modals(page)

            # Cari tombol 'Edit cover' / 'Edit sampul'
            # PENTING: Jangan klik tombol 'Edit video'
            edit_cover_selectors = [
                "//button[contains(., 'Edit cover') or contains(., 'Edit sampul') or contains(., 'Ganti sampul')]",
                "//div[contains(@class, 'cover') and not(contains(@class, 'video'))]//button[not(contains(., 'video'))]",
                "//div[contains(@class, 'cover') and not(contains(@class, 'video'))]//*[contains(text(), 'Edit') or contains(text(), 'Sampul') or contains(text(), 'Ganti')]",
                f"xpath={t_config.selectors.upload.cover.edit_cover_button}",
            ]

            modal_opened = False
            for sel in edit_cover_selectors:
                try:
                    btns = page.locator(sel).all()
                    for btn in btns:
                        if not btn.is_visible(timeout=1000):
                            continue
                        text = (btn.inner_text() or "").strip().lower()
                        # Strict check: abaikan jika tombol video editor
                        if "video" in text and "cover" not in text and "sampul" not in text:
                            continue
                        btn.click(timeout=2000)
                        modal_opened = True
                        break
                    if modal_opened:
                        break
                except Exception:
                    continue

            if not modal_opened:
                logger.info("[TIKTOK] Menu upload custom cover tidak tersedia di web, menggunakan frame video awal.")
                return

            time.sleep(1)

            # Cari tab 'Upload cover' / 'Unggah sampul'
            upload_tab_selectors = [
                "//*[contains(text(), 'Upload cover') or contains(text(), 'Unggah sampul')]",
                f"xpath={t_config.selectors.upload.cover.upload_cover_tab}",
                "//div[@role='tab' and (contains(., 'Upload') or contains(., 'Unggah'))]",
            ]

            for sel in upload_tab_selectors:
                try:
                    tab = page.locator(sel).first
                    if tab.is_visible(timeout=2000):
                        tab.click(timeout=2000)
                        time.sleep(0.5)
                        break
                except Exception:
                    continue

            # Upload file cover
            file_input_selectors = [
                f"xpath={t_config.selectors.upload.cover.upload_cover}",
                "//input[@type='file' and (contains(@accept, 'image') or @accept='image/png, image/jpeg, image/jpg')]",
            ]

            file_uploaded = False
            for sel in file_input_selectors:
                try:
                    inp = page.locator(sel).first
                    inp.set_input_files(cover_path, timeout=5000)
                    file_uploaded = True
                    logger.info("[TIKTOK] File thumbnail diunggah ke editor cover, mencari tombol Simpan/Confirm...")
                    time.sleep(2)
                    break
                except Exception:
                    continue

            confirmed = False
            if file_uploaded:
                confirm_selectors = [
                    f"xpath={t_config.selectors.upload.cover.upload_confirmation}",
                    "//div[@role='dialog' or contains(@class, 'Modal') or contains(@class, 'modal')]//button[contains(., 'Confirm') or contains(., 'Save') or contains(., 'Konfirmasi') or contains(., 'Simpan') or contains(., 'Done') or contains(., 'Selesai')]",
                    "//button[normalize-space(.)='Confirm' or normalize-space(.)='Save' or normalize-space(.)='Konfirmasi' or normalize-space(.)='Simpan']",
                    "//button[contains(@class, 'TUXButton--primary') and (contains(., 'Confirm') or contains(., 'Save') or contains(., 'Konfirmasi') or contains(., 'Simpan') or contains(., 'Done'))]",
                ]

                for sel in confirm_selectors:
                    try:
                        c_btn = page.locator(sel).last
                        if c_btn.is_visible(timeout=3000):
                            c_btn.click(timeout=3000)
                            logger.info("[TIKTOK] Berhasil mengonfirmasi cover thumbnail!")
                            confirmed = True
                            time.sleep(1.5)
                            break
                    except Exception:
                        continue
                if not confirmed:
                    logger.warning("[TIKTOK] Tombol Confirm/Save cover tidak ditemukan; menutup modal cover.")
            else:
                logger.info("[TIKTOK] Tab upload custom cover tidak tersedia di akun ini, menggunakan frame video awal.")

        except Exception as e:
            logger.warning("[TIKTOK] Custom cover dilewati: %s (menggunakan frame video awal)", e)
        finally:
            if not confirmed:
                _dismiss_modals(page)

    def _safe_set_description(page: Any, description: str) -> None:
        import time
        from tiktok_uploader import config as t_config  # type: ignore[missing-module-attribute]

        if description is None:
            return

        logger.info("[TIKTOK] Mengatur deskripsi dan membersihkan nama file otomatis...")

        _dismiss_modals(page)

        # Grant clipboard permissions for seamless paste
        try:
            page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        except Exception:
            pass

        desc_xpath = getattr(t_config.selectors.upload, "description", "//div[@contenteditable='true']")
        desc_locator = page.locator(f"xpath={desc_xpath}")
        try:
            desc_locator.wait_for(state="visible", timeout=t_config.implicit_wait * 1000)
        except Exception:
            pass

        try:
            desc_locator.scroll_into_view_if_needed()
            desc_locator.click(timeout=5000)
        except Exception as e:
            logger.warning("[TIKTOK] desc_locator.click normal gagal (%s), force focus via JS...", e)
            _dismiss_modals(page)
            try:
                desc_locator.click(force=True, timeout=5000)
            except Exception:
                pass
        time.sleep(0.3)

        # 1. Bersihkan nama file default tanpa merusak DOM / state internal DraftJS
        page.evaluate("""() => {
            const el = document.querySelector("div[contenteditable='true']");
            if (el) {
                el.focus();
                document.execCommand('selectAll', false, null);
                document.execCommand('delete', false, null);
            }
        }""")
        page.keyboard.press("Backspace")
        time.sleep(0.3)

        # 2. Tempel (Paste) deskripsi lengkap secara utuh
        pasted = False
        try:
            page.evaluate("text => navigator.clipboard.writeText(text)", description)
            page.keyboard.press("Meta+v")
            page.keyboard.press("Control+v")
            time.sleep(0.5)
            rem = (desc_locator.inner_text() or "").strip()
            if len(rem) > 20:
                pasted = True
        except Exception as e:
            logger.warning("[TIKTOK] Clipboard paste gagal (%s), beralih ke fallback...", e)

        # Fallback jika clipboard terhalang
        if not pasted:
            logger.info("[TIKTOK] Menggunakan fallback execCommand insertText...")
            page.evaluate("""(text) => {
                const el = document.querySelector("div[contenteditable='true']");
                if (el) {
                    el.focus();
                    document.execCommand('insertText', false, text);
                }
            }""", description)
            time.sleep(0.5)

        logger.info("[TIKTOK] Deskripsi berhasil diatur secara utuh tanpa nama file.")

    def _safe_pick_date(page: Any, target_year: int, target_month: int, target_day: int) -> None:
        import time
        logger.info("[TIKTOK] Memilih tanggal jadwal: %d-%02d-%02d...", target_year, target_month, target_day)

        # 1. Buka kotak / dropdown tanggal
        date_trigger = page.locator('[aria-label="Select date"], .schedule-picker [data-icon="Calendar"]').first
        date_opened = False
        try:
            date_trigger.scroll_into_view_if_needed()
            date_trigger.click(timeout=5000)
            date_opened = True
            logger.info("[TIKTOK] Berhasil membuka date picker via trigger.")
        except Exception as e:
            logger.warning("[TIKTOK] Klik date trigger gagal (%s), mencoba fallback...", e)
            res = page.evaluate("""() => {
                const trigger = document.querySelector('[aria-label="Select date"], .schedule-picker [data-icon="Calendar"]');
                if (trigger) {
                    const target = trigger.closest('[role="combobox"]') || trigger;
                    target.scrollIntoView({ block: 'center' });
                    target.click();
                    return true;
                }
                return false;
            }""")
            date_opened = res

        time.sleep(1)

        # 2. Cek bulan di kalender dan navigasi jika berbeda
        month_names_id = ["januari", "februari", "maret", "april", "mei", "juni", "juli", "agustus", "september", "oktober", "november", "desember"]
        month_names_en = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]

        for _ in range(12):
            cur_month_str = ""
            try:
                cur_month_str = (page.locator('.DatePicker__titleMonth').inner_text() or "").strip().lower()
            except Exception:
                pass

            cur_month = -1
            for idx in range(12):
                if month_names_id[idx] in cur_month_str or month_names_en[idx] in cur_month_str:
                    cur_month = idx + 1
                    break

            if cur_month == -1 or cur_month == target_month:
                break

            if cur_month < target_month:
                next_btn = page.locator('button[aria-label="Next month"], button.DatePicker__nav:last-of-type').first
                next_btn.click()
            else:
                prev_btn = page.locator('button[aria-label="Previous month"], button.DatePicker__nav:first-of-type').first
                prev_btn.click()
            time.sleep(0.5)

        # 3. Klik tanggal target
        day_str = str(target_day)
        day_clicked = False
        try:
            day_btn = page.locator(f'button.DatePicker__day[data-outside="false"]:text-is("{day_str}")').first
            if day_btn.count() > 0:
                day_btn.scroll_into_view_if_needed()
                day_btn.click()
                day_clicked = True
            else:
                fallback_day = page.locator(f'button.DatePicker__day:text-is("{day_str}")').last
                fallback_day.scroll_into_view_if_needed()
                fallback_day.click()
                day_clicked = True
        except Exception as e:
            logger.warning("[TIKTOK] Klik Playwright locator pada hari %s gagal (%s), mencoba JS click...", day_str, e)
            res = page.evaluate("""(targetD) => {
                const days = Array.from(document.querySelectorAll('button.DatePicker__day, [role="gridcell"] button, td button')).filter(b => {
                    const t = b.innerText.trim();
                    const outside = b.getAttribute('data-outside') === 'true';
                    const disabled = b.getAttribute('data-disabled') === 'true' || b.disabled;
                    return t === String(targetD) && !outside && !disabled;
                });
                if (days.length > 0) {
                    days[0].click();
                    return true;
                }
                return false;
            }""", target_day)
            day_clicked = res

        logger.info("[TIKTOK] Hasil pemilihan tanggal %d: %s", target_day, day_clicked)
        time.sleep(0.5)

    def _safe_pick_time(page: Any, target_hour: int, target_minute: int) -> None:
        import time
        valid_minute = (target_minute // 5) * 5
        h_str = f"{target_hour:02d}"
        m_str = f"{valid_minute:02d}"
        logger.info("[TIKTOK] Memilih jam jadwal: %s:%s (kelipatan 5 menit)...", h_str, m_str)

        # 1. Buka kotak / dropdown waktu
        time_trigger = page.locator('[aria-label="Select time"], .schedule-picker [data-icon="Clock"]').first
        try:
            time_trigger.scroll_into_view_if_needed()
            time_trigger.click(timeout=5000)
            logger.info("[TIKTOK] Berhasil membuka time picker via trigger.")
        except Exception as e:
            logger.warning("[TIKTOK] Klik time trigger gagal (%s), mencoba JS click...", e)
            page.evaluate("""() => {
                const trigger = document.querySelector('[aria-label="Select time"], .schedule-picker [data-icon="Clock"]');
                if (trigger) {
                    const target = trigger.closest('[role="combobox"]') || trigger;
                    target.scrollIntoView({ block: 'center' });
                    target.click();
                }
            }""")
        time.sleep(1)

        # 2. Klik jam dan menit di dalam popover menggunakan Playwright locator asli
        h_clicked = False
        m_clicked = False

        try:
            btn_h = page.locator(f'[aria-label="Hours"] button:text-is("{h_str}")').first
            btn_h.scroll_into_view_if_needed()
            time.sleep(0.3)
            btn_h.click()
            h_clicked = True
        except Exception as e:
            logger.warning("[TIKTOK] Gagal memilih jam %s via Playwright locator: %s", h_str, e)

        try:
            btn_m = page.locator(f'[aria-label="Minutes"] button:text-is("{m_str}")').first
            btn_m.scroll_into_view_if_needed()
            time.sleep(0.3)
            btn_m.click()
            m_clicked = True
        except Exception as e:
            logger.warning("[TIKTOK] Gagal memilih menit %s via Playwright locator: %s", m_str, e)

        # Fallback JS jika Playwright locator terkendala
        if not h_clicked or not m_clicked:
            fb = page.evaluate("""({ hStr, mStr }) => {
                const res = { hour: false, minute: false };
                const hourCol = document.querySelector('[aria-label="Hours"], .TimePicker__column:first-child');
                if (hourCol) {
                    const b = Array.from(hourCol.querySelectorAll('button')).find(el => el.innerText.trim() === hStr);
                    if (b) { b.click(); res.hour = true; }
                }
                const minCol = document.querySelector('[aria-label="Minutes"], .TimePicker__column:last-child');
                if (minCol) {
                    const b = Array.from(minCol.querySelectorAll('button')).find(el => el.innerText.trim() === mStr);
                    if (b) { b.click(); res.minute = true; }
                }
                return res;
            }""", {"hStr": h_str, "mStr": m_str})
            if not h_clicked: h_clicked = fb.get("hour", False)
            if not m_clicked: m_clicked = fb.get("minute", False)

        logger.info("[TIKTOK] Pilihan jam & menit terpasang: Hour=%s, Minute=%s", h_clicked, m_clicked)
        time.sleep(0.5)

        # 3. Tutup popover waktu jika masih terbuka
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        time.sleep(0.5)

    def _safe_set_schedule_video(page: Any, schedule: datetime.datetime) -> None:
        import time

        _dismiss_modals(page)

        timezone_str = page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
        driver_timezone = pytz.timezone(timezone_str)
        local_schedule = schedule.astimezone(driver_timezone)

        target_year = local_schedule.year
        target_month = local_schedule.month
        target_day = local_schedule.day
        target_hour = local_schedule.hour
        target_minute = local_schedule.minute

        logger.info("[TIKTOK] Menyiapkan jadwal video: %s-%02d-%02d %02d:%02d (%s)...",
                    target_year, target_month, target_day, target_hour, target_minute, timezone_str)

        # 1. Aktifkan radio Schedule jika belum aktif
        schedule_active = page.evaluate("""() => {
            const schedRadio = document.querySelector('input[name="postSchedule"][value="schedule"]');
            if (schedRadio && schedRadio.checked) return 'radio_already_checked';
            const labels = Array.from(document.querySelectorAll('label, div, span')).filter(l => {
                const t = (l.innerText || '').trim().toLowerCase();
                return t === 'jadwalkan' || t === 'schedule' || t.startsWith('jadwalkan') || t.startsWith('schedule');
            });
            if (labels.length > 0) {
                labels[0].click();
                return 'label_clicked';
            }
            return 'not_found';
        }""")
        logger.info("[TIKTOK] Pengaktifan mode Schedule: %s", schedule_active)
        time.sleep(2)

        # 2. Atur tanggal dan jam
        _safe_pick_date(page, target_year, target_month, target_day)
        _safe_pick_time(page, target_hour, target_minute)

        # 3. Verifikasi nilai akhir input di halaman
        final_check = page.evaluate(r"""() => {
            const dateTrigger = document.querySelector('[aria-label="Select date"]');
            const timeTrigger = document.querySelector('[aria-label="Select time"]');
            const btn = document.querySelector('[data-e2e="post_video_button"]');
            return {
                date: dateTrigger ? dateTrigger.innerText.trim() : null,
                time: timeTrigger ? timeTrigger.innerText.trim() : null,
                buttonText: btn ? btn.innerText.trim() : null
            };
        }""")
        logger.info("[TIKTOK] Verifikasi jadwal di halaman: Tanggal=%s, Jam=%s, Tombol=%s",
                    final_check.get("date"), final_check.get("time"), final_check.get("buttonText"))

    def _safe_post_video(page: Any) -> None:
        import time
        from tiktok_uploader import config as t_config  # type: ignore[missing-module-attribute]

        logger.info("[TIKTOK] Mengonfirmasi pengiriman video...")
        _dismiss_modals(page)

        # 1. Pastikan video selesai diunggah dan tombol Post / Schedule sudah aktif (enabled)
        post_btn = page.locator("//button[@data-e2e='post_video_button']").first
        upload_ready = False
        max_upload_wait_sec = 180
        start_wait = time.time()

        while time.time() - start_wait < max_upload_wait_sec:
            btn_state = page.evaluate(r"""() => {
                const b = document.querySelector('[data-e2e="post_video_button"], button.Button__root--type-primary');
                if (!b) return false;
                const dis = b.disabled;
                const d = b.getAttribute('data-disabled');
                const ad = b.getAttribute('aria-disabled');
                const cls = (b.className || '').toLowerCase();
                if (dis || d === 'true' || ad === 'true' || cls.includes('disabled') || cls.includes('is-disabled')) {
                    return false;
                }
                return true;
            }""")
            if btn_state:
                upload_ready = True
                break
            time.sleep(1.5)

        if not upload_ready:
            raise RuntimeError(f"[TIKTOK] Video belum siap terkirim setelah {max_upload_wait_sec} detik (tombol masih nonaktif).")

        # 2. Klik tombol Schedule / Post
        btn_text = ""
        try:
            btn_text = (post_btn.inner_text() or "").strip()
            post_btn.scroll_into_view_if_needed()
            post_btn.click(timeout=10000)
            logger.info("[TIKTOK] Tombol utama '%s' telah diklik.", btn_text)
        except Exception as e:
            logger.warning("[TIKTOK] Klik tombol normal gagal (%s), mencoba fallback JS click...", e)
            page.evaluate("""() => {
                const btn = document.querySelector("button[data-e2e='post_video_button'], .Button__root--type-primary");
                if (btn) btn.click();
            }""")

        time.sleep(1.5)

        # 3. Handle modal konfirmasi / Continue to post (e.g. copyright check still running)
        # TikTok menampilkan dialog "Continue to post? We're still checking your video... Post now / Cancel"
        # Tombol konfirmasi menggunakan kelas TUXButton--primary atau primary button di modal
        start_time = time.time()
        confirmed = False
        success_phrases = [
            "your video has been uploaded",
            "your video is scheduled",
            "scheduled to be published",
            "video published",
            "video anda telah diunggah",
            "telah dijadwalkan",
            "video dijadwalkan",
            "manage your videos",
            "upload another video",
            "kelola video",
            "unggah video lain",
            "post another video",
        ]

        while time.time() - start_time < t_config.explicit_wait:
            modal_clicked = page.evaluate("""() => {
                const btns = Array.from(document.querySelectorAll('.TUXButton--primary, [class*="modal"] button, [data-floating-ui-portal] button'));
                for (const b of btns) {
                    const txt = (b.innerText || '').trim().toLowerCase();
                    if ((txt.includes('post') || txt.includes('schedule') || txt.includes('jadwal') || txt.includes('confirm') || txt.includes('tetap') || txt.includes('continue') || b.className.includes('primary')) && !txt.includes('cancel') && !txt.includes('batal') && !txt.includes('close')) {
                        b.click();
                        return (b.innerText || '').trim();
                    }
                }
                return null;
            }""")
            if modal_clicked:
                logger.info("[TIKTOK] Menemukan modal konfirmasi: mengklik '%s'...", modal_clicked)
                time.sleep(1)

            current_url = page.url.lower()
            if "/content" in current_url or "/manage" in current_url:
                logger.info("[TIKTOK] Terdeteksi navigasi sukses ke: %s", page.url)
                confirmed = True
                break

            is_success_in_dom = page.evaluate("""(phrases) => {
                const bodyText = (document.body.innerText || '').toLowerCase();
                for (const p of phrases) {
                    if (bodyText.includes(p)) return p;
                }
                return null;
            }""", success_phrases)

            if is_success_in_dom:
                logger.info("[TIKTOK] Konfirmasi sukses terdeteksi di halaman: '%s'", is_success_in_dom)
                confirmed = True
                break

            time.sleep(1.5)

        if not confirmed:
            form_visible = False
            try:
                form_visible = post_btn.is_visible(timeout=1000)
            except Exception:
                pass
            if form_visible:
                raise RuntimeError("[TIKTOK] Video gagal terkirim (tombol post masih terlihat di form upload).")
            else:
                logger.info("[TIKTOK] Form upload sudah tertutup, video dianggap berhasil terkirim.")
        else:
            logger.info("[TIKTOK] Video berhasil dipublikasikan / dijadwalkan di TikTok!")
            save_session_cookies(page.context, "tiktok")

    def _safe_complete_upload_form(*args: Any, **kwargs: Any) -> None:
        try:
            if _orig_complete_upload_form:
                return _orig_complete_upload_form(*args, **kwargs)
        except Exception as e:
            import traceback
            logger.error("[TIKTOK] Error saat upload form: %s\n%s", e, traceback.format_exc())
            raise e

    if _orig_complete_upload_form:
        setattr(tu, "complete_upload_form", _safe_complete_upload_form)
    if _orig_remove_cookies:
        setattr(tu, "_remove_cookies_window", _safe_remove_cookies_and_overlays)
    if _orig_set_desc:
        setattr(tu, "_set_description", _safe_set_description)
    if _orig_set_schedule:
        setattr(tu, "_set_schedule_video", _safe_set_schedule_video)
    if _orig_set_cover:
        setattr(tu, "_set_cover", _safe_set_cover)
    if _orig_post_video:
        setattr(tu, "_post_video", _safe_post_video)

    cover_arg: Optional[str] = None
    if thumbnail_path:
        t_file = Path(thumbnail_path).resolve()
        if t_file.exists():
            cover_arg = str(t_file)
            logger.info("[TIKTOK] Akan mencoba upload custom thumbnail: %s", t_file.name)

    try:
        failed_videos = upload_video(
            filename=str(v_file),
            description=formatted_caption,
            schedule=schedule_dt,
            browser="chrome",
            headless=headless,
            cover=cover_arg,
            **auth_kwargs,
        )
    except Exception as e:
        raise RuntimeError(f"[TIKTOK] Gagal mengunggah video: {e}")

    if failed_videos:
        raise RuntimeError(
            f"[TIKTOK] Gagal mengunggah video ke TikTok. Detail: {failed_videos}"
        )

    if is_scheduled and schedule_info is not None:
        logger.info("==================================================")
        logger.info("[TIKTOK] BERHASIL DIJADWALKAN DI SERVER TIKTOK!")
        logger.info("[TIKTOK] Status         : Scheduled (Tersimpan di Jadwal TikTok)")
        logger.info("[TIKTOK] Jadwal Tayang  : %s (%s)", schedule_info.display_24h, schedule_info.display_12h)
        logger.info("==================================================")

        return {
            "platform": "tiktok",
            "status": "scheduled",
            "scheduled_time": schedule_info.display_24h,
            "url": "https://www.tiktok.com/@me",
        }
    else:
        logger.info("[TIKTOK] BERHASIL DIPUBLIKASIKAN!")
        return {
            "platform": "tiktok",
            "status": "published",
            "url": "https://www.tiktok.com/@me",
        }
