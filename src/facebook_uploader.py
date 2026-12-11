"""Facebook Page Reels Uploader via Playwright + exported browser cookies.

Uploads Reels to Meta Business Suite (business.facebook.com/latest/reels_composer)
with native scheduling support (20 minutes to 29 days ahead).
"""

from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, Optional, Union

from dotenv import load_dotenv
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


def _click_first_visible(page: Any, selectors: list[str], timeout_ms: int = 8000) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=timeout_ms):
                loc.click()
                return True
        except Exception:
            continue
    return False


def _wait_video_processed(page: Any, timeout_sec: int = 240) -> None:
    """Waits until Facebook finishes uploading/processing/copyright-checking the Reel."""
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            # Ignore user caption text inside contenteditable/textarea so words like "mengunggah" never false-trigger
            is_busy = page.evaluate("""() => {
                const re = /Uploading|Mengunggah|Processing|Memproses|Checking for copyrighted content|Memeriksa konten/i;
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                let node;
                while ((node = walker.nextNode())) {
                    if (!re.test(node.nodeValue || '')) continue;
                    const el = node.parentElement;
                    if (!el || el.closest('[contenteditable="true"], textarea, input, script, style')) continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0) return true;
                }
                return false;
            }""")
            if is_busy:
                time.sleep(3)
                continue
        except Exception:
            pass
        return
    raise TimeoutError("[FACEBOOK] Timeout menunggu upload video selesai di Facebook.")


def _set_mbs_schedule(page: Any, sched_dt: datetime) -> None:
    """Selects Schedule option and fills Date & Time in Meta Business Suite or FB Pro Reels Creator."""
    # Scroll the left sidebar inside form so Schedule / Scheduling options comes into view
    page.evaluate("""() => {
        const form = document.querySelector('form') || document;
        form.querySelectorAll('div').forEach(el => {
            const st = window.getComputedStyle(el);
            if ((st.overflowY === 'auto' || st.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 50) {
                el.scrollTop = el.scrollHeight;
            }
        });
    }""")
    page.wait_for_timeout(500)

    # 1. On FB Pro Reels Creator, first click the 'Scheduling options' / 'Opsi penjadwalan' row
    sched_row_clicked = _click_first_visible(
        page,
        [
            'form div[role="button"]:has-text("Scheduling options")',
            'form div[role="button"]:has-text("Opsi penjadwalan")',
            'span:has-text("Scheduling options")',
            'span:has-text("Opsi penjadwalan")',
        ],
        timeout_ms=3000,
    )
    if sched_row_clicked:
        page.wait_for_timeout(1000)

    # 2. Click 'Schedule' / 'Jadwalkan' radio or button (never match generic switches like Boost reel)
    schedule_selectors = [
        'form div[role="radio"]:has-text("Schedule")',
        'form div[role="radio"]:has-text("Jadwalkan")',
        'form label:has-text("Schedule")',
        'form label:has-text("Jadwalkan")',
        'form div[role="button"]:has-text("Schedule")',
        'form div[role="button"]:has-text("Jadwalkan")',
        'div[role="radio"]:has-text("Schedule")',
        'div[role="radio"]:has-text("Jadwalkan")',
        'div[role="button"]:has-text("Schedule")',
        'button:has-text("Schedule")',
        'label:has-text("Schedule")',
        'div[role="button"]:has-text("Jadwalkan")',
        'button:has-text("Jadwalkan")',
        'label:has-text("Jadwalkan")',
        'span:text-is("Schedule")',
        'span:text-is("Jadwalkan")',
    ]
    clicked = False
    for sel in schedule_selectors:
        try:
            loc = page.locator(sel).last
            if loc.count() > 0:
                loc.scroll_into_view_if_needed(timeout=2000)
                if loc.is_visible(timeout=2000):
                    loc.click()
                    clicked = True
                    break
        except Exception:
            continue
    if not clicked:
        raise RuntimeError("[FACEBOOK] Tombol opsi 'Schedule / Jadwalkan' tidak ditemukan.")
    page.wait_for_timeout(1000)

    # Date input (supports Meta Business Suite mm/dd/yyyy and FB Pro '10 Dec 2026' labeled input)
    date_input = page.locator(
        'label:has-text("Date") input, label:has-text("Tanggal") input, '
        'input[aria-label*="Date" i], input[aria-label*="Tanggal" i], '
        'input[placeholder*="mm/dd/yyyy" i], input[placeholder*="dd/mm/yyyy" i]'
    ).first
    date_input.wait_for(state="visible", timeout=10000)
    existing_date = (date_input.input_value() or "").strip()
    placeholder = (date_input.get_attribute("placeholder") or "").lower()
    if "," in existing_date:
        date_str = sched_dt.strftime("%b %d, %Y").replace(" 0", " ")
    elif any(m in existing_date for m in ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")):
        date_str = sched_dt.strftime("%d %b %Y")
    elif "dd/mm" in placeholder:
        date_str = sched_dt.strftime("%d/%m/%Y")
    else:
        date_str = sched_dt.strftime("%m/%d/%Y")

    date_input.click()
    page.keyboard.press("Meta+a")
    page.keyboard.press("Control+a")
    date_input.fill(date_str)
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)

    # Time inputs: Meta Business Suite uses Hours/Minutes spinbuttons; FB Pro uses single 'Time' input (e.g. '22:28')
    hour_input = page.locator('input[aria-label*="hour" i], input[aria-label*="jam" i]').first
    min_input = page.locator('input[aria-label*="minute" i], input[aria-label*="menit" i]').first
    meridiem_input = page.locator('input[aria-label*="meridiem" i], input[aria-label*="AM/PM" i]').first

    if hour_input.is_visible(timeout=2000) and min_input.is_visible(timeout=1500):
        use_12h = meridiem_input.is_visible(timeout=1500)
        hr_str = sched_dt.strftime("%I") if use_12h else sched_dt.strftime("%H")
        mn_str = sched_dt.strftime("%M")

        hour_input.click()
        page.keyboard.press("ControlOrMeta+a")
        hour_input.fill(hr_str)

        min_input.click()
        page.keyboard.press("ControlOrMeta+a")
        min_input.fill(mn_str)

        if use_12h:
            ampm = sched_dt.strftime("%p")
            meridiem_input.click()
            page.keyboard.press("ControlOrMeta+a")
            meridiem_input.fill(ampm)
    else:
        # Single time input (FB Pro: '22:28' 24h or 12h)
        time_input = page.locator(
            'label:has-text("Time") input, label:has-text("Waktu") input, '
            'input[aria-label*="Time" i], input[aria-label*="Waktu" i]'
        ).first
        time_input.wait_for(state="visible", timeout=8000)
        existing_time = (time_input.input_value() or "").strip()
        if "AM" in existing_time.upper() or "PM" in existing_time.upper():
            time_str = sched_dt.strftime("%I:%M %p")
        else:
            time_str = sched_dt.strftime("%H:%M")
        time_input.click()
        page.keyboard.press("Meta+a")
        page.keyboard.press("Control+a")
        time_input.fill(time_str)
        page.keyboard.press("Enter")

    page.wait_for_timeout(600)

    # On FB Pro, click 'Done' / 'Selesai' inside Scheduling options dialog to save & return to Reel settings
    if sched_row_clicked:
        _click_first_visible(
            page,
            [
                'div[role="button"]:has-text("Done")',
                'button:has-text("Done")',
                'div[role="button"]:has-text("Selesai")',
                'button:has-text("Selesai")',
            ],
            timeout_ms=5000,
        )
        page.wait_for_timeout(1000)


def upload_facebook_reel(
    video_path: Union[str, Path],
    caption: str,
    thumbnail_path: Optional[Union[str, Path]] = None,
    schedule_info: Optional[ScheduleInfo] = None,
    fb_page_id: Optional[str] = None,
    credentials_dir: Optional[Path] = None,
    headless: bool = True,
) -> Dict[str, Any]:
    """Uploads a Reel to a Facebook Page via Meta Business Suite using exported cookies."""
    v_file = Path(video_path).resolve()
    if not v_file.exists():
        raise FileNotFoundError(f"Video tidak ditemukan: {v_file}")

    env_file = BASE_DIR / ".env"
    if env_file.exists():
        load_dotenv(env_file)

    page_id = (fb_page_id or os.getenv("FB_PAGE_ID", "")).strip()

    cookie_file: Optional[Path] = None
    cookies: list[Dict[str, Any]] = []
    try:
        cookie_file = resolve_cookie_file(
            "facebook",
            credentials_dir=credentials_dir,
            env_var="FACEBOOK_COOKIES_PATH",
        )
        cookies = load_playwright_cookies(cookie_file)
    except FileNotFoundError:
        if not (BASE_DIR / "cache" / "profile_facebook").exists() and headless:
            raise

    if schedule_info is not None:
        now_utc = datetime.now(timezone.utc)
        if schedule_info.utc_dt < now_utc + timedelta(minutes=20):
            raise ValueError(
                f"[FACEBOOK] Jadwal Meta Business Suite minimal 20 menit dari sekarang: {schedule_info.display_24h}"
            )
        if schedule_info.utc_dt > now_utc + timedelta(days=29):
            raise ValueError(
                f"[FACEBOOK] Jadwal Meta Business Suite maksimal 29 hari ke depan: {schedule_info.display_24h}"
            )

    clean_caption = (caption or "").strip()[:2200]
    use_mbs = bool(page_id)
    composer_url = (
        f"https://business.facebook.com/latest/reels_composer?asset_id={page_id}"
        if use_mbs
        else "https://www.facebook.com/reels/create"
    )

    with sync_playwright() as p:
        browser, context, page = launch_browser_with_cookies(
            p,
            cookies,
            headless=headless,
            profile_name="facebook",
            cookie_source_path=cookie_file,
        )
        try:
            mode_label = "Meta Business Suite" if use_mbs else "Facebook Pro Reels Creator"
            logger.info("[FACEBOOK] Membuka %s...", mode_label)
            page.goto(composer_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)

            if "login" in page.url.lower() or "checkpoint" in page.url.lower():
                if not headless:
                    logger.info("[FACEBOOK] Belum login. Silakan login Facebook di jendela browser (menunggu maks 3 menit)...")
                    target_pattern = "**/business.facebook.com/**" if use_mbs else "**/facebook.com/**"
                    page.wait_for_url(target_pattern, timeout=180000)
                    if not use_mbs and "reels/create" not in page.url:
                        page.goto(composer_url, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(3000)
                else:
                    raise RuntimeError(
                        "[FACEBOOK] Sesi Facebook belum login / kedaluwarsa atau kena checkpoint.\n"
                        "Jalankan sekali dengan --headed untuk login di browser agar sesi tersimpan otomatis."
                    )

            save_session_cookies(context, "facebook", cookie_file)

            if use_mbs and page.locator("text=/Unable to access Meta Business Suite|Tidak dapat mengakses Meta Business Suite/i").first.is_visible(timeout=2000):
                raise RuntimeError(
                    "[FACEBOOK] Akun Facebook ini belum memiliki Facebook Page di Meta Business Suite.\n"
                    "Kosongkan FB_PAGE_ID untuk memakai FB Pro (facebook.com/reels/create)."
                )

            # 1. Upload Video File
            logger.info("[FACEBOOK] Mengunggah video (%s, %.2f MB)...", v_file.name, v_file.stat().st_size / (1024 * 1024))
            file_input = page.locator('input[type="file"][accept*="video"], input[type="file"]').first
            file_input.wait_for(state="attached", timeout=30000)
            file_input.set_input_files(str(v_file))
            page.wait_for_timeout(2000)

            def _try_fill_caption() -> bool:
                if not clean_caption:
                    return True
                caption_box = page.locator(
                    'div[aria-placeholder*="Describe your reel" i], '
                    'div[aria-label*="Describe your reel" i], '
                    'form div[role="textbox"][contenteditable="true"], '
                    'div[role="dialog"] div[role="textbox"][contenteditable="true"]'
                ).first
                try:
                    if caption_box.is_visible(timeout=5000):
                        caption_box.scroll_into_view_if_needed(timeout=3000)
                        caption_box.click()
                        page.wait_for_timeout(300)
                        page.keyboard.press("Meta+a")
                        page.keyboard.press("Control+a")
                        page.keyboard.press("Backspace")
                        page.wait_for_timeout(200)
                        # Facebook Lexical editor requires keystroke events; insert_text alone may be ignored
                        page.keyboard.type(clean_caption, delay=5)
                        page.wait_for_timeout(500)
                        if not (caption_box.inner_text() or "").strip():
                            caption_box.fill(clean_caption)
                            page.wait_for_timeout(400)
                        logger.info("[FACEBOOK] Caption diisi (%d karakter).", len(clean_caption))
                        return True
                except Exception as e:
                    logger.warning("[FACEBOOK] Gagal mengisi caption: %s", e)
                return False

            def _try_upload_thumbnail() -> bool:
                if not thumbnail_path:
                    return True
                t_file = Path(thumbnail_path).resolve()
                if not t_file.exists():
                    return True
                try:
                    opened_editor = False
                    if not use_mbs:
                        # FB Pro Reel settings has an 'Edit' pill on top-left of the thumbnail preview;
                        # always click it first so we don't hit a background file input on facebook.com.
                        opened_editor = _click_first_visible(
                            page,
                            [
                                'form div[role="button"]:has-text("Edit")',
                                'form button:has-text("Edit")',
                                'form span:text-is("Edit")',
                            ],
                            timeout_ms=3000,
                        )
                        if not opened_editor:
                            logger.info("[FACEBOOK] Tombol 'Edit' thumbnail tidak ditemukan.")
                            return False
                        logger.info("[FACEBOOK] Membuka editor thumbnail...")
                        page.wait_for_timeout(1200)

                    uploaded = False
                    # 1. Try clicking 'Upload' / 'Unggah' button inside Edit thumbnail modal with file chooser interception
                    upload_candidates = [
                        page.get_by_role("button", name="Upload", exact=True).last,
                        page.get_by_text("Upload", exact=True).last,
                        page.get_by_role("button", name="Unggah", exact=True).last,
                        page.get_by_text("Unggah", exact=True).last,
                        page.locator('div[role="button"]:has-text("Upload image")').last,
                        page.locator('div[role="button"]:has-text("Unggah gambar")').last,
                    ]
                    for loc in upload_candidates:
                        try:
                            if loc.is_visible(timeout=1500):
                                try:
                                    with page.expect_file_chooser(timeout=4000) as fc_info:
                                        loc.click()
                                    fc_info.value.set_files(str(t_file))
                                    uploaded = True
                                    logger.info("[FACEBOOK] Mengunggah thumbnail (file chooser): %s", t_file.name)
                                    break
                                except Exception:
                                    # Button may have revealed an <input type="file"> instead of opening OS chooser
                                    page.wait_for_timeout(600)
                                    break
                        except Exception:
                            continue

                    # 2. Fallback: set_input_files on the last non-video file input (e.g. accept=".png,.jpg" or "image/*")
                    if not uploaded:
                        img_input = page.locator('input[type="file"]:not([accept*="video"])').last
                        if img_input.count() > 0:
                            logger.info("[FACEBOOK] Mengunggah thumbnail (input): %s", t_file.name)
                            img_input.set_input_files(str(t_file))
                            uploaded = True

                    if uploaded:
                        if opened_editor:
                            # Wait until 'Upload' button turns into 'Remove' / 'Hapus' so thumbnail is fully uploaded
                            remove_btn = (
                                page.get_by_role("button", name="Remove", exact=True)
                                .or_(page.get_by_text("Remove", exact=True))
                                .or_(page.get_by_role("button", name="Hapus", exact=True))
                                .or_(page.get_by_text("Hapus", exact=True))
                                .last
                            )
                            try:
                                remove_btn.wait_for(state="visible", timeout=20000)
                                logger.info("[FACEBOOK] Thumbnail selesai diunggah (tombol Remove muncul).")
                                page.wait_for_timeout(600)
                            except Exception:
                                logger.warning("[FACEBOOK] Tombol Remove tidak muncul dalam 20 detik; tetap mencoba Save.")

                            # Click Save / Done inside the thumbnail modal (use .last to avoid outer draft Save)
                            for btn in (
                                page.get_by_role("button", name="Save", exact=True).last,
                                page.get_by_text("Save", exact=True).last,
                                page.get_by_role("button", name="Simpan", exact=True).last,
                                page.get_by_text("Simpan", exact=True).last,
                                page.get_by_role("button", name="Done", exact=True).last,
                            ):
                                try:
                                    if btn.is_visible(timeout=2000):
                                        btn.click()
                                        logger.info("[FACEBOOK] Thumbnail disimpan.")
                                        break
                                except Exception:
                                    continue

                            # Wait for Edit thumbnail modal to close cleanly
                            try:
                                page.locator("text=/Edit thumbnail|Edit gambar mini/i").first.wait_for(state="hidden", timeout=10000)
                            except Exception:
                                page.wait_for_timeout(1500)
                        else:
                            page.wait_for_timeout(1500)
                        return True
                    elif opened_editor:
                        save_debug_screenshot(page, "facebook_thumb_debug")
                        logger.info("[FACEBOOK] Opsi upload gambar tidak ditemukan di editor thumbnail (screenshot disimpan di logs/facebook_thumb_debug.png).")
                        page.keyboard.press("Escape")
                        page.wait_for_timeout(500)
                except Exception as e:
                    logger.warning("[FACEBOOK] Lewati upload thumbnail (%s).", e)
                return False

            # 2. Fill Caption & Thumbnail on Step 1 only for Meta Business Suite (FB Pro shows them on Final Step)
            caption_done = _try_fill_caption() if use_mbs else False
            thumb_done = _try_upload_thumbnail() if use_mbs else False

            # 3. Click Next through Edit -> Final Details steps (typically 2 Next clicks)
            for _ in range(2):
                clicked_next = _click_first_visible(
                    page,
                    [
                        'div[role="button"]:has-text("Next")',
                        'button:has-text("Next")',
                        'div[role="button"]:has-text("Berikutnya")',
                        'button:has-text("Berikutnya")',
                        'div[role="button"]:has-text("Selanjutnya")',
                        'button:has-text("Selanjutnya")',
                    ],
                    timeout_ms=6000,
                )
                if clicked_next:
                    page.wait_for_timeout(1500)

            # 3b. Fill Caption & Thumbnail on Final Step (FB Pro facebook.com/reels/create)
            if not caption_done:
                caption_done = _try_fill_caption()
            if not thumb_done:
                thumb_done = _try_upload_thumbnail()
                if not thumb_done and thumbnail_path:
                    logger.info("[FACEBOOK] Input thumbnail tidak ditemukan di UI, lanjut dengan thumbnail default.")

            # 4. Wait until video upload/processing completes
            _wait_video_processed(page)

            # 5. Schedule or Share Now
            if schedule_info is not None:
                logger.info("[FACEBOOK] Menjadwalkan tayang: %s", schedule_info.display_24h)
                _set_mbs_schedule(page, schedule_info.local_dt)

                # Click final Schedule / Post button (wait until enabled after copyright check if needed)
                final_btn = page.locator(
                    'div[role="button"][aria-label="Schedule"], '
                    'div[role="button"][aria-label="Jadwalkan"], '
                    'div[role="button"]:text-is("Schedule"), '
                    'div[role="button"]:text-is("Jadwalkan"), '
                    'button:text-is("Schedule"), '
                    'button:text-is("Jadwalkan"), '
                    'form div[role="button"]:text-is("Post"), '
                    'form button:text-is("Post")'
                ).last
                final_btn.wait_for(state="visible", timeout=15000)
                deadline = time.time() + 30
                while time.time() < deadline:
                    if (final_btn.get_attribute("aria-disabled") or "").lower() != "true":
                        break
                    page.wait_for_timeout(1000)
                final_btn.click()
            else:
                logger.info("[FACEBOOK] Mode: Langsung Publish")
                clicked_pub = _click_first_visible(
                    page,
                    [
                        'form div[role="button"]:has-text("Post")',
                        'form button:has-text("Post")',
                        'div[role="button"]:has-text("Publish")',
                        'button:has-text("Publish")',
                        'div[role="button"]:has-text("Share now")',
                        'button:has-text("Share now")',
                        'div[role="button"]:has-text("Share")',
                        'button:has-text("Share")',
                        'div[role="button"]:has-text("Posting")',
                        'button:has-text("Posting")',
                        'div[role="button"]:has-text("Bagikan sekarang")',
                        'button:has-text("Bagikan sekarang")',
                        'div[role="button"]:has-text("Bagikan")',
                        'button:has-text("Bagikan")',
                    ],
                    timeout_ms=10000,
                )
                if not clicked_pub:
                    raise RuntimeError("[FACEBOOK] Tombol 'Publish / Share / Bagikan' tidak ditemukan.")

            # Wait until modal closes and background upload/scheduling finishes before closing browser
            logger.info("[FACEBOOK] Menunggu proses upload & penjadwalan selesai...")
            deadline = time.time() + 120
            while time.time() < deadline:
                modal_open = False
                try:
                    modal_open = page.locator("text=/Reel settings|Pengaturan reel/i").first.is_visible(timeout=800)
                except Exception:
                    pass
                busy = False
                try:
                    busy = (
                        page.locator('[role="progressbar"]').first
                        .or_(page.locator("text=/Uploading|Scheduling|Posting|Mengunggah|Menjadwalkan|Memposting/i").first)
                        .first.is_visible(timeout=800)
                    )
                except Exception:
                    pass
                if not modal_open and not busy:
                    break
                page.wait_for_timeout(2000)

            page.wait_for_timeout(5000)

            save_session_cookies(context, "facebook", cookie_file)
            status = "scheduled" if schedule_info is not None else "published"
            logger.info("[FACEBOOK] Selesai (%s) -> %s", status, page.url)
            return {
                "platform": "facebook",
                "status": status,
                "url": page.url,
                "scheduled_time": schedule_info.display_24h if schedule_info else None,
            }
        except Exception:
            save_debug_screenshot(page, "facebook_error")
            raise
        finally:
            context.close()
            if browser:
                browser.close()
