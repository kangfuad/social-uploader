"""YouTube Studio Uploader via Playwright + exported browser cookies.

Uploads Shorts / vertical videos to studio.youtube.com without Google Cloud OAuth,
with native YouTube Studio scheduling support.
"""

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import time
from typing import Any, Dict, Optional, Union

from playwright.sync_api import sync_playwright

from src.cookies import (
    BASE_DIR,
    launch_browser_with_cookies,
    load_playwright_cookies,
    resolve_cookie_file,
    save_debug_screenshot,
    save_session_cookies,
)
from src.schedule_manager import ScheduleInfo

logger = logging.getLogger(__name__)


def _round_to_15m(dt: datetime) -> datetime:
    """YouTube Studio schedule picker uses 15-minute intervals."""
    rem = dt.minute % 15
    if rem == 0:
        return dt.replace(second=0, microsecond=0)
    return (dt + timedelta(minutes=15 - rem)).replace(second=0, microsecond=0)


def _fill_contenteditable(page: Any, locator: Any, text: str) -> None:
    locator.scroll_into_view_if_needed(timeout=5000)
    locator.click()
    page.wait_for_timeout(200)
    try:
        locator.fill(text)
    except Exception:
        pass
    current = (locator.inner_text() or "").strip()
    if current != text.strip():
        locator.click()
        page.keyboard.press("Meta+a")
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        page.wait_for_timeout(150)
        if text:
            page.keyboard.insert_text(text)
    page.wait_for_timeout(300)


def _wait_upload_complete(page: Any, timeout_sec: int = 300) -> None:
    """Waits until YouTube Studio finishes transferring the video file."""
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            status_el = page.locator("span.progress-label").first
            if status_el.is_visible(timeout=1000):
                txt = (status_el.inner_text() or "").lower()
                if "uploading" in txt or "mengupload" in txt:
                    logger.info("[YOUTUBE] %s", txt.strip())
                    time.sleep(3)
                    continue
        except Exception:
            pass
        return
    raise TimeoutError("[YOUTUBE] Timeout menunggu proses upload selesai di YouTube Studio.")


def upload_youtube_video(
    video_path: Union[str, Path],
    title: str,
    description: str,
    thumbnail_path: Optional[Union[str, Path]] = None,
    schedule_info: Optional[ScheduleInfo] = None,
    privacy: str = "public",
    credentials_dir: Optional[Path] = None,
    headless: bool = True,
) -> Dict[str, Any]:
    """Uploads a video to YouTube Studio using exported cookies."""
    v_file = Path(video_path).resolve()
    if not v_file.exists():
        raise FileNotFoundError(f"Video tidak ditemukan: {v_file}")

    cookie_file: Optional[Path] = None
    cookies: list[Dict[str, Any]] = []
    try:
        cookie_file = resolve_cookie_file(
            "youtube",
            credentials_dir=credentials_dir,
            env_var="YOUTUBE_COOKIES_PATH",
        )
        cookies = load_playwright_cookies(cookie_file)
    except FileNotFoundError:
        if not (BASE_DIR / "cache" / "profile_youtube").exists() and headless:
            raise

    clean_title = (title or v_file.stem).strip()
    if len(clean_title) > 100:
        clean_title = clean_title[:97] + "..."
    clean_desc = (description or "").strip()[:5000]

    sched_dt: Optional[datetime] = None
    if schedule_info is not None:
        sched_dt = _round_to_15m(schedule_info.local_dt)
        if sched_dt.astimezone(timezone.utc) <= datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError(f"[YOUTUBE] Jadwal harus di masa depan: {schedule_info.display_24h}")

    with sync_playwright() as p:
        browser, context, page = launch_browser_with_cookies(
            p,
            cookies,
            headless=headless,
            profile_name="youtube",
            cookie_source_path=cookie_file,
        )
        try:
            logger.info("[YOUTUBE] Membuka YouTube Studio...")
            page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

            if "accounts.google.com" in page.url:
                if not headless:
                    logger.info("[YOUTUBE] Belum login. Silakan login Google di jendela browser (menunggu maks 3 menit)...")
                    page.wait_for_url("**/studio.youtube.com/**", timeout=180000)
                    page.wait_for_timeout(2000)
                else:
                    raise RuntimeError(
                        "[YOUTUBE] Sesi YouTube belum login atau sudah kedaluwarsa (dialihkan ke login Google).\n"
                        "Jalankan sekali dengan --headed untuk login di browser agar sesi tersimpan otomatis."
                    )

            save_session_cookies(context, "youtube", cookie_file)

            # 1. Open Upload Dialog
            file_input = page.locator('input[type="file"]').first
            if not file_input.count():
                upload_icon = page.locator("#upload-icon, ytcp-icon-button#upload-icon").first
                if upload_icon.is_visible(timeout=8000):
                    upload_icon.click()
                    page.wait_for_timeout(1000)
                else:
                    create_btn = page.locator(
                        '#create-icon, ytcp-button#create-icon, '
                        'button:has-text("Buat"), button:has-text("Create"), '
                        'ytcp-button:has-text("Buat"), ytcp-button:has-text("Create")'
                    ).first
                    create_btn.wait_for(state="visible", timeout=20000)
                    create_btn.click()
                    page.wait_for_timeout(800)

                    upload_item = page.locator("#text-item-0").first
                    upload_item.wait_for(state="visible", timeout=15000)
                    upload_item.click()
                    page.wait_for_timeout(1000)

            # 2. Upload MP4
            logger.info("[YOUTUBE] Mengunggah file (%s, %.2f MB)...", v_file.name, v_file.stat().st_size / (1024 * 1024))
            page.locator('input[type="file"]').first.set_input_files(str(v_file))

            # 3. Fill Title & Description (scoped to metadata editor, wait for filename autofill to settle)
            title_box = page.locator(
                'ytcp-social-suggestions-textbox#title-textarea div#textbox[contenteditable="true"], '
                '#title-textarea #textbox'
            ).first
            title_box.wait_for(state="visible", timeout=45000)
            page.wait_for_timeout(1500)

            _fill_contenteditable(page, title_box, clean_title)
            logger.info("[YOUTUBE] Judul diisi: %s", clean_title)

            if clean_desc:
                desc_box = page.locator(
                    'ytcp-social-suggestions-textbox#description-textarea div#textbox[contenteditable="true"], '
                    '#description-textarea #textbox'
                ).first
                desc_box.wait_for(state="visible", timeout=15000)
                _fill_contenteditable(page, desc_box, clean_desc)
                logger.info("[YOUTUBE] Deskripsi diisi (%d karakter).", len(clean_desc))

            # 3b. Upload custom thumbnail (best-effort; YouTube Studio web may hide this for Shorts)
            if thumbnail_path:
                t_file = Path(thumbnail_path).resolve()
                if t_file.exists():
                    try:
                        thumb_input = page.locator(
                            'ytcp-video-thumbnail-editor input[type="file"], '
                            'ytcp-thumbnails-compact-editor-uploader input[type="file"], '
                            'input#file-loader[type="file"][accept*="image"]'
                        ).first
                        if thumb_input.count() > 0 and not thumb_input.is_disabled():
                            logger.info("[YOUTUBE] Mengunggah thumbnail: %s", t_file.name)
                            thumb_input.set_input_files(str(t_file))
                            page.wait_for_timeout(1500)
                        else:
                            logger.info("[YOUTUBE] Input custom thumbnail tidak tersedia di Studio web (umum untuk Shorts), lanjut tanpa custom thumbnail.")
                    except Exception as e:
                        logger.warning("[YOUTUBE] Lewati upload thumbnail (%s).", e)

            # 4. Audience: Not made for kids (scroll into view inside dialog first)
            not_kids = page.locator('tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_NOT_MFK"]').first
            not_kids.wait_for(state="attached", timeout=15000)
            not_kids.scroll_into_view_if_needed(timeout=5000)
            page.wait_for_timeout(300)
            not_kids.click()
            page.wait_for_timeout(300)
            if not_kids.get_attribute("aria-checked") != "true":
                not_kids.locator("#radioContainer, #radioLabel").first.click()
                page.wait_for_timeout(300)
            logger.info("[YOUTUBE] Opsi 'Tidak untuk anak-anak' dipilih (checked=%s).", not_kids.get_attribute("aria-checked"))

            # Grab video URL from sidebar before moving on
            video_url = ""
            try:
                link_el = page.locator("a.style-scope.ytcp-video-info").first
                if link_el.is_visible(timeout=3000):
                    video_url = (link_el.get_attribute("href") or link_el.inner_text() or "").strip()
            except Exception:
                pass

            # 5. Next x3 (Details -> Video Elements -> Checks -> Visibility)
            next_btn = page.locator("#next-button").first
            for _ in range(3):
                next_btn.wait_for(state="visible", timeout=15000)
                next_btn.click()
                page.wait_for_timeout(800)

            # 6. Visibility or Schedule
            if sched_dt is not None:
                logger.info("[YOUTUBE] Menjadwalkan tayang: %s", sched_dt.strftime("%Y-%m-%d %H:%M WIB"))
                expand_btn = page.locator("#second-container-expand-button").first
                if expand_btn.is_visible(timeout=3000):
                    expand_btn.click()
                    page.wait_for_timeout(500)
                else:
                    page.locator("#schedule-radio-button").first.click()
                    page.wait_for_timeout(500)

                # Date picker (auto-match Studio UI language: English "Dec 12, 2026" or Indonesian "12 Des 2026")
                date_trigger = page.locator("#datepicker-trigger").first
                date_trigger.wait_for(state="visible", timeout=10000)
                date_trigger.click()
                page.wait_for_timeout(400)

                date_input = page.locator("ytcp-date-picker input, tp-yt-iron-dropdown input").first
                date_input.wait_for(state="visible", timeout=10000)
                existing_date = (date_input.input_value() or "").strip()
                if "," in existing_date:
                    date_str = sched_dt.strftime("%b %d, %Y").replace(" 0", " ")
                else:
                    id_months = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
                    date_str = f"{sched_dt.day} {id_months[sched_dt.month - 1]} {sched_dt.year}"
                date_input.click()
                page.keyboard.press("ControlOrMeta+a")
                date_input.fill(date_str)
                page.keyboard.press("Enter")
                page.wait_for_timeout(500)

                # Time picker (15-min interval; auto-match 12h AM/PM vs 24h format)
                time_input = page.locator("#time-of-day-container input").first
                time_input.wait_for(state="visible", timeout=10000)
                existing_time = (time_input.input_value() or "").strip()
                if "AM" in existing_time.upper() or "PM" in existing_time.upper():
                    time_str = sched_dt.strftime("%I:%M %p").lstrip("0")
                elif "." in existing_time:
                    time_str = sched_dt.strftime("%H.%M")
                else:
                    time_str = sched_dt.strftime("%H:%M")
                time_input.click()
                page.keyboard.press("Meta+a")
                page.keyboard.press("Control+a")
                time_input.fill(time_str)
                page.keyboard.press("Enter")
                page.wait_for_timeout(600)
            else:
                vis_map = {"public": "PUBLIC", "unlisted": "UNLISTED", "private": "PRIVATE"}
                vis_name = vis_map.get(privacy.lower(), "PUBLIC")
                page.locator(f'tp-yt-paper-radio-button[name="{vis_name}"]').first.click()
                page.wait_for_timeout(400)

            # 7. Ensure file upload finished before saving
            _wait_upload_complete(page)

            # 8. Ensure inner <button> of #done-button is enabled, then click
            done_btn = page.locator("#done-button button, #done-button").first
            done_btn.wait_for(state="visible", timeout=15000)

            deadline = time.time() + 20
            while time.time() < deadline:
                aria_dis = (done_btn.get_attribute("aria-disabled") or "").lower()
                if aria_dis != "true" and not done_btn.is_disabled():
                    break
                page.wait_for_timeout(500)
            else:
                raise RuntimeError(
                    "[YOUTUBE] Tombol Jadwalkan/Simpan (#done-button) masih nonaktif — kemungkinan tanggal/jam atau opsi wajib belum valid."
                )

            logger.info("[YOUTUBE] Mengklik tombol '%s'...", (done_btn.inner_text() or "Done").strip())
            done_btn.click()

            # Wait until #done-button disappears OR confirmation / still-checking dialog appears
            confirmed = False
            for _ in range(30):
                try:
                    still_checking = page.locator("ytcp-uploads-still-processing-dialog").first.or_(
                        page.get_by_text("Kami masih memeriksa konten Anda")
                    ).or_(
                        page.get_by_text("We're still checking your content")
                    ).first
                    if still_checking.is_visible(timeout=500):
                        ok_btn = page.locator(
                            'button:has-text("Oke"), button:has-text("Got it"), '
                            'button:has-text("Close"), button:has-text("Tutup")'
                        ).last
                        if ok_btn.is_visible(timeout=1500):
                            ok_btn.click()
                            page.wait_for_timeout(1500)
                        confirmed = True
                        break
                except Exception:
                    pass

                share_visible = False
                try:
                    share_visible = page.locator("ytcp-video-share-dialog").first.is_visible(timeout=500)
                except Exception:
                    pass
                done_still_visible = True
                try:
                    done_still_visible = done_btn.is_visible(timeout=500)
                except Exception:
                    done_still_visible = False
                if share_visible or not done_still_visible:
                    confirmed = True
                    break
                page.wait_for_timeout(1000)
            if not confirmed:
                raise RuntimeError("[YOUTUBE] Konfirmasi Jadwalkan/Publikasi tidak muncul (video masih tersimpan sebagai Draft).")
            page.wait_for_timeout(2000)

            if not video_url:
                try:
                    share_link = page.locator("a#share-url, a.style-scope.ytcp-video-info").first
                    if share_link.is_visible(timeout=2000):
                        video_url = (share_link.get_attribute("href") or share_link.inner_text() or "").strip()
                except Exception:
                    pass

            save_session_cookies(context, "youtube", cookie_file)
            status = "scheduled" if sched_dt is not None else "published"
            logger.info("[YOUTUBE] Selesai (%s) -> %s", status, video_url or "studio.youtube.com")
            return {
                "platform": "youtube",
                "status": status,
                "url": video_url or "https://studio.youtube.com",
                "scheduled_time": sched_dt.strftime("%Y-%m-%d %H:%M WIB") if sched_dt else None,
            }
        except Exception:
            save_debug_screenshot(page, "youtube_error")
            raise
        finally:
            context.close()
            if browser:
                browser.close()
