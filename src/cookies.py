"""Cookie loader (Netscape .txt & JSON) and Playwright browser helper."""

import json
import logging
import os
from pathlib import Path
import plistlib
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent


def _normalize_same_site(val: Any) -> str:
    s = str(val or "").strip().lower()
    if s in {"none", "no_restriction"}:
        return "None"
    if s == "strict":
        return "Strict"
    return "Lax"


def parse_netscape_cookies(text: str) -> List[Dict[str, Any]]:
    """Parses Netscape cookies.txt format into Playwright cookie dicts."""
    cookies: List[Dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
            http_only = True
        elif line.startswith("#"):
            continue
        else:
            http_only = False

        parts = line.split("\t")
        if len(parts) < 7:
            continue

        domain, _flag, path, secure_str, expiry_str, name, value = parts[:7]
        if not name or not domain:
            continue

        cookie: Dict[str, Any] = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": path or "/",
            "secure": secure_str.upper() == "TRUE",
            "httpOnly": http_only,
            "sameSite": "None" if secure_str.upper() == "TRUE" else "Lax",
        }
        try:
            exp = float(expiry_str)
            if exp > 0:
                cookie["expires"] = exp
        except ValueError:
            pass
        cookies.append(cookie)
    return cookies


def parse_json_cookies(text: str) -> List[Dict[str, Any]]:
    """Parses Cookie-Editor / EditThisCookie JSON export into Playwright cookie dicts."""
    data = json.loads(text)
    if isinstance(data, dict) and "cookies" in data:
        data = data["cookies"]
    if not isinstance(data, list):
        raise ValueError("Format JSON cookies harus berupa list of objects.")

    cookies: List[Dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        value = item.get("value")
        domain = item.get("domain")
        if not name or value is None or not domain:
            continue

        cookie: Dict[str, Any] = {
            "name": str(name),
            "value": str(value),
            "domain": str(domain),
            "path": str(item.get("path") or "/"),
            "secure": bool(item.get("secure", False)),
            "httpOnly": bool(item.get("httpOnly", False)),
            "sameSite": _normalize_same_site(item.get("sameSite")),
        }
        exp = item.get("expirationDate") or item.get("expires")
        if exp is not None:
            try:
                exp_f = float(exp)
                if exp_f > 0:
                    cookie["expires"] = exp_f
            except (ValueError, TypeError):
                pass
        cookies.append(cookie)
    return cookies


def load_playwright_cookies(cookie_path: Path) -> List[Dict[str, Any]]:
    """Loads Netscape .txt or JSON cookies file into Playwright-compatible dicts."""
    if not cookie_path.exists():
        raise FileNotFoundError(f"File cookies tidak ditemukan: {cookie_path}")

    content = cookie_path.read_text(encoding="utf-8", errors="ignore").strip()
    if not content:
        raise ValueError(f"File cookies kosong: {cookie_path}")

    if content.startswith("[") or content.startswith("{"):
        cookies = parse_json_cookies(content)
    else:
        cookies = parse_netscape_cookies(content)

    if not cookies:
        raise ValueError(f"Tidak ada cookie valid yang terbaca dari: {cookie_path}")
    return cookies


def resolve_cookie_file(
    platform: str,
    credentials_dir: Optional[Path] = None,
    env_var: Optional[str] = None,
) -> Path:
    """Finds cookie file for a platform in credentials/ (.txt or .json) or .env."""
    creds_dir = credentials_dir or (BASE_DIR / "credentials")
    creds_dir.mkdir(parents=True, exist_ok=True)

    env_file = BASE_DIR / ".env"
    if env_file.exists():
        load_dotenv(env_file)

    candidates = [
        creds_dir / f"{platform}_cookies.txt",
        creds_dir / f"{platform}_cookies.json",
    ]
    for path in candidates:
        if path.exists() and path.stat().st_size > 0:
            return path

    if env_var:
        env_path = os.getenv(env_var, "").strip()
        if env_path and Path(env_path).exists():
            return Path(env_path).resolve()

    raise FileNotFoundError(
        f"[{platform.upper()}] File cookies belum ditemukan!\n"
        f"Export cookies dari Chrome lalu simpan ke:\n"
        f"  {creds_dir / f'{platform}_cookies.txt'} (format Netscape)\n"
        f"  atau {creds_dir / f'{platform}_cookies.json'} (format JSON)"
    )


def _get_chrome_user_agent() -> str:
    """Returns a User-Agent matching the installed macOS Chrome version (without 'HeadlessChrome')."""
    version = "136.0.0.0"
    plist_path = Path("/Applications/Google Chrome.app/Contents/Info.plist")
    if plist_path.exists():
        try:
            with plist_path.open("rb") as f:
                info = plistlib.load(f)
            raw_ver = str(info.get("CFBundleShortVersionString") or "").strip()
            if raw_ver:
                major = raw_ver.split(".")[0]
                version = f"{major}.0.0.0"
        except Exception:
            pass
    return (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        f"AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{version} Safari/537.36"
    )


def launch_browser_with_cookies(
    playwright_instance: Any,
    cookies: Optional[List[Dict[str, Any]]] = None,
    headless: bool = True,
    profile_name: Optional[str] = None,
    cookie_source_path: Optional[Path] = None,
) -> Tuple[Any, Any, Any]:
    """Launches Chromium with anti-automation flags and persistent session profile (if profile_name set)."""
    launch_args = [
        "--disable-blink-features=AutomationControlled",
        "--no-sandbox",
        "--disable-dev-shm-usage",
    ]
    context_kwargs: Dict[str, Any] = {
        "viewport": {"width": 1280, "height": 900},
        "locale": "en-US",
        "timezone_id": "Asia/Jakarta",
    }
    # In headless mode Chrome sends 'HeadlessChrome/...' which Google immediately kicks to login;
    # override with the exact installed Chrome major version so UA matches Sec-CH-UA.
    if headless:
        context_kwargs["user_agent"] = _get_chrome_user_agent()

    if profile_name:
        profile_dir = BASE_DIR / "cache" / f"profile_{profile_name}"
        profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            context = playwright_instance.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                channel="chrome",
                headless=headless,
                args=launch_args,
                ignore_default_args=["--enable-automation"],
                **context_kwargs,
            )
        except Exception:
            context = playwright_instance.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=headless,
                args=launch_args,
                ignore_default_args=["--enable-automation"],
                **context_kwargs,
            )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )

        # Only import static cookies if profile is fresh or cookie file was updated by user
        marker = profile_dir / ".cookies_imported"
        should_import = bool(cookies) and (
            not marker.exists()
            or (cookie_source_path is not None and cookie_source_path.exists() and cookie_source_path.stat().st_mtime > marker.stat().st_mtime)
        )
        if should_import and cookies:
            context.clear_cookies()
            context.add_cookies(cookies)
            marker.write_text("ok", encoding="utf-8")
            logger.info("[%s] Mengimpor %d cookies ke profil persisten.", profile_name.upper(), len(cookies))
        else:
            logger.info("[%s] Menggunakan sesi profil tersimpan: %s", profile_name.upper(), profile_dir.name)

        page = context.pages[0] if context.pages else context.new_page()
        return None, context, page

    try:
        browser = playwright_instance.chromium.launch(
            channel="chrome",
            headless=headless,
            args=launch_args,
        )
    except Exception:
        browser = playwright_instance.chromium.launch(
            headless=headless,
            args=launch_args,
        )

    context = browser.new_context(**context_kwargs)
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )
    if cookies:
        context.add_cookies(cookies)
    page = context.new_page()
    return browser, context, page


def save_session_cookies(
    context: Any,
    platform: str,
    cookie_file: Optional[Path] = None,
) -> None:
    """Saves live browser cookies back to credentials/<platform>_cookies.json so sessions stay fresh."""
    try:
        live_cookies = context.cookies()
        if not live_cookies:
            return
        target = cookie_file if (cookie_file and cookie_file.suffix.lower() == ".json") else (BASE_DIR / "credentials" / f"{platform}_cookies.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(live_cookies, indent=2), encoding="utf-8")
        marker = BASE_DIR / "cache" / f"profile_{platform}" / ".cookies_imported"
        if marker.parent.exists():
            marker.write_text("ok", encoding="utf-8")
    except Exception as e:
        logger.debug("[%s] Gagal menyimpan ulang cookies sesi: %s", platform.upper(), e)


def save_debug_screenshot(page: Any, name: str) -> Optional[Path]:
    """Saves a screenshot to logs/ to help inspect UI issues if upload fails."""
    try:
        logs_dir = BASE_DIR / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        out = logs_dir / f"{name}.png"
        page.screenshot(path=str(out), full_page=False)
        logger.info("[DEBUG] Screenshot disimpan di: %s", out)
        return out
    except Exception:
        return None
