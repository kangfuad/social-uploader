#!/usr/bin/env python3
"""Unified Cookie-Based Social Media Uploader CLI (YouTube, Facebook Page, TikTok).

Usage examples:
    python3 upload.py --check-cookies
    python3 upload.py /path/to/episode-dir "2026-12-12 19:30"
    python3 upload.py --dir /path/to/episode-dir --schedule "tomorrow malam" --headed
    python3 upload.py --video /path/to/video.mp4 --title "Judul Video" --caption "Isi caption #Shorts" --upload all --schedule "tomorrow malam"
"""

import argparse
import importlib.util
import logging
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional

# Auto-delegate to local .venv or sibling auto-short/.venv if current python lacks dependencies
_BASE_DIR = Path(__file__).resolve().parent
_VENV_CANDIDATES = (
    _BASE_DIR / ".venv" / "bin" / "python",
    _BASE_DIR.parent / "auto-short" / ".venv" / "bin" / "python",
)
VENV_PYTHON = next((p for p in _VENV_CANDIDATES if p.exists()), None)
if VENV_PYTHON and Path(sys.executable).resolve() != VENV_PYTHON.resolve():
    missing = [m for m in ("playwright", "dotenv", "pytz", "tiktok_uploader") if not importlib.util.find_spec(m)]
    if missing:
        res = subprocess.run([str(VENV_PYTHON), *sys.argv])
        sys.exit(res.returncode)

from src.cookies import load_playwright_cookies, resolve_cookie_file
from src.facebook_uploader import upload_facebook_reel
from src.schedule_manager import parse_schedule
from src.tiktok_uploader import upload_tiktok_video
from src.youtube_uploader import upload_youtube_video

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

VALID_PLATFORMS = ("youtube", "facebook", "tiktok")


def adapt_caption(text: str, platform: str) -> str:
    """Adapts CTA and hashtag terminology per platform."""
    if not text:
        return ""
    out = text
    if platform in {"facebook", "tiktok"}:
        out = out.replace("Like dan Subscribe", "Like dan Follow")
        out = out.replace("like dan subscribe", "like dan follow")
        out = out.replace("Subscribe", "Follow").replace("subscribe", "follow")
    if platform == "facebook":
        out = out.replace("#Shorts", "#Reels").replace("#shorts", "#reels")
    elif platform == "tiktok":
        out = out.replace("#Shorts", "#TikTok").replace("#shorts", "#tiktok")
    return out


def parse_platforms(raw: str) -> List[str]:
    clean = raw.lower().strip()
    if clean == "all":
        return list(VALID_PLATFORMS)
    aliases = {"yt": "youtube", "fb": "facebook", "tt": "tiktok"}
    targets: List[str] = []
    for part in clean.split(","):
        p = aliases.get(part.strip(), part.strip())
        if p not in VALID_PLATFORMS:
            raise ValueError(f"Platform tidak dikenal: '{part}'. Pilihan: all, youtube (yt), facebook (fb), tiktok (tt)")
        if p not in targets:
            targets.append(p)
    return targets


def check_cookies_status() -> None:
    logger.info("=== CEK STATUS COOKIES ===")
    env_map = {
        "youtube": "YOUTUBE_COOKIES_PATH",
        "facebook": "FACEBOOK_COOKIES_PATH",
        "tiktok": "TIKTOK_COOKIES_PATH",
    }
    for plat in VALID_PLATFORMS:
        try:
            path = resolve_cookie_file(plat, env_var=env_map[plat])
            cookies = load_playwright_cookies(path)
            logger.info("  %-10s : OK (%s, %d cookies)", plat.upper(), path.name, len(cookies))
        except Exception as e:
            logger.info("  %-10s : BELUM SIAP (%s)", plat.upper(), str(e).splitlines()[0])


def parse_social_metadata(text: str) -> Dict[str, Any]:
    """Parses social-metadata.txt with === PLATFORM === sections into per-platform fields."""
    result: Dict[str, Any] = {
        "youtube_title": "",
        "youtube_description": "",
        "facebook_caption": "",
        "tiktok_caption": "",
    }
    section_pattern = re.compile(r"^===\s*(.+?)\s*===\s*$", re.MULTILINE)
    matches = list(section_pattern.finditer(text))

    if not matches:
        lines = [ln.rstrip() for ln in text.strip().splitlines()]
        if lines:
            first = re.sub(r"^(?:Title|Judul)\s*:\s*", "", lines[0], flags=re.IGNORECASE).strip()
            body = "\n".join(lines[1:]).strip()
            result["youtube_title"] = first
            result["youtube_description"] = body or first
        return result

    for idx, match in enumerate(matches):
        header = match.group(1).upper()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[start:end].strip()

        if "YOUTUBE" in header:
            title_match = re.search(r"^(?:Title|Judul)\s*:\s*(.+)$", body, re.MULTILINE | re.IGNORECASE)
            if title_match:
                result["youtube_title"] = title_match.group(1).strip()
            desc_match = re.search(r"^(?:Description|Deskripsi|Caption)\s*:\s*(.*)$", body, re.MULTILINE | re.IGNORECASE)
            if desc_match:
                rest = body[desc_match.end():].strip()
                first_line = desc_match.group(1).strip()
                result["youtube_description"] = f"{first_line}\n{rest}".strip() if first_line else rest
        elif "FACEBOOK" in header:
            cap_match = re.search(r"^(?:Caption|Description|Deskripsi)\s*:\s*(.*)$", body, re.MULTILINE | re.IGNORECASE)
            if cap_match:
                rest = body[cap_match.end():].strip()
                first_line = cap_match.group(1).strip()
                result["facebook_caption"] = f"{first_line}\n{rest}".strip() if first_line else rest
            else:
                result["facebook_caption"] = body
        elif "TIKTOK" in header:
            cap_match = re.search(r"^(?:Caption|Description|Deskripsi)\s*:\s*(.*)$", body, re.MULTILINE | re.IGNORECASE)
            if cap_match:
                rest = body[cap_match.end():].strip()
                first_line = cap_match.group(1).strip()
                result["tiktok_caption"] = f"{first_line}\n{rest}".strip() if first_line else rest
            else:
                result["tiktok_caption"] = body

    return result


def resolve_episode_dir(dir_path: Path) -> Dict[str, Any]:
    """Auto-detects video (.mp4), thumbnail image, and metadata (.txt) inside an episode folder."""
    ep_dir = dir_path.resolve()
    if not ep_dir.is_dir():
        raise FileNotFoundError(f"Folder episode tidak ditemukan: {ep_dir}")

    mp4s = sorted(p for p in ep_dir.glob("*.mp4") if not p.name.startswith("."))
    if not mp4s:
        raise FileNotFoundError(f"File video .mp4 tidak ditemukan di: {ep_dir}")
    video_file = mp4s[0]

    thumb_file: Optional[Path] = None
    for name in ("thumbnail.png", "thumbnail.jpg", "thumbnail.jpeg", "thumbnail.webp"):
        cand = ep_dir / name
        if cand.exists() and cand.stat().st_size > 0:
            thumb_file = cand
            break
    if thumb_file is None:
        imgs = sorted(
            p for p in ep_dir.iterdir()
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
        )
        if imgs:
            thumb_file = imgs[0]

    meta_file: Optional[Path] = None
    if (ep_dir / "social-metadata.txt").exists():
        meta_file = ep_dir / "social-metadata.txt"
    else:
        txts = sorted(p for p in ep_dir.glob("*.txt") if not p.name.startswith("."))
        if txts:
            meta_file = txts[0]

    metadata = parse_social_metadata(meta_file.read_text(encoding="utf-8")) if meta_file else {}
    return {
        "video": video_file,
        "thumbnail": thumb_file,
        "metadata_file": meta_file,
        "metadata": metadata,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Auto Upload & Schedule Video ke YouTube Shorts, Facebook Page Reels, dan TikTok via Cookies."
    )
    parser.add_argument("dir_pos", nargs="?", default=None, help="Path folder episode (opsional, alternatif --dir)")
    parser.add_argument("schedule_pos", nargs="?", default=None, help="Tanggal/waktu jadwal (opsional, alternatif --schedule)")
    parser.add_argument("--dir", dest="episode_dir", type=str, default=None, help="Path folder episode (auto-ambil .mp4, thumbnail, dan metadata .txt)")
    parser.add_argument("--video", type=str, default=None, help="Path ke file video MP4")
    parser.add_argument("--thumbnail", type=str, default=None, help="Path ke file thumbnail (opsional, override auto-detect dari --dir)")
    parser.add_argument("--title", type=str, default=None, help="Judul video (untuk YouTube; default dari metadata/nama file)")
    parser.add_argument("--caption", "--description", dest="caption", type=str, default="", help="Deskripsi / caption video (override metadata)")
    parser.add_argument(
        "--upload",
        type=str,
        default="all",
        help="Target platform: all, atau pisahkan koma (youtube/yt, facebook/fb, tiktok/tt). Default: all",
    )
    parser.add_argument(
        "--schedule",
        type=str,
        default=None,
        help="Waktu jadwal, contoh: '2026-12-12 19:30', 'tomorrow malam', '+2h'",
    )
    parser.add_argument(
        "--privacy",
        type=str,
        default="public",
        choices=["public", "private", "unlisted"],
        help="Privasi YouTube jika tidak dijadwalkan (default: public)",
    )
    parser.add_argument("--fb-page-id", type=str, default=None, help="Facebook Page asset_id (opsional, override FB_PAGE_ID)")
    parser.add_argument("--headed", action="store_true", help="Tampilkan jendela browser saat upload (untuk debug)")
    parser.add_argument("--check-cookies", action="store_true", help="Cek status & validitas file cookies tanpa upload")

    args = parser.parse_args()

    if args.check_cookies:
        check_cookies_status()
        return

    episode_dir_arg = args.episode_dir or args.dir_pos
    schedule_arg = args.schedule or args.schedule_pos

    ep_assets: Dict[str, Any] = {}
    if episode_dir_arg:
        try:
            ep_assets = resolve_episode_dir(Path(episode_dir_arg))
        except FileNotFoundError as e:
            logger.error(str(e))
            sys.exit(1)

    video_arg = args.video or ep_assets.get("video")
    if not video_arg:
        parser.error("Berikan folder episode (--dir / argumen pertama) atau --video (atau gunakan --check-cookies).")

    v_file = Path(video_arg).resolve()
    if not v_file.exists():
        logger.error("File video tidak ditemukan: %s", v_file)
        sys.exit(1)

    thumb_arg = args.thumbnail or ep_assets.get("thumbnail")
    thumb_file: Optional[Path] = Path(thumb_arg).resolve() if thumb_arg else None
    if thumb_file is not None and not thumb_file.exists():
        logger.error("File thumbnail tidak ditemukan: %s", thumb_file)
        sys.exit(1)

    try:
        targets = parse_platforms(args.upload)
    except ValueError as e:
        logger.error(str(e))
        sys.exit(1)

    schedule_info = parse_schedule(schedule_arg)
    if schedule_info:
        logger.info("\n%s", schedule_info.format_summary())

    meta = ep_assets.get("metadata", {})
    default_title = meta.get("youtube_title") or v_file.stem.replace("_", " ").replace("-", " ")
    title = (args.title or default_title).strip()

    manual_caption = args.caption.strip()
    yt_desc = manual_caption or meta.get("youtube_description") or title
    fb_caption = adapt_caption(manual_caption, "facebook") if manual_caption else (
        meta.get("facebook_caption") or adapt_caption(yt_desc, "facebook")
    )
    tt_caption = adapt_caption(manual_caption, "tiktok") if manual_caption else (
        meta.get("tiktok_caption") or adapt_caption(yt_desc, "tiktok")
    )

    if ep_assets:
        logger.info("=== ASET EPISODE ===")
        logger.info("  Video     : %s", v_file.name)
        logger.info("  Thumbnail : %s", thumb_file.name if thumb_file else "(tidak ditemukan)")
        logger.info("  Metadata  : %s", ep_assets["metadata_file"].name if ep_assets.get("metadata_file") else "(tidak ditemukan)")
        logger.info("  Title YT  : %s", title)

    headless = not args.headed

    results: Dict[str, Any] = {}

    if "youtube" in targets:
        try:
            results["youtube"] = upload_youtube_video(
                video_path=v_file,
                title=title,
                description=adapt_caption(yt_desc, "youtube"),
                thumbnail_path=thumb_file,
                schedule_info=schedule_info,
                privacy=args.privacy,
                headless=headless,
            )
        except Exception as e:
            logger.error("[YOUTUBE ERROR] %s", e)
            results["youtube"] = {"error": str(e)}

    if "facebook" in targets:
        try:
            results["facebook"] = upload_facebook_reel(
                video_path=v_file,
                caption=fb_caption,
                thumbnail_path=thumb_file,
                schedule_info=schedule_info,
                fb_page_id=args.fb_page_id,
                headless=headless,
            )
        except Exception as e:
            logger.error("[FACEBOOK ERROR] %s", e)
            results["facebook"] = {"error": str(e)}

    if "tiktok" in targets:
        try:
            results["tiktok"] = upload_tiktok_video(
                video_path=v_file,
                caption=tt_caption,
                thumbnail_path=thumb_file,
                schedule_info=schedule_info,
                headless=headless,
            )
        except Exception as e:
            logger.error("[TIKTOK ERROR] %s", e)
            results["tiktok"] = {"error": str(e)}

    logger.info("\n==================================================")
    logger.info("[UPLOAD SUMMARY]")
    for plat in targets:
        res = results.get(plat, {})
        if "error" in res:
            logger.info("%-10s : GAGAL (%s)", plat.upper(), res["error"])
        elif res.get("status") == "scheduled":
            logger.info("%-10s : TERJADWAL (%s) -> %s", plat.upper(), res.get("scheduled_time"), res.get("url", ""))
        else:
            logger.info("%-10s : BERHASIL -> %s", plat.upper(), res.get("url", ""))
    logger.info("==================================================")


if __name__ == "__main__":
    main()
