#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

BASE_DIR = Path(__file__).resolve().parent
COOKIES_STORE_PATH = BASE_DIR / "stored_cookies.json"
STATE_STORE_PATH = BASE_DIR / "bot_state.json"
SCREENSHOTS_DIR = BASE_DIR / "dead_screenshots"
FACEBOOK_HOME_URL = "https://www.facebook.com/"

APP_TITLE = "FBMASSREPORTV3 TG BOT"
APP_DEVELOPER = "Developed By CHDS Nico Adajar"

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "8800190970:AAFZbsmVd66TLUrk9_XcKhqTjxY0cTN2dWk").strip()
TG_ADMIN_UID = int(os.environ.get("TG_ADMIN_UID", "6656858850"))

MAX_USER_LOOPS = int(os.environ.get("MAX_USER_LOOPS", "20"))
REPORT_COOLDOWN_SECONDS = int(os.environ.get("REPORT_COOLDOWN_SECONDS", "180"))
MAX_CONCURRENT_BROWSERS = max(1, int(os.environ.get("MAX_CONCURRENT_BROWSERS", "6")))
MAX_MSG_WORKERS = max(4, int(os.environ.get("MAX_MSG_WORKERS", "16")))
APPROVAL_NOTIFY_COOLDOWN = int(os.environ.get("APPROVAL_NOTIFY_COOLDOWN", "300"))

_ALLOWED_ENV = os.environ.get("TG_ALLOWED_UIDS", "").strip()
ENV_ALLOWED_UIDS: set[int] = {TG_ADMIN_UID}
if _ALLOWED_ENV:
    for part in _ALLOWED_ENV.split(","):
        p = part.strip()
        if p.isdigit():
            ENV_ALLOWED_UIDS.add(int(p))


class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    CYAN = "\033[96m"


def _log_line(msg: str, level: str = "info", label: str | None = None) -> None:
    ts = time.strftime("%H:%M:%S")
    lvl = level.upper()
    color = C.CYAN
    if lvl in ("ERROR", "DEAD", "DELETED"):
        color = C.RED
    elif lvl in ("WARN", "STOPPED"):
        color = C.YELLOW
    elif lvl == "OK":
        color = C.GREEN
    prefix = f"{C.BOLD}[{label}]{C.RESET} " if label else ""
    print(f"{C.DIM}[{ts}]{C.RESET} {color}[{lvl:<7}]{C.RESET} {prefix}{msg}", flush=True)


def _escape_html(text: Any) -> str:
    s = str(text or "")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _with_watermark(text: str) -> str:
    wm = f"<i>{_escape_html(APP_DEVELOPER)}</i>"
    if wm in text:
        return text
    return f"{text}\n━━━━━━━━━━━━━━━━━━━━\n{wm}"


def _atomic_write_json(path: Path, payload: Any, lock: threading.Lock) -> None:
    with lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
            except Exception:
                pass


class TelegramBotClient:
    def __init__(self, token: str, admin_uid: int) -> None:
        self.token = token.strip()
        self.admin_uid = int(admin_uid)
        self.base_url = f"https://api.telegram.org/bot{self.token}" if self.token else ""
        self._lock = threading.Lock()
        self._rate_limit_until = 0.0
        self.bot_username: str = ""

    def enabled(self) -> bool:
        return bool(self.token and self.admin_uid)

    def _request_json(self, method: str, payload: dict[str, Any], timeout: int = 20) -> dict[str, Any] | None:
        if not self.enabled():
            return None

        for attempt in range(3):
            with self._lock:
                now = time.monotonic()
                if now < self._rate_limit_until:
                    sleep_for = min(self._rate_limit_until - now, 5.0)
                    time.sleep(sleep_for)

                data = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    f"{self.base_url}/{method}",
                    data=data,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        body = resp.read().decode("utf-8", errors="replace")
                        parsed = json.loads(body)
                        return parsed if isinstance(parsed, dict) else None
                except urllib.error.HTTPError as exc:
                    detail = ""
                    retry_after = 0.0
                    try:
                        raw_err = exc.read().decode("utf-8", errors="replace")
                        detail = raw_err[:200]
                        err_json = json.loads(raw_err)
                        params = err_json.get("parameters") if isinstance(err_json, dict) else None
                        if isinstance(params, dict) and params.get("retry_after"):
                            retry_after = float(params["retry_after"])
                    except Exception:
                        pass

                    if exc.code == 429:
                        wait_s = max(1.0, min(retry_after or (2.0 * (attempt + 1)), 15.0))
                        self._rate_limit_until = time.monotonic() + wait_s
                        if attempt < 2:
                            continue
                    _log_line(f"TG {method} HTTP {exc.code}: {detail}", "warn")
                    return None
                except Exception as exc:
                    if attempt < 2:
                        time.sleep(0.4 * (attempt + 1))
                        continue
                    _log_line(f"TG {method} failed: {exc}", "warn")
                    return None
        return None

    def fetch_me(self) -> None:
        res = self._request_json("getMe", {}, timeout=15)
        if res and res.get("ok") and isinstance(res.get("result"), dict):
            uname = str(res["result"].get("username") or "").strip().lstrip("@")
            if uname:
                self.bot_username = uname.lower()

    def delete_webhook(self) -> None:
        self._request_json("deleteWebhook", {"drop_pending_updates": False}, timeout=15)

    def set_commands(self) -> None:
        user_commands = [
            {"command": "start", "description": "Bot overview and commands"},
            {"command": "report", "description": "Start report: /report <profile|page> <url>"},
            {"command": "cancel", "description": "Cancel your active report process"},
            {"command": "status", "description": "Check your active process status"},
            {"command": "ranking", "description": "Leaderboard of deleted accounts"},
        ]
        self._request_json(
            "setMyCommands",
            {"commands": user_commands, "scope": {"type": "default"}},
            timeout=15,
        )
        admin_commands = user_commands + [
            {"command": "approve", "description": "Approve user: /approve <tg_id>"},
            {"command": "reject", "description": "Reject user: /reject <tg_id>"},
            {"command": "cookies", "description": "List stored FB accounts"},
            {"command": "addcookie", "description": "Add FB cookie"},
            {"command": "delcookie", "description": "Remove FB account"},
            {"command": "login", "description": "Verify FB account sessions"},
        ]
        self._request_json(
            "setMyCommands",
            {"commands": admin_commands, "scope": {"type": "chat", "chat_id": self.admin_uid}},
            timeout=15,
        )

    def get_updates(self, offset: int | None, timeout: int = 20) -> tuple[list[dict[str, Any]], bool]:
        if not self.enabled():
            return [], False
        params: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["message"],
        }
        if offset is not None:
            params["offset"] = offset
        query = urllib.parse.urlencode(params)
        url = f"{self.base_url}/getUpdates?{query}"
        try:
            with urllib.request.urlopen(url, timeout=timeout + 20) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(data, dict) and data.get("ok") and isinstance(data.get("result"), list):
                    return data["result"], False
        except (TimeoutError, urllib.error.URLError) as exc:
            if "timed out" in str(exc).lower():
                return [], True
            _log_line(f"TG getUpdates error: {exc}", "warn")
        except Exception as exc:
            if "timed out" in str(exc).lower():
                return [], True
            _log_line(f"TG getUpdates error: {exc}", "warn")
        return [], False

    def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> int | None:
        payload: dict[str, Any] = {
            "chat_id": int(chat_id),
            "text": _with_watermark(text)[:4096],
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if reply_to_message_id:
            payload["reply_to_message_id"] = int(reply_to_message_id)
        if message_thread_id:
            payload["message_thread_id"] = int(message_thread_id)
        res = self._request_json("sendMessage", payload, timeout=20)
        if res and res.get("ok") and isinstance(res.get("result"), dict):
            return int(res["result"].get("message_id", 0) or 0) or None
        return None

    def edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
    ) -> bool:
        payload: dict[str, Any] = {
            "chat_id": int(chat_id),
            "message_id": int(message_id),
            "text": _with_watermark(text)[:4096],
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        res = self._request_json("editMessageText", payload, timeout=20)
        return bool(res and res.get("ok"))

    def send_photo(
        self,
        chat_id: int,
        photo_path: Path,
        caption: str = "",
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> None:
        if not self.enabled() or not photo_path.exists():
            return
        boundary = f"----ChdsBoundary{int(time.time() * 1000)}_{threading.get_ident()}"
        file_bytes = photo_path.read_bytes()
        final_caption = _with_watermark(caption) if caption else _with_watermark("📸 Evidence")

        fields: list[tuple[str, str]] = [
            ("chat_id", str(int(chat_id))),
            ("caption", final_caption[:1000]),
            ("parse_mode", "HTML"),
        ]
        if reply_to_message_id:
            fields.append(("reply_to_message_id", str(int(reply_to_message_id))))
        if message_thread_id:
            fields.append(("message_thread_id", str(int(message_thread_id))))

        parts: list[bytes] = []
        for k, v in fields:
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
            )
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"{photo_path.name}\"\r\nContent-Type: image/png\r\n\r\n".encode("utf-8")
            + file_bytes
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        body = b"".join(parts)

        req = urllib.request.Request(
            f"{self.base_url}/sendPhoto",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with self._lock:
            try:
                with urllib.request.urlopen(req, timeout=35) as resp:
                    resp.read()
            except Exception as exc:
                _log_line(f"TG sendPhoto failed: {exc}", "warn")


FLOW_ENGINE_JS = r"""
(() => {
  if (typeof window.__chdsAutoReportCleanup === 'function') {
    try { window.__chdsAutoReportCleanup(); } catch {}
  }

  const cfg = window.__CHDS_CONFIG__ || {
    targetMode: 'page',
    speedMode: 'turbo',
    initialReports: 0,
    initialLoops: 0,
    maxLoops: 0,
    autoStart: true
  };
  const HIGHLIGHT_CLICKS = false;
  const IS_MOBILE = /iPhone|iPad|iPod|Android/i.test(navigator.userAgent);
  const CELEBRITY_TARGET_URL = 'https://www.facebook.com/MetaPH';

  const SPEED_PRESETS = {
    turbo: {
      poll: IS_MOBILE ? 60 : 45,
      domDebounce: IS_MOBILE ? 30 : 20,
      afterMenu: IS_MOBILE ? 60 : 40,
      afterStep: IS_MOBILE ? 60 : 40,
      afterAction: IS_MOBILE ? 90 : 65,
      afterDone: IS_MOBILE ? 50 : 35,
      afterInput: IS_MOBILE ? 160 : 110,
      betweenReports: IS_MOBILE ? 180 : 120,
      betweenLoops: IS_MOBILE ? 500 : 350,
      scrollInterval: IS_MOBILE ? 150 : 120,
      scrollStep: 380,
      metaConfirmWait: IS_MOBILE ? 450 : 350,
      metaRetypeDelay: 1800,
      stepTimeout: IS_MOBILE ? 15000 : 12000,
      optionalConfirmTicks: 2
    }
  };

  const getSpeed = () => SPEED_PRESETS.turbo;

  const emitEvent = (payload) => {
    try {
      if (typeof window.__chdsPyEvent === 'function') {
        window.__chdsPyEvent(payload);
      }
    } catch {}
  };

  const normalizeText = (str) =>
    (str || '')
      .replace(/[\u200B-\u200D\uFEFF]/g, '')
      .replace(/\s+/g, ' ')
      .trim()
      .toLowerCase()
      .replace(/[’‘`]/g, "'")
      .replace(/[“”]/g, '"')
      .replace(/\.+$/, '');

  const toNormalizedSet = (arr) => new Set((arr || []).map(normalizeText).filter(Boolean));

  const DIE_TITLE_INDICATORS = [
    "content isn't available",
    "this page isn't available",
    'page not found',
    "this content isn't available right now"
  ].map(normalizeText);

  const DIE_PAGE_TEXT_INDICATORS = [
    'sorry, something went wrong',
    "we're sorry, there's a technical problem with this feature",
    "we're working on getting it fixed",
    "this content isn't available right now",
    "this page isn't available",
    "content isn't available"
  ].map(normalizeText);

  const PAGE_INPUT_LABELS_SET = toNormalizedSet([
    'Facebook Page name or URL', 'Search for a Page', 'Search by name or URL', 'Type a name'
  ]);

  const IGNORED_OPTION_TEXTS = new Set([
    'close', 'clear', 'remove', 'back', 'cancel', 'next', 'submit', 'done',
    'search', 'loading', 'no results', 'no results found'
  ]);

  const CLOSE_LABELS_SET = toNormalizedSet(['Close', '閉じる']);

  const KEYWORDS = {
    menu: ['Profile settings see more options', 'See options', 'More'],
    reportPage: ['Report Page', 'プロフィールを報告'],
    reportProfile: ['Report profile', 'プロフィールを報告'],
    somethingAboutPage: ['Something about this Page'],
    somethingAboutProfile: ['Something about this profile'],
    fakePage: ['Fake Page'],
    fakeProfile: ['Fake profile'],
    notRealPerson: ["They're not a real person", 'Not a real person'],
    me: ['Me'],
    celebrity: ['A celebrity or public figure', 'Celebrity or public figure', 'A celebrity'],
    under18: ['Problem involving someone under 18'],
    physicalAbuse: ['Physical abuse'],
    bullyingOrHarassment: ['Bullying or harassment'],
    violent: ['Violent, hateful or disturbing content'],
    credibleThreat: ['Credible threat to safety', 'Credible threat'],
    terrorism: ['Seems like terrorism', 'Terrorism'],
    scamFraud: ['Scam, fraud or false information'],
    fraudOrScam: ['Fraud or scam'],
    falseInfo: ['Sharing false information'],
    spam: ['Spam'],
    somethingElse: ['Something else'],
    restrictedItems: ['Selling or promoting restricted items', 'Sale of regulated goods'],
    drugs: ['Drugs'],
    addictiveDrugs: ['Highly addictive drugs like cocaine, heroin or fentanyl', 'Highly addictive drugs'],
    weapons: ['Weapons'],
    alcohol: ['Alcohol'],
    tobacco: ['Tobacco'],
    gambling: ['Gambling'],
    animals: ['Animals'],
    nudeThreatUnder18: ['Threatening to share my nude images'],
    sexualExploitationUnder18: ['Seems like sexual exploitation'],
    adultContent: ['Adult content'],
    adultProstitution: ['Seems like prostitution'],
    submit: ['Submit', 'Send'],
    next: ['Next'],
    done: ['Done']
  };

  const KEYWORD_SETS = Object.fromEntries(
    Object.entries(KEYWORDS).map(([key, list]) => [key, toNormalizedSet(list)])
  );

  const CATEGORY_SCREEN_MARKERS_SET = toNormalizedSet([
    ...KEYWORDS.fakePage, ...KEYWORDS.fakeProfile, ...KEYWORDS.under18,
    ...KEYWORDS.violent, ...KEYWORDS.scamFraud, ...KEYWORDS.adultContent,
    ...KEYWORDS.restrictedItems, ...KEYWORDS.somethingElse
  ]);

  const enrichStep = (step) => {
    if (step.keywordSet instanceof Set) return step;
    if (step.keywords && step.keywords.length) {
      const set = toNormalizedSet(step.keywords);
      let maxLen = 0;
      for (const kw of set) if (kw.length > maxLen) maxLen = kw.length;
      return { ...step, keywordSet: set, maxKeywordLen: maxLen };
    }
    return step;
  };

  const makeSteps = (targetMode, categorySteps, includeSubmitAndNext = true) => {
    const isPage = targetMode === 'page';
    const steps = [
      { name: 'Menu (3 dots)', special: 'menu', scope: 'document' },
      { name: isPage ? 'Report Page' : 'Report profile', keywords: isPage ? KEYWORDS.reportPage : KEYWORDS.reportProfile, scope: 'dropdown' },
      { name: isPage ? 'Something about this Page' : 'Something about this profile', keywords: isPage ? KEYWORDS.somethingAboutPage : KEYWORDS.somethingAboutProfile, optional: true, isSomethingAbout: true, scope: 'dialog' },
      ...categorySteps.map((s) => ({ scope: 'dialog', ...s }))
    ];
    if (includeSubmitAndNext) {
      steps.push(
        { name: 'Submit', keywords: KEYWORDS.submit, action: true, canAdvanceToDone: true, scope: 'dialog' },
        { name: 'Next', keywords: KEYWORDS.next, action: true, optional: true, scope: 'dialog' }
      );
    } else {
      steps.push({ name: 'Next', keywords: KEYWORDS.next, action: true, optional: true, scope: 'dialog' });
    }
    steps.push({ name: 'Done', keywords: KEYWORDS.done, action: true, done: true, scope: 'dialog' });
    return steps.map(enrichStep);
  };

  const buildFlowsForMode = (mode) => {
    const isPage = mode === 'page';
    const fakeLabel = isPage ? 'Fake Page' : 'Fake profile';
    const fakeKeywords = isPage ? KEYWORDS.fakePage : KEYWORDS.fakeProfile;
    return [
      { name: 'Scam - Fraud or scam', steps: makeSteps(mode, [{ name: 'Scam, fraud', keywords: KEYWORDS.scamFraud, scrollable: true }, { name: 'Fraud or scam', keywords: KEYWORDS.fraudOrScam, scrollable: true }]) },
      { name: 'Scam - Sharing false information', steps: makeSteps(mode, [{ name: 'Scam, fraud', keywords: KEYWORDS.scamFraud, scrollable: true }, { name: 'Sharing false information', keywords: KEYWORDS.falseInfo, scrollable: true }], false) },
      { name: 'Scam - Spam', steps: makeSteps(mode, [{ name: 'Scam, fraud', keywords: KEYWORDS.scamFraud, scrollable: true }, { name: 'Spam', keywords: KEYWORDS.spam, scrollable: true }], false) },
      { name: 'Violent - Credible threat to safety', steps: makeSteps(mode, [{ name: 'Violent, hateful content', keywords: KEYWORDS.violent, scrollable: true }, { name: 'Credible threat to safety', keywords: KEYWORDS.credibleThreat, scrollable: true }]) },
      { name: 'Violent - Seems like terrorism', steps: makeSteps(mode, [{ name: 'Violent, hateful content', keywords: KEYWORDS.violent, scrollable: true }, { name: 'Seems like terrorism', keywords: KEYWORDS.terrorism, scrollable: true }]) },
      { name: 'Fake - Not a real person', steps: makeSteps(mode, [{ name: fakeLabel, keywords: fakeKeywords }, { name: "They're not a real person", keywords: KEYWORDS.notRealPerson }]) },
      { name: 'Fake - Me', steps: makeSteps(mode, [{ name: fakeLabel, keywords: fakeKeywords }, { name: 'Me', keywords: KEYWORDS.me }]) },
      { name: 'Fake - Celebrity or public figure', steps: makeSteps(mode, [{ name: fakeLabel, keywords: fakeKeywords }, { name: 'A celebrity or public figure', keywords: KEYWORDS.celebrity, scrollable: true }, { name: 'Type MetaPH URL', inputData: CELEBRITY_TARGET_URL, special: 'input' }, { name: 'Select MetaPH', inputData: CELEBRITY_TARGET_URL, special: 'meta' }, { name: 'Next', keywords: KEYWORDS.next, action: true, optional: true }]) },
      { name: 'Under 18 - Physical abuse', steps: makeSteps(mode, [{ name: 'Problem involving someone under 18', keywords: KEYWORDS.under18, scrollable: true }, { name: 'Physical abuse', keywords: KEYWORDS.physicalAbuse, scrollable: true }]) },
      { name: 'Under 18 - Bullying or harassment', steps: makeSteps(mode, [{ name: 'Problem involving someone under 18', keywords: KEYWORDS.under18, scrollable: true }, { name: 'Bullying or harassment', keywords: KEYWORDS.bullyingOrHarassment, scrollable: true }]) },
      { name: 'Something else', steps: makeSteps(mode, [{ name: 'Something else', keywords: KEYWORDS.somethingElse, scrollable: true }], false) },
      { name: 'Restricted - Highly addictive drugs', steps: makeSteps(mode, [{ name: 'Selling or promoting restricted items', keywords: KEYWORDS.restrictedItems, scrollable: true }, { name: 'Drugs', keywords: KEYWORDS.drugs, scrollable: true }, { name: 'Highly addictive drugs like cocaine, heroin or fentanyl', keywords: KEYWORDS.addictiveDrugs, scrollable: true }]) },
      { name: 'Restricted - Weapons', steps: makeSteps(mode, [{ name: 'Selling or promoting restricted items', keywords: KEYWORDS.restrictedItems, scrollable: true }, { name: 'Weapons', keywords: KEYWORDS.weapons, scrollable: true }]) },
      { name: 'Restricted - Alcohol', steps: makeSteps(mode, [{ name: 'Selling or promoting restricted items', keywords: KEYWORDS.restrictedItems, scrollable: true }, { name: 'Alcohol', keywords: KEYWORDS.alcohol, scrollable: true }]) },
      { name: 'Restricted - Tobacco', steps: makeSteps(mode, [{ name: 'Selling or promoting restricted items', keywords: KEYWORDS.restrictedItems, scrollable: true }, { name: 'Tobacco', keywords: KEYWORDS.tobacco, scrollable: true }]) },
      { name: 'Restricted - Gambling', steps: makeSteps(mode, [{ name: 'Selling or promoting restricted items', keywords: KEYWORDS.restrictedItems, scrollable: true }, { name: 'Gambling', keywords: KEYWORDS.gambling, scrollable: true }]) },
      { name: 'Restricted - Animals', steps: makeSteps(mode, [{ name: 'Selling or promoting restricted items', keywords: KEYWORDS.restrictedItems, scrollable: true }, { name: 'Animals', keywords: KEYWORDS.animals, scrollable: true }]) },
      { name: 'Under 18 - Threatening nude images', steps: makeSteps(mode, [{ name: 'Problem involving someone under 18', keywords: KEYWORDS.under18, scrollable: true }, { name: 'Threatening to share my nude images', keywords: KEYWORDS.nudeThreatUnder18, scrollable: true }]) },
      { name: 'Under 18 - Sexual exploitation', steps: makeSteps(mode, [{ name: 'Problem involving someone under 18', keywords: KEYWORDS.under18, scrollable: true }, { name: 'Seems like sexual exploitation', keywords: KEYWORDS.sexualExploitationUnder18, scrollable: true }]) },
      { name: 'Adult - Prostitution', steps: makeSteps(mode, [{ name: 'Adult content', keywords: KEYWORDS.adultContent, scrollable: true }, { name: 'Seems like prostitution', keywords: KEYWORDS.adultProstitution, scrollable: true }]) }
    ];
  };

  let dieCheckInterval = null;
  let domObserver = null;
  let domWakeTimer = null;
  let lastDieCheckTs = 0;
  let lastDieResult = null;
  let isRunning = false;
  let isStopped = false;
  let dieTriggered = false;
  let sessionToken = 0;
  let totalReports = Math.max(0, Number(cfg.initialReports) || 0);
  let loopCount = Math.max(0, Number(cfg.initialLoops) || 0);
  let maxLoopsLimit = Math.max(0, Number(cfg.maxLoops) || 0);

  const activeSleepResolvers = new Set();
  const domWaitResolvers = new Set();
  const scrollableCache = new WeakMap();

  const isSessionAlive = (activeSession) => !isStopped && !dieTriggered && sessionToken === activeSession;

  const wakeAllWaiters = () => {
    for (const r of [...activeSleepResolvers]) { activeSleepResolvers.delete(r); r(); }
    for (const r of [...domWaitResolvers]) { domWaitResolvers.delete(r); r(); }
  };

  const wakeDomWaiters = () => {
    for (const r of [...domWaitResolvers]) { domWaitResolvers.delete(r); r(); }
  };

  const sleep = (ms, activeSession = null) => {
    if (ms <= 0) return Promise.resolve();
    if (activeSession !== null && !isSessionAlive(activeSession)) return Promise.resolve();
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        activeSleepResolvers.delete(finish);
        resolve();
      };
      const timer = setTimeout(finish, ms);
      activeSleepResolvers.add(finish);
    });
  };

  const waitNextTick = (maxMs, activeSession) => {
    if (!isSessionAlive(activeSession)) return Promise.resolve();
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        domWaitResolvers.delete(finish);
        activeSleepResolvers.delete(finish);
        resolve();
      };
      const timer = setTimeout(finish, maxMs);
      domWaitResolvers.add(finish);
      activeSleepResolvers.add(finish);
    });
  };

  function isElementVisible(el) {
    if (!el || !el.isConnected) return false;
    if (el.closest('[aria-hidden="true"]')) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    const style = window.getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden' && parseFloat(style.opacity) !== 0;
  }

  function isElementDisabled(el) {
    return !el || Boolean(el.closest('[aria-disabled="true"], [disabled]'));
  }

  function resolveClickableTarget(el, root) {
    let curr = el;
    while (curr && curr !== document.body && curr !== document.documentElement) {
      if (root !== document && !root.contains(curr)) break;
      if (window.getComputedStyle(curr).pointerEvents !== 'none') return curr;
      curr = curr.parentElement;
    }
    return el;
  }

  function getVisibleContainersOrdered(selector) {
    const raw = document.querySelectorAll(selector);
    if (!raw.length) return [];
    const visible = [];
    for (let i = 0; i < raw.length; i++) if (isElementVisible(raw[i])) visible.push(raw[i]);
    if (visible.length <= 1) return visible;
    return visible
      .map((node, index) => {
        const z = parseInt(window.getComputedStyle(node).zIndex, 10);
        return { node, index, z: Number.isNaN(z) ? 0 : z };
      })
      .sort((a, b) => (b.z !== a.z ? b.z - a.z : b.index - a.index))
      .map((item) => item.node);
  }

  function getTopmostVisibleContainer(selector) {
    const ordered = getVisibleContainersOrdered(selector);
    return ordered.length > 0 ? ordered[0] : null;
  }

  function getActiveScopes(scopeType) {
    if (scopeType === 'document') return [document];
    if (scopeType === 'dropdown') {
      const menus = getVisibleContainersOrdered('[role="menu"], [role="listbox"]');
      return menus.length > 0 ? menus : getVisibleContainersOrdered('[role="dialog"]');
    }
    if (scopeType === 'dialog') return getVisibleContainersOrdered('[role="dialog"]');
    return [document];
  }

  const LOADING_SELECTOR = '[role="progressbar"], [aria-busy="true"], img[src*="loading"], i[class*="loading"]';

  function hasVisibleLoaderIn(root) {
    if (!root) return false;
    const nodes = root.querySelectorAll(LOADING_SELECTOR);
    for (let i = 0; i < nodes.length; i++) if (isElementVisible(nodes[i])) return true;
    return false;
  }

  function isContainerLoadingOrBlank(container) {
    if (!container || !isElementVisible(container)) return true;
    if (hasVisibleLoaderIn(container)) return true;
    return (container.textContent || '').trim().length < 2;
  }

  function isScopeLoadingOrBlank(scopeType) {
    if (scopeType === 'document') return !document.body || (document.body.textContent || '').trim().length < 2;
    const scopes = getActiveScopes(scopeType);
    if (!scopes.length) return true;
    for (let i = 0; i < scopes.length; i++) if (!isContainerLoadingOrBlank(scopes[i])) return false;
    return true;
  }

  function getScrollablesForDialog(dialog) {
    const cached = scrollableCache.get(dialog);
    if (cached && cached.length > 0) {
      const stillValid = cached.filter((el) => el.isConnected && el.scrollHeight > el.clientHeight + 10);
      if (stillValid.length > 0) return stillValid;
    }
    const found = [];
    const nodes = [dialog, ...dialog.querySelectorAll('div')];
    for (let i = 0; i < nodes.length; i++) {
      const el = nodes[i];
      if (el.scrollHeight > el.clientHeight + 10 && isElementVisible(el)) {
        if (/(auto|scroll)/.test(window.getComputedStyle(el).overflowY)) found.push(el);
      }
    }
    if (found.length > 0) scrollableCache.set(dialog, found);
    return found;
  }

  function scrollActiveDialog(stepPx = 380) {
    const dialogs = getVisibleContainersOrdered('[role="dialog"]');
    for (let i = 0; i < dialogs.length; i++) {
      const scrollables = getScrollablesForDialog(dialogs[i]);
      if (scrollables.length > 0) {
        let moved = false;
        for (let j = 0; j < scrollables.length; j++) {
          const sc = scrollables[j];
          const prevTop = sc.scrollTop;
          sc.scrollTop = Math.min(sc.scrollHeight, sc.scrollTop + stepPx);
          if (sc.scrollTop > prevTop + 2) moved = true;
        }
        return moved;
      }
    }
    return false;
  }

  function resetActiveDialogScroll() {
    const dialogs = getVisibleContainersOrdered('[role="dialog"]');
    for (let i = 0; i < dialogs.length; i++) {
      const scrollables = getScrollablesForDialog(dialogs[i]);
      for (let j = 0; j < scrollables.length; j++) scrollables[j].scrollTop = 0;
    }
  }

  function simulateClick(el, highlight = HIGHLIGHT_CLICKS, shouldFocus = true) {
    if (!el || !isElementVisible(el) || isElementDisabled(el)) return false;
    const rectBefore = el.getBoundingClientRect();
    if (rectBefore.top < 0 || rectBefore.bottom > window.innerHeight || rectBefore.left < 0 || rectBefore.right > window.innerWidth) {
      try { el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); }
      catch { el.scrollIntoView({ block: 'center' }); }
    }
    const rect = el.getBoundingClientRect();
    const clientX = rect.left + rect.width / 2;
    const clientY = rect.top + rect.height / 2;
    if (shouldFocus && typeof el.focus === 'function') {
      try { el.focus({ preventScroll: true }); } catch { el.focus(); }
    }
    const commonOpts = { bubbles: true, cancelable: true, composed: true, view: window, clientX, clientY, button: 0, buttons: 1 };
    try {
      if (typeof PointerEvent === 'function') {
        el.dispatchEvent(new PointerEvent('pointerdown', { ...commonOpts, pointerId: 1, pointerType: IS_MOBILE ? 'touch' : 'mouse', isPrimary: true }));
      }
      el.dispatchEvent(new MouseEvent('mousedown', commonOpts));
      if (typeof PointerEvent === 'function') {
        el.dispatchEvent(new PointerEvent('pointerup', { ...commonOpts, buttons: 0, pointerId: 1, pointerType: IS_MOBILE ? 'touch' : 'mouse', isPrimary: true }));
      }
      el.dispatchEvent(new MouseEvent('mouseup', { ...commonOpts, buttons: 0 }));
      if (shouldFocus && typeof el.click === 'function') el.click();
      else el.dispatchEvent(new MouseEvent('click', { ...commonOpts, buttons: 0 }));
    } catch {
      if (typeof el.click === 'function') el.click();
    }
    return true;
  }

  const INTERACTIVE_SELECTOR = 'button, [role="button"], [role="menuitem"], [role="option"], [role="radio"], label, a[href], [tabindex="0"]';

  function getMaxLen(set) {
    let max = 0;
    for (const s of set) if (s.length > max) max = s.length;
    return max;
  }

  function findExactInRoot(root, normalizedSet, actionOnly, maxKeywordLen = 0) {
    const lenLimit = (maxKeywordLen || getMaxLen(normalizedSet)) + 32;
    const candidates = root.querySelectorAll(actionOnly ? `${INTERACTIVE_SELECTOR}, span` : `${INTERACTIVE_SELECTOR}, span, li, p, div`);
    const interactiveMatches = [];
    const fallbackMatches = [];

    for (let i = 0; i < candidates.length; i++) {
      const el = candidates[i];
      const raw = el.textContent;
      if (!raw || raw.length > lenLimit) continue;
      const text = normalizeText(raw);
      if (!text || !normalizedSet.has(text) || !isElementVisible(el)) continue;

      let hasMatchingChild = false;
      for (let c = 0; c < el.children.length; c++) {
        if (normalizeText(el.children[c].textContent || '') === text && isElementVisible(el.children[c])) {
          hasMatchingChild = true;
          break;
        }
      }
      if (hasMatchingChild) continue;

      const closestInteractive = el.closest(INTERACTIVE_SELECTOR);
      if (closestInteractive && isElementVisible(closestInteractive) && !isElementDisabled(closestInteractive) && (root === document || root.contains(closestInteractive))) {
        const chosen = closestInteractive.getBoundingClientRect().height > 200 ? el : closestInteractive;
        const finalTarget = resolveClickableTarget(chosen, root);
        if (finalTarget && isElementVisible(finalTarget) && !isElementDisabled(finalTarget)) {
          interactiveMatches.push(finalTarget);
          continue;
        }
      }

      if (!actionOnly) {
        const finalTarget = resolveClickableTarget(el, root);
        if (finalTarget && isElementVisible(finalTarget) && !isElementDisabled(finalTarget)) fallbackMatches.push(finalTarget);
      }
    }

    if (interactiveMatches.length > 0) {
      const unique = [...new Set(interactiveMatches)];
      return unique[unique.length - 1];
    }
    if (fallbackMatches.length > 0) {
      const unique = [...new Set(fallbackMatches)];
      return unique[unique.length - 1];
    }
    return null;
  }

  function findExactVisibleElement(keywordsOrSet, scopeType = 'dialog', actionOnly = false, maxKeywordLen = 0) {
    const normalizedSet = keywordsOrSet instanceof Set
      ? keywordsOrSet
      : Array.isArray(keywordsOrSet) && keywordsOrSet.length
      ? toNormalizedSet(keywordsOrSet)
      : null;
    if (!normalizedSet || !normalizedSet.size) return null;
    const roots = getActiveScopes(scopeType);
    for (let i = 0; i < roots.length; i++) {
      const match = findExactInRoot(roots[i], normalizedSet, actionOnly, maxKeywordLen);
      if (match) return match;
    }
    return null;
  }

  function findProfileMenuButton() {
    const normalizedLabels = KEYWORD_SETS.menu;
    const candidates = document.querySelectorAll('[aria-label]');
    for (let i = 0; i < candidates.length; i++) {
      const el = candidates[i];
      const ariaLabel = normalizeText(el.getAttribute('aria-label') || '');
      if (!ariaLabel || !normalizedLabels.has(ariaLabel)) continue;
      if (el.closest('[role="dialog"]') || !isElementVisible(el) || isElementDisabled(el)) continue;
      return resolveClickableTarget(el.closest('button, [role="button"]') || el, document);
    }
    return null;
  }

  function findPageInputElement() {
    const dialogs = getActiveScopes('dialog');
    for (let i = 0; i < dialogs.length; i++) {
      const root = dialogs[i];
      const inputs = root.querySelectorAll('input, textarea');
      for (let j = 0; j < inputs.length; j++) {
        const input = inputs[j];
        const ariaLabel = normalizeText(input.getAttribute('aria-label') || '');
        const placeholder = normalizeText(input.getAttribute('placeholder') || '');
        if ((PAGE_INPUT_LABELS_SET.has(ariaLabel) || PAGE_INPUT_LABELS_SET.has(placeholder)) && isElementVisible(input) && !isElementDisabled(input)) return input;
      }
      const fallbackInput = root.querySelector('input[role="combobox"], input[type="search"], input[type="text"], input:not([type])');
      if (fallbackInput && isElementVisible(fallbackInput) && !isElementDisabled(fallbackInput)) return fallbackInput;
    }
    return null;
  }

  function setReactInputValue(inputEl, value) {
    if (!inputEl || !isElementVisible(inputEl) || isElementDisabled(inputEl)) return false;
    try { inputEl.focus({ preventScroll: true }); } catch { inputEl.focus(); }
    const lastValue = inputEl.value;
    const proto = inputEl.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    const nativeSetter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    if (nativeSetter) nativeSetter.call(inputEl, value);
    else inputEl.value = value;
    if (inputEl._valueTracker) inputEl._valueTracker.setValue(lastValue);
    try { inputEl.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: true, data: value, inputType: 'insertText' })); }
    catch { inputEl.dispatchEvent(new Event('input', { bubbles: true })); }
    inputEl.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  }

  function getTypeaheadContainers(inputEl) {
    const containers = [];
    const seen = new Set();
    const addIfValid = (node) => {
      if (!node || seen.has(node) || !isElementVisible(node)) return;
      seen.add(node);
      containers.push(node);
    };
    if (inputEl && inputEl.isConnected) {
      for (const attr of [inputEl.getAttribute('aria-controls'), inputEl.getAttribute('aria-owns')]) {
        if (!attr) continue;
        for (const id of attr.split(/\s+/)) if (id) addIfValid(document.getElementById(id));
      }
    }
    for (const lb of getVisibleContainersOrdered('[role="listbox"], ul[role="listbox"]')) addIfValid(lb);
    return containers;
  }

  function isValidTypeaheadCandidate(el, inputEl) {
    if (!el || !isElementVisible(el) || isElementDisabled(el)) return false;
    if (inputEl && (el === inputEl || el.contains(inputEl))) return false;
    if (el.querySelector('input, textarea')) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 60 || rect.height < 24 || rect.height > 140) return false;
    const aria = normalizeText(el.getAttribute('aria-label') || '');
    const txt = normalizeText(el.textContent || '');
    if (!txt && !el.querySelector('img, image')) return false;
    return !(IGNORED_OPTION_TEXTS.has(aria) || IGNORED_OPTION_TEXTS.has(txt));
  }

  function pickFirstOrderedCandidate(elements, inputEl, root) {
    const valid = [];
    for (let i = 0; i < elements.length; i++) {
      const el = elements[i];
      if (!isValidTypeaheadCandidate(el, inputEl)) continue;
      const target = resolveClickableTarget(el, root);
      if (!isValidTypeaheadCandidate(target, inputEl)) continue;
      valid.push({ el: target, top: target.getBoundingClientRect().top, text: normalizeText(target.textContent || '') });
    }
    if (!valid.length) return null;
    valid.sort((a, b) => a.top - b.top);
    const metaMatch = valid.find((item) => item.text.includes('metaph') || item.text.includes('meta philippines')) || valid.find((item) => item.text.includes('meta'));
    return (metaMatch || valid[0]).el;
  }

  function findFirstTypeaheadOption(inputEl) {
    const containers = getTypeaheadContainers(inputEl);
    for (const container of containers) {
      const matchedRole = pickFirstOrderedCandidate(container.querySelectorAll('[role="option"]'), inputEl, container);
      if (matchedRole) return matchedRole;
      const matchedRow = pickFirstOrderedCandidate(container.querySelectorAll('li, [role="button"], button, a[href], [tabindex="0"], [tabindex="-1"]'), inputEl, container);
      if (matchedRow) return matchedRow;
    }
    return null;
  }

  function isTypeaheadSelectionConfirmed(inputEl, clickedOption) {
    if (findExactVisibleElement(KEYWORD_SETS.next, 'dialog', true)) return true;
    if (findExactVisibleElement(KEYWORD_SETS.submit, 'dialog', true)) return true;
    if (inputEl && (!inputEl.isConnected || !isElementVisible(inputEl))) return true;
    if (clickedOption && (!clickedOption.isConnected || !isElementVisible(clickedOption)) && !findFirstTypeaheadOption(inputEl)) return true;
    return false;
  }

  async function waitForTypeaheadConfirmation(inputEl, optionEl, maxWaitMs, activeSession) {
    const deadline = Date.now() + maxWaitMs;
    while (Date.now() < deadline && isSessionAlive(activeSession)) {
      if (checkAndHandleDie()) return false;
      if (isTypeaheadSelectionConfirmed(inputEl, optionEl)) return true;
      await waitNextTick(getSpeed().poll, activeSession);
    }
    return isTypeaheadSelectionConfirmed(inputEl, optionEl);
  }

  async function runInputStep(step, activeSession) {
    const deadline = Date.now() + getSpeed().stepTimeout;
    while (isSessionAlive(activeSession)) {
      if (checkAndHandleDie()) return false;
      if (Date.now() > deadline) return 'timeout';
      const inputEl = findPageInputElement();
      if (inputEl) {
        simulateClick(inputEl, false, true);
        await sleep(50, activeSession);
        if (setReactInputValue(inputEl, step.inputData)) {
          await sleep(getSpeed().afterInput, activeSession);
          return true;
        }
      }
      await waitNextTick(getSpeed().poll, activeSession);
    }
    return false;
  }

  async function runMetaSelectStep(step, activeSession) {
    const baseUrl = (step.inputData || CELEBRITY_TARGET_URL).replace(/\/+$/, '');
    const startTs = Date.now();
    let lastRetypeTs = startTs;
    let toggleSlash = true;
    let clickAttempts = 0;
    const deadline = startTs + getSpeed().stepTimeout;

    while (isSessionAlive(activeSession)) {
      if (checkAndHandleDie()) return false;
      if (Date.now() > deadline) return 'timeout';
      const speed = getSpeed();
      const inputEl = findPageInputElement();
      const optionEl = findFirstTypeaheadOption(inputEl);
      if (optionEl) {
        clickAttempts++;
        simulateClick(optionEl, HIGHLIGHT_CLICKS, false);
        if (await waitForTypeaheadConfirmation(inputEl, optionEl, speed.metaConfirmWait, activeSession)) return true;
        if (clickAttempts >= 2 && inputEl && isElementVisible(inputEl)) {
          inputEl.focus();
          inputEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
          await sleep(90, activeSession);
          inputEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
          if (await waitForTypeaheadConfirmation(inputEl, optionEl, speed.metaConfirmWait, activeSession)) return true;
        }
      } else if (Date.now() - lastRetypeTs >= speed.metaRetypeDelay && inputEl && isElementVisible(inputEl)) {
        setReactInputValue(inputEl, toggleSlash ? `${baseUrl}/` : baseUrl);
        toggleSlash = !toggleSlash;
        lastRetypeTs = Date.now();
      }
      await waitNextTick(speed.poll, activeSession);
    }
    return false;
  }

  function matchDieIndicator(rawText) {
    if (!rawText) return null;
    const text = normalizeText(rawText);
    if (!text) return null;
    for (let i = 0; i < DIE_PAGE_TEXT_INDICATORS.length; i++) {
      if (text.includes(DIE_PAGE_TEXT_INDICATORS[i])) return DIE_PAGE_TEXT_INDICATORS[i];
    }
    return null;
  }

  function detectDieState() {
    const title = normalizeText(document.title || '');
    for (let i = 0; i < DIE_TITLE_INDICATORS.length; i++) {
      if (title.includes(DIE_TITLE_INDICATORS[i])) return DIE_TITLE_INDICATORS[i];
    }
    for (const selector of ['[role="dialog"], [role="alertdialog"], [role="alert"]', 'h1, h2, h3, [role="heading"]', '[role="main"]']) {
      const nodes = document.querySelectorAll(selector);
      for (let i = 0; i < nodes.length; i++) {
        const node = nodes[i];
        if (!isElementVisible(node)) continue;
        const txt = node.innerText || node.textContent || '';
        if (txt.length > 4000) continue;
        const matched = matchDieIndicator(txt);
        if (matched) return matched;
      }
    }
    return null;
  }

  function stopObservers() {
    if (dieCheckInterval) { clearInterval(dieCheckInterval); dieCheckInterval = null; }
    if (domObserver) { domObserver.disconnect(); domObserver = null; }
    if (domWakeTimer) { clearTimeout(domWakeTimer); domWakeTimer = null; }
  }

  function triggerDieStop(reason) {
    if (dieTriggered) return true;
    dieTriggered = true;
    isStopped = true;
    isRunning = false;
    sessionToken++;
    wakeAllWaiters();
    stopObservers();
    emitEvent({ type: 'dead', reason: reason || 'unavailable', reports: totalReports, loops: loopCount });
    return true;
  }

  function checkAndHandleDie(force = false) {
    if (dieTriggered) return true;
    const now = Date.now();
    if (!force && now - lastDieCheckTs < 220) return Boolean(lastDieResult);
    lastDieCheckTs = now;
    lastDieResult = detectDieState();
    if (lastDieResult) return triggerDieStop(lastDieResult);
    return false;
  }

  function startObservers() {
    stopObservers();
    lastDieCheckTs = 0;
    lastDieResult = null;
    if (checkAndHandleDie(true)) return;
    dieCheckInterval = setInterval(() => {
      if (!isRunning || isStopped) { stopObservers(); return; }
      checkAndHandleDie(true);
    }, 350);
    if (typeof MutationObserver === 'function' && document.body) {
      domObserver = new MutationObserver(() => {
        if (!isRunning || isStopped) { stopObservers(); return; }
        if (!domWakeTimer) {
          domWakeTimer = setTimeout(() => {
            domWakeTimer = null;
            if (!isRunning || isStopped) return;
            checkAndHandleDie(false);
            wakeDomWaiters();
          }, getSpeed().domDebounce);
        }
      });
      domObserver.observe(document.body, { childList: true, subtree: true, attributes: true });
    }
  }

  function locateStepElement(step) {
    if (!step) return null;
    if (step.special === 'menu') return findProfileMenuButton();
    if (step.special === 'input') return findPageInputElement();
    return findExactVisibleElement(step.keywordSet || step.keywords, step.scope || 'dialog', Boolean(step.action), step.maxKeywordLen || 0);
  }

  function isAlreadyPastStep(step, nextStep) {
    if (step.optional) {
      if (nextStep && !nextStep.special && locateStepElement(nextStep)) return true;
      if (step.isSomethingAbout && findExactVisibleElement(CATEGORY_SCREEN_MARKERS_SET, 'dialog', false)) return true;
    }
    if (step.canAdvanceToDone && findExactVisibleElement(KEYWORD_SETS.done, 'dialog', true)) return true;
    return false;
  }

  async function closeStuckDialogs(activeSession) {
    for (let attempt = 0; attempt < 3 && isSessionAlive(activeSession); attempt++) {
      const dialog = getTopmostVisibleContainer('[role="dialog"]');
      if (!dialog) return;
      const closeBtn = findExactInRoot(dialog, CLOSE_LABELS_SET, true, 16);
      if (closeBtn) simulateClick(closeBtn, false, true);
      else document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      await sleep(250, activeSession);
    }
  }

  async function waitForStepTarget(step, nextStep, activeSession) {
    let lastScrollTime = 0;
    let loadedSince = 0;
    let nextVisibleStreak = 0;
    let atBottomStreak = 0;
    const startTs = Date.now();
    while (isSessionAlive(activeSession)) {
      if (checkAndHandleDie()) return null;
      const el = locateStepElement(step);
      if (el) return { element: el };
      const speed = getSpeed();
      if (isScopeLoadingOrBlank(step.scope || 'dialog')) {
        loadedSince = 0;
        if (Date.now() - startTs > speed.stepTimeout + 5000) return { timedOut: true };
        await waitNextTick(speed.poll, activeSession);
        continue;
      }
      if (!loadedSince) loadedSince = Date.now();
      if (Date.now() - loadedSince > speed.stepTimeout) return { timedOut: true };
      if (step.optional || step.canAdvanceToDone) {
        if (isAlreadyPastStep(step, nextStep)) {
          nextVisibleStreak++;
          if (nextVisibleStreak >= speed.optionalConfirmTicks) return { proceedToNext: true };
        } else nextVisibleStreak = 0;
      }
      if (step.scrollable && Date.now() - loadedSince >= 140) {
        const now = Date.now();
        if (now - lastScrollTime >= speed.scrollInterval) {
          lastScrollTime = now;
          if (!scrollActiveDialog(speed.scrollStep)) {
            atBottomStreak++;
            if (atBottomStreak >= 2) { resetActiveDialogScroll(); atBottomStreak = 0; }
          } else atBottomStreak = 0;
          continue;
        }
      }
      await waitNextTick(speed.poll, activeSession);
    }
    return null;
  }

  async function waitForPostClickTransition(step, nextStep, clickedEl, activeSession) {
    const speed = getSpeed();
    if (step.special === 'menu') { await sleep(speed.afterMenu, activeSession); return; }
    if (step.done) { await sleep(speed.afterDone, activeSession); return; }
    if (step.action) { await sleep(speed.afterAction, activeSession); return; }
    await sleep(speed.afterStep, activeSession);
  }

  async function runReportFlow(flow, activeSession) {
    for (let i = 0; i < flow.steps.length; i++) {
      if (!isSessionAlive(activeSession) || checkAndHandleDie()) return false;
      const step = flow.steps[i];
      const nextStep = i + 1 < flow.steps.length ? flow.steps[i + 1] : null;
      if (step.special === 'input') {
        const ok = await runInputStep(step, activeSession);
        if (ok === 'timeout') { await closeStuckDialogs(activeSession); return false; }
        if (!ok) return false;
        continue;
      }
      if (step.special === 'meta') {
        const ok = await runMetaSelectStep(step, activeSession);
        if (ok === 'timeout') { await closeStuckDialogs(activeSession); return false; }
        if (!ok) return false;
        continue;
      }
      let clicked = false;
      while (!clicked && isSessionAlive(activeSession)) {
        if (checkAndHandleDie()) return false;
        const result = await waitForStepTarget(step, nextStep, activeSession);
        if (!result || !isSessionAlive(activeSession) || checkAndHandleDie()) return false;
        if (result.timedOut) { await closeStuckDialogs(activeSession); return false; }
        if (result.proceedToNext) { clicked = true; break; }
        clicked = simulateClick(result.element);
        if (clicked) await waitForPostClickTransition(step, nextStep, result.element, activeSession);
        else await waitNextTick(getSpeed().poll, activeSession);
      }
    }
    if (!isSessionAlive(activeSession) || checkAndHandleDie()) return false;
    totalReports += 1;
    emitEvent({ type: 'progress', reports: totalReports, loops: loopCount, flow: flow.name });
    return true;
  }

  async function startEngine(selectedMode) {
    if (isRunning) return;
    sessionToken++;
    const activeSession = sessionToken;
    totalReports = Math.max(totalReports, Number(window.__CHDS_CONFIG__?.initialReports) || 0);
    loopCount = Math.max(0, Number(window.__CHDS_CONFIG__?.initialLoops) || 0);
    maxLoopsLimit = Math.max(0, Number(window.__CHDS_CONFIG__?.maxLoops) || 0);
    isStopped = false;
    dieTriggered = false;
    isRunning = true;

    startObservers();
    if (dieTriggered) return;

    const flows = buildFlowsForMode(selectedMode === 'profile' ? 'profile' : 'page');
    emitEvent({ type: 'progress', reports: totalReports, loops: loopCount, flow: 'ENGINE_START' });

    while (isSessionAlive(activeSession)) {
      if (maxLoopsLimit > 0 && loopCount >= maxLoopsLimit) {
        emitEvent({ type: 'loop_limit_reached', reports: totalReports, loops: loopCount, maxLoops: maxLoopsLimit });
        break;
      }
      for (let idx = 0; idx < flows.length; idx++) {
        if (!isSessionAlive(activeSession) || checkAndHandleDie()) break;
        await runReportFlow(flows[idx], activeSession);
        if (isSessionAlive(activeSession)) await sleep(getSpeed().betweenReports, activeSession);
      }
      if (isSessionAlive(activeSession)) {
        loopCount += 1;
        emitEvent({ type: 'progress', reports: totalReports, loops: loopCount, flow: 'LOOP_DONE' });
        if (maxLoopsLimit > 0 && loopCount >= maxLoopsLimit) {
          emitEvent({ type: 'loop_limit_reached', reports: totalReports, loops: loopCount, maxLoops: maxLoopsLimit });
          break;
        }
        await sleep(getSpeed().betweenLoops, activeSession);
      }
    }

    stopObservers();
    if (!dieTriggered) {
      isRunning = false;
      emitEvent({ type: 'stopped', reports: totalReports, loops: loopCount });
    }
  }

  window.__chdsGetStats = () => ({
    reports: Math.max(0, Number(totalReports) || 0),
    loops: Math.max(0, Number(loopCount) || 0)
  });

  window.__chdsAutoReportCleanup = () => {
    emitEvent({ type: 'stats_sync', reports: totalReports, loops: loopCount });
    isStopped = true;
    isRunning = false;
    dieTriggered = false;
    sessionToken++;
    wakeAllWaiters();
    stopObservers();
  };

  if (cfg.autoStart) startEngine(cfg.targetMode || 'page');
})();
"""


def is_snap_stub(path_str: str) -> bool:
    p = Path(path_str)
    if not p.exists():
        return False
    try:
        if p.is_symlink() and "snap" in os.readlink(p).lower():
            return True
        if p.stat().st_size < 32768:
            content = p.read_bytes().decode("utf-8", errors="ignore").lower()
            if "chromium snap" in content or "snapd" in content:
                return True
    except OSError:
        return False
    return False


def find_browser_executable() -> str | None:
    for env_key in ("CHROMIUM_PATH", "PLAYWRIGHT_CHROMIUM_EXECUTABLE"):
        env_path = os.environ.get(env_key, "").strip()
        if env_path and Path(env_path).exists() and not is_snap_stub(env_path):
            return env_path
    for cand in (
        "/usr/bin/chromium",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/data/data/com.termux/files/usr/bin/chromium",
        "chromium",
        "google-chrome",
        "google-chrome-stable",
    ):
        resolved = cand if "/" in cand else shutil.which(cand)
        if resolved and Path(resolved).exists() and not is_snap_stub(resolved):
            return resolved
    for root in (Path.home() / ".cache" / "ms-playwright", Path("/root/.cache/ms-playwright")):
        if not root.exists():
            continue
        for pattern in (
            "chromium-*/chrome-linux*/chrome",
            "chromium-*/chrome-linux*/headless_shell",
            "chromium_headless_shell-*/chrome-linux*/headless_shell",
        ):
            matches = sorted(root.glob(pattern), reverse=True)
            for binary in matches:
                if binary.is_file() and os.access(binary, os.X_OK):
                    return str(binary)
    return None


@dataclass
class CookieAccount:
    account_id: str
    label: str
    cookies: list[dict[str, Any]]
    status: str = "Stored"
    is_dead: bool = False
    reports: int = 0
    loops: int = 0


def _sanitize_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for item in cookies:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "").strip()
        if not name:
            continue
        domain = str(item.get("domain") or ".facebook.com").strip() or ".facebook.com"
        path = str(item.get("path") or "/").strip() or "/"
        cookie: dict[str, Any] = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": path,
        }
        if isinstance(item.get("httpOnly"), bool):
            cookie["httpOnly"] = item["httpOnly"]
        if isinstance(item.get("secure"), bool):
            cookie["secure"] = item["secure"]
        same_site = str(item.get("sameSite") or "").strip().lower()
        if same_site in ("strict", "lax", "none"):
            cookie["sameSite"] = same_site.capitalize() if same_site != "none" else "None"
        exp = item.get("expires")
        if isinstance(exp, (int, float)) and exp > 0:
            cookie["expires"] = float(exp)
        cleaned.append(cookie)
    return cleaned


def parse_cookies_input(raw_text: str) -> list[dict[str, Any]]:
    text = raw_text.strip()
    if not text:
        raise ValueError("Cookie input is empty.")
    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list) or not data:
            raise ValueError("JSON cookie list must be non-empty.")
        normalized = _sanitize_cookies(data)
        if not normalized:
            raise ValueError("No valid cookies found in JSON.")
        return normalized
    parsed: list[dict[str, Any]] = []
    for seg in text.replace("\n", ";").split(";"):
        part = seg.strip()
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        if name.strip():
            parsed.append({"name": name.strip(), "value": value.strip(), "domain": ".facebook.com", "path": "/"})
    if not parsed:
        raise ValueError("Could not parse key=value cookies.")
    return parsed


def normalize_target_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url:
        raise ValueError("Target URL is required.")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    if not parsed.netloc:
        raise ValueError("Invalid Target URL.")
    return url


class AccountStore:
    def __init__(self, path: Path = COOKIES_STORE_PATH) -> None:
        self.path = path
        self.accounts: list[CookieAccount] = []
        self._counter = 0
        self.lock = threading.Lock()
        self._io_lock = threading.Lock()
        self.load()

    def _next_id(self) -> str:
        self._counter += 1
        return f"acc_{self._counter}"

    def load(self) -> None:
        with self.lock:
            self.accounts.clear()
            self._counter = 0
            if not self.path.exists():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                return
            if not isinstance(raw, list):
                return
            for item in raw:
                if not isinstance(item, dict):
                    continue
                acc_id = str(item.get("account_id") or self._next_id())
                if "_" in acc_id and acc_id.split("_")[-1].isdigit():
                    self._counter = max(self._counter, int(acc_id.split("_")[-1]))
                self.accounts.append(
                    CookieAccount(
                        account_id=acc_id,
                        label=str(item.get("label") or acc_id),
                        cookies=_sanitize_cookies(list(item.get("cookies") or [])),
                        status=str(item.get("status") or "Stored"),
                        is_dead=bool(item.get("is_dead", False)),
                        reports=max(0, int(item.get("reports", 0) or 0)),
                        loops=max(0, int(item.get("loops", 0) or 0)),
                    )
                )

    def save(self) -> None:
        with self.lock:
            payload = [
                {
                    "account_id": a.account_id,
                    "label": a.label,
                    "cookies": a.cookies,
                    "status": a.status,
                    "is_dead": a.is_dead,
                    "reports": a.reports,
                    "loops": a.loops,
                }
                for a in self.accounts
            ]
        _atomic_write_json(self.path, payload, self._io_lock)

    def add_cookie(self, raw_cookie_text: str, custom_label: str = "") -> CookieAccount:
        cookies = parse_cookies_input(raw_cookie_text)
        with self.lock:
            acc_id = self._next_id()
            c_user = next((c["value"] for c in cookies if c["name"] == "c_user"), "")
            label = custom_label.strip() or (f"FB ({c_user})" if c_user else f"Account #{self._counter}")
            acc = CookieAccount(account_id=acc_id, label=label, cookies=cookies)
            self.accounts.append(acc)
        self.save()
        return acc

    def update_status(self, account_id: str, status: str) -> None:
        with self.lock:
            for acc in self.accounts:
                if acc.account_id == account_id:
                    acc.status = status
                    break
        self.save()

    def remove(self, account_id: str) -> int:
        with self.lock:
            before = len(self.accounts)
            self.accounts = [a for a in self.accounts if a.account_id != account_id]
            removed = before - len(self.accounts)
        self.save()
        return removed

    def snapshot(self) -> list[CookieAccount]:
        with self.lock:
            return list(self.accounts)


class BotStateStore:
    def __init__(self, path: Path = STATE_STORE_PATH) -> None:
        self.path = path
        self.lock = threading.Lock()
        self._io_lock = threading.Lock()
        self.users: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        with self.lock:
            self.users = {}
            if not self.path.exists():
                return
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("users"), dict):
                    self.users = data["users"]
            except Exception:
                self.users = {}

    def save(self) -> None:
        with self.lock:
            payload = {"users": self.users}
        _atomic_write_json(self.path, payload, self._io_lock)

    def _new_user_entry(self, uid: int, name: str = "", username: str = "", status: str = "pending") -> dict[str, Any]:
        return {
            "uid": uid,
            "name": name or f"User {uid}",
            "username": username,
            "status": status,
            "deleted_accounts": 0,
            "reports_sent": 0,
            "loops_completed": 0,
            "last_report_end_ts": 0.0,
            "last_approval_notify_ts": 0.0,
        }

    def ensure_user(self, uid: int, name: str = "", username: str = "", default_status: str = "pending") -> tuple[dict[str, Any], bool]:
        key = str(uid)
        created = False
        with self.lock:
            if key not in self.users:
                created = True
                status = "approved" if (uid == TG_ADMIN_UID or uid in ENV_ALLOWED_UIDS) else default_status
                self.users[key] = self._new_user_entry(uid, name, username, status)
            else:
                entry = self.users[key]
                if name:
                    entry["name"] = name
                if username:
                    entry["username"] = username
                if uid == TG_ADMIN_UID or uid in ENV_ALLOWED_UIDS:
                    entry["status"] = "approved"
            entry_copy = dict(self.users[key])
        if created:
            self.save()
        return entry_copy, created

    def claim_approval_notify(self, uid: int) -> bool:
        key = str(uid)
        now = time.time()
        with self.lock:
            entry = self.users.setdefault(key, self._new_user_entry(uid, status="pending"))
            last_ts = float(entry.get("last_approval_notify_ts", 0.0) or 0.0)
            if (now - last_ts) < APPROVAL_NOTIFY_COOLDOWN:
                return False
            entry["last_approval_notify_ts"] = now
        self.save()
        return True

    def set_user_status(self, uid: int, status: str) -> dict[str, Any]:
        key = str(uid)
        with self.lock:
            entry = self.users.get(key)
            if not entry:
                entry = self._new_user_entry(uid, status=status)
                self.users[key] = entry
            else:
                entry["status"] = status
            copy = dict(entry)
        self.save()
        return copy

    def get_cooldown_remaining(self, uid: int, is_admin: bool) -> int:
        if is_admin:
            return 0
        key = str(uid)
        with self.lock:
            last_end = float(self.users.get(key, {}).get("last_report_end_ts", 0.0) or 0.0)
        rem = int(REPORT_COOLDOWN_SECONDS - (time.time() - last_end))
        return max(0, rem)

    def mark_report_ended(self, uid: int) -> None:
        key = str(uid)
        with self.lock:
            entry = self.users.setdefault(key, self._new_user_entry(uid, status="approved"))
            entry["last_report_end_ts"] = time.time()
        self.save()

    def record_report(self, uid: int) -> None:
        key = str(uid)
        with self.lock:
            entry = self.users.setdefault(key, self._new_user_entry(uid, status="approved"))
            entry["reports_sent"] = int(entry.get("reports_sent", 0) or 0) + 1
        self.save()

    def record_loop(self, uid: int) -> None:
        key = str(uid)
        with self.lock:
            entry = self.users.setdefault(key, self._new_user_entry(uid, status="approved"))
            entry["loops_completed"] = int(entry.get("loops_completed", 0) or 0) + 1
        self.save()

    def record_deleted_account(self, uid: int) -> None:
        key = str(uid)
        with self.lock:
            entry = self.users.setdefault(key, self._new_user_entry(uid, status="approved"))
            entry["deleted_accounts"] = int(entry.get("deleted_accounts", 0) or 0) + 1
        self.save()

    def leaderboard(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = [dict(v) for v in self.users.values() if v.get("status") == "approved"]
        rows.sort(
            key=lambda r: (
                int(r.get("deleted_accounts", 0) or 0),
                int(r.get("reports_sent", 0) or 0),
            ),
            reverse=True,
        )
        return rows


@dataclass
class AccountWorker:
    account_id: str
    label: str
    cookies: list[dict[str, Any]]
    ui_queue: queue.Queue[dict[str, Any]]
    tg: TelegramBotClient
    chat_id: int
    user_name: str
    target_mode: str
    target_url: str
    max_loops: int
    browser_semaphore: threading.BoundedSemaphore
    executable_path: str | None = None
    reply_to_message_id: int | None = None
    message_thread_id: int | None = None
    stop_event: threading.Event = field(default_factory=threading.Event)
    dead_evidence_lock: threading.Lock = field(default_factory=threading.Lock)
    dead_evidence_sent: threading.Event = field(default_factory=threading.Event)
    mode: str = "attack"
    thread: threading.Thread = field(init=False)
    _sem_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _sem_acquired: bool = field(default=False, init=False, repr=False)
    _dead_owner: bool = field(default=False, init=False, repr=False)
    _dead_reason: str = field(default="", init=False, repr=False)

    def __post_init__(self) -> None:
        self.thread = threading.Thread(target=self._run, name=f"pw-{self.account_id}-{self.chat_id}", daemon=True)
        self.thread.start()

    def _emit(self, payload: dict[str, Any]) -> None:
        self.ui_queue.put({**payload, "account_id": self.account_id})

    def cancel(self) -> None:
        self.stop_event.set()

    def _acquire_slot(self, timeout: float = 180.0) -> bool:
        ok = self.browser_semaphore.acquire(timeout=timeout)
        if ok:
            with self._sem_lock:
                self._sem_acquired = True
        return ok

    def _release_slot(self) -> None:
        with self._sem_lock:
            if self._sem_acquired:
                self._sem_acquired = False
                try:
                    self.browser_semaphore.release()
                except Exception:
                    pass

    def _take_screenshot(self, pg: Page | None, tag: str) -> Path | None:
        if pg is None:
            return None
        try:
            if pg.is_closed():
                return None
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            out = SCREENSHOTS_DIR / f"{self.account_id}_{self.chat_id}_{int(time.time() * 1000)}_{tag}.png"
            pg.screenshot(path=str(out), full_page=False, timeout=15000)
            return out if out.exists() else None
        except Exception:
            return None

    def _detect_login_state(self, context: BrowserContext, page: Page) -> tuple[bool, str]:
        url_now = (page.url or "").strip()
        url_low = url_now.lower()
        body_txt = ""
        try:
            body_txt = (page.inner_text("body") or "").lower()
        except Exception:
            body_txt = ""

        has_c_user = False
        try:
            ctx_cookies = context.cookies([FACEBOOK_HOME_URL])
            has_c_user = any(str(c.get("name") or "") == "c_user" and str(c.get("value") or "").strip() for c in ctx_cookies)
        except Exception:
            has_c_user = any(str(c.get("name") or "") == "c_user" and str(c.get("value") or "").strip() for c in self.cookies)

        has_login_form = False
        try:
            has_login_form = page.locator("input[name='email'], input[name='pass']").count() > 0
        except Exception:
            has_login_form = False

        if "checkpoint" in url_low:
            return False, "Checkpoint / Security Lock"
        if "/login" in url_low or "login.php" in url_low or "/recover" in url_low:
            return False, "Redirected to Login"
        if not has_c_user:
            return False, "Missing c_user Cookie"
        if has_login_form or "log in or sign up" in body_txt or "create new account" in body_txt:
            return False, "Login Form Detected"
        return True, "Logged In"

    def _run(self) -> None:
        if not self._acquire_slot(timeout=180.0):
            self._emit({"type": "log", "message": "Worker queue timeout (server busy).", "level": "warn"})
            return

        pw: Playwright | None = None
        browser: Browser | None = None
        context: BrowserContext | None = None
        page: Page | None = None

        try:
            with sync_playwright() as p:
                pw = p
                launch_kwargs: dict[str, Any] = {
                    "headless": True,
                    "args": [
                        "--no-sandbox",
                        "--disable-setuid-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-gpu",
                        "--disable-blink-features=AutomationControlled",
                        "--renderer-process-limit=1",
                    ],
                }
                if self.executable_path and Path(self.executable_path).exists() and not is_snap_stub(self.executable_path):
                    launch_kwargs["executable_path"] = self.executable_path

                try:
                    browser = pw.chromium.launch(**launch_kwargs)
                except Exception:
                    launch_kwargs.pop("executable_path", None)
                    browser = pw.chromium.launch(**launch_kwargs)

                context = browser.new_context(viewport={"width": 1280, "height": 820})
                if self.cookies:
                    try:
                        context.add_cookies(_sanitize_cookies(self.cookies))
                    except Exception as exc:
                        _log_line(f"Cookie load warning ({self.account_id}): {exc}", "warn")
                page = context.new_page()
                page.set_default_timeout(20000)

                if self.mode == "login":
                    shot_path: Path | None = None
                    logged_in = False
                    reason = "Unknown"
                    try:
                        page.goto(FACEBOOK_HOME_URL, wait_until="domcontentloaded", timeout=30000)
                        page.wait_for_timeout(1200)
                        logged_in, reason = self._detect_login_state(context, page)
                    except Exception as exc:
                        logged_in = False
                        reason = f"Navigation Error: {exc}"
                    finally:
                        shot_path = self._take_screenshot(page, "login_check")
                        if shot_path:
                            try:
                                status_icon = "✅" if logged_in else "❌"
                                status_label = "Logged In" if logged_in else "Not Logged In"
                                cur_url = page.url if page and not page.is_closed() else FACEBOOK_HOME_URL
                                self.tg.send_photo(
                                    self.chat_id,
                                    shot_path,
                                    caption=(
                                        f"{status_icon} <b>Login Check — {status_label}</b>\n"
                                        f"• <b>Account:</b> <code>{_escape_html(self.account_id)}</code>\n"
                                        f"• <b>Reason:</b> <code>{_escape_html(reason)}</code>\n"
                                        f"• <b>URL:</b> <code>{_escape_html(cur_url)}</code>"
                                    ),
                                    reply_to_message_id=self.reply_to_message_id,
                                    message_thread_id=self.message_thread_id,
                                )
                            finally:
                                try:
                                    shot_path.unlink(missing_ok=True)
                                except Exception:
                                    pass
                    self._emit({"type": "login_result", "logged_in": logged_in, "reason": reason})
                    return

                def on_js_event(_source: Any, event: dict[str, Any]) -> None:
                    if not isinstance(event, dict) or self.stop_event.is_set():
                        return
                    etype = event.get("type")
                    if etype == "progress":
                        self._emit(event)
                    elif etype == "loop_limit_reached":
                        self._emit(event)
                        self.stop_event.set()
                    elif etype == "dead":
                        if self.dead_evidence_sent.is_set():
                            self.stop_event.set()
                            return
                        acquired = self.dead_evidence_lock.acquire(blocking=False)
                        if not acquired:
                            self.stop_event.set()
                            return
                        try:
                            if self.dead_evidence_sent.is_set():
                                self.stop_event.set()
                                return
                            self.dead_evidence_sent.set()
                            self._dead_owner = True
                            self._dead_reason = str(event.get("reason") or "content isn't available")
                            self._emit({"type": "dead", "reason": self._dead_reason})
                        finally:
                            self.dead_evidence_lock.release()
                            self.stop_event.set()

                page.expose_binding("__chdsPyEvent", on_js_event)
                try:
                    page.goto(self.target_url, wait_until="domcontentloaded", timeout=35000)
                except Exception:
                    if self.stop_event.is_set():
                        return
                    page.goto(self.target_url, wait_until="commit", timeout=35000)
                if self.stop_event.is_set():
                    return

                page.evaluate(
                    """([mode, maxLoops]) => {
                        window.__CHDS_CONFIG__ = {
                            targetMode: mode,
                            speedMode: 'turbo',
                            initialReports: 0,
                            initialLoops: 0,
                            maxLoops: maxLoops,
                            autoStart: true
                        };
                    }""",
                    [self.target_mode, self.max_loops],
                )
                page.evaluate(FLOW_ENGINE_JS)

                while not self.stop_event.is_set() and not self.dead_evidence_sent.is_set():
                    try:
                        page.wait_for_timeout(250)
                    except Exception:
                        break

                if self._dead_owner and page and not page.is_closed():
                    reason = self._dead_reason or "content isn't available"
                    shot1 = self._take_screenshot(page, "shot_1")
                    if shot1:
                        try:
                            self.tg.send_photo(
                                self.chat_id,
                                shot1,
                                caption=(
                                    f"📸 <b>Evidence Screenshot (1/2)</b>\n"
                                    f"• <b>User:</b> <code>{_escape_html(self.user_name)}</code>\n"
                                    f"• <b>Indicator:</b> <code>{_escape_html(reason)}</code>"
                                ),
                                reply_to_message_id=self.reply_to_message_id,
                                message_thread_id=self.message_thread_id,
                            )
                        finally:
                            try:
                                shot1.unlink(missing_ok=True)
                            except Exception:
                                pass
                    try:
                        if page and not page.is_closed():
                            page.reload(wait_until="domcontentloaded", timeout=25000)
                            page.wait_for_timeout(1200)
                    except Exception:
                        pass
                    shot2 = self._take_screenshot(page, "shot_2")
                    if shot2:
                        try:
                            self.tg.send_photo(
                                self.chat_id,
                                shot2,
                                caption=(
                                    f"📸 <b>Evidence Screenshot (2/2)</b>\n"
                                    f"• <b>User:</b> <code>{_escape_html(self.user_name)}</code>\n"
                                    f"• <b>Target:</b> <code>{_escape_html(self.target_url)}</code>"
                                ),
                                reply_to_message_id=self.reply_to_message_id,
                                message_thread_id=self.message_thread_id,
                            )
                        finally:
                            try:
                                shot2.unlink(missing_ok=True)
                            except Exception:
                                pass
        except Exception as exc:
            self._emit({"type": "log", "message": str(exc), "level": "error"})
        finally:
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass
            self._release_slot()


@dataclass
class UserJob:
    job_id: str
    uid: int
    user_name: str
    chat_id: int
    message_id: int
    target_mode: str
    target_url: str
    max_loops: int
    reply_to_message_id: int | None = None
    message_thread_id: int | None = None
    started_at: float = field(default_factory=time.monotonic)
    status: str = "running"
    loops_done: int = 0
    reports_done: int = 0
    deleted_found: int = 0
    last_flow: str = "Initializing..."
    workers: list[AccountWorker] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    dead_evidence_lock: threading.Lock = field(default_factory=threading.Lock)
    dead_evidence_sent: threading.Event = field(default_factory=threading.Event)
    last_rendered_text: str = ""


class MultiUserBotService:
    def __init__(
        self,
        tg: TelegramBotClient,
        store: AccountStore,
        state: BotStateStore,
        exe_path: str | None,
    ) -> None:
        self.tg = tg
        self.store = store
        self.state = state
        self.exe_path = exe_path
        self.shutdown_event = threading.Event()
        self.browser_semaphore = threading.BoundedSemaphore(MAX_CONCURRENT_BROWSERS)
        self.jobs_lock = threading.Lock()
        self.active_jobs_by_uid: dict[int, UserJob] = {}
        self._job_counter = 0
        self._user_locks_guard = threading.Lock()
        self._user_locks: dict[int, threading.Lock] = {}
        self._msg_executor = ThreadPoolExecutor(max_workers=MAX_MSG_WORKERS, thread_name_prefix="tg-msg")

    def _user_lock(self, uid: int) -> threading.Lock:
        with self._user_locks_guard:
            lock = self._user_locks.get(uid)
            if lock is None:
                lock = threading.Lock()
                self._user_locks[uid] = lock
            return lock

    def is_admin(self, uid: int | None) -> bool:
        return uid is not None and int(uid) == self.tg.admin_uid

    def _notify_admin_approval_request(
        self,
        uid: int,
        display_name: str,
        username: str,
        chat_type: str = "private",
        chat_title: str = "",
        chat_id: int = 0,
    ) -> None:
        if not self.state.claim_approval_notify(uid):
            return
        uname_str = f"@{_escape_html(username)}" if username else "None"
        source_line = (
            f"• <b>Source:</b> <code>{_escape_html(chat_title or 'Group')}</code> (<code>{chat_id}</code>)\n"
            if chat_type != "private"
            else "• <b>Source:</b> <code>Direct Message</code>\n"
        )
        text = (
            "🔔 <b>New User Access Request</b>\n"
            f"• <b>Name:</b> <code>{_escape_html(display_name)}</code>\n"
            f"• <b>Username:</b> <code>{uname_str}</code>\n"
            f"• <b>UID:</b> <code>{uid}</code>\n"
            f"{source_line}"
            f"• <b>Status:</b> <code>Pending Approval</code>\n\n"
            f"Approve: <code>/approve {uid}</code>\n"
            f"Reject: <code>/reject {uid}</code>"
        )
        self.tg.send_message(self.tg.admin_uid, text)

    def _help_text(self, is_admin: bool) -> str:
        cd_mins = max(1, REPORT_COOLDOWN_SECONDS // 60)
        tier = "Administrator (Unlimited Loops, No Cooldown)" if is_admin else f"Approved User (Max {MAX_USER_LOOPS} Loops, {cd_mins}m Cooldown)"
        admin_block = (
            "\n<b>Admin Commands:</b>\n"
            "• <code>/approve &lt;tg_id&gt;</code> — Approve user access\n"
            "• <code>/reject &lt;tg_id&gt;</code> — Reject user access\n"
            "• <code>/addcookie &lt;cookie&gt;</code> — Add FB account cookie\n"
            "• <code>/delcookie &lt;acc_id&gt;</code> — Remove FB account\n"
            "• <code>/cookies</code> — View stored accounts\n"
            "• <code>/login</code> — Verify account sessions (screenshot)"
            if is_admin
            else ""
        )
        return (
            f"🛡️ <b>{APP_TITLE}</b>\n"
            f"• <b>Access Tier:</b> <code>{_escape_html(tier)}</code>\n"
            f"• <b>Chats:</b> <code>DM &amp; Groups (Per-User Approved)</code>\n\n"
            f"<b>Commands:</b>\n"
            f"• <code>/report &lt;profile|page&gt; &lt;url&gt;</code> — Start report process\n"
            f"• <code>/cancel</code> — Cancel your active report process\n"
            f"• <code>/status</code> — Check active process status\n"
            f"• <code>/ranking</code> — Deleted account leaderboard"
            f"{admin_block}"
        )

    def _job_text(self, job: UserJob) -> str:
        elapsed = int(max(0, time.monotonic() - job.started_at))
        mins, secs = divmod(elapsed, 60)
        elapsed_str = f"{mins}m {secs}s" if mins else f"{secs}s"
        loop_cap_str = "Unlimited" if job.max_loops == 0 else str(job.max_loops)
        alive = sum(1 for w in job.workers if w.thread.is_alive())

        title_map = {
            "running": "⚙️ <b>Report Process Running</b>",
            "cancelled": "🛑 <b>Report Process Cancelled</b>",
            "completed": "✅ <b>Report Process Completed (Loop Limit Reached)</b>",
            "deleted": "💀 <b>Target Deleted — Process Closed</b>",
        }
        header = title_map.get(job.status, "ℹ️ <b>Report Process Update</b>")
        lines = [
            header,
            f"• <b>Job ID:</b> <code>{_escape_html(job.job_id)}</code>",
            f"• <b>User:</b> <code>{_escape_html(job.user_name)}</code>",
            f"• <b>Target:</b> <code>{_escape_html(job.target_url)}</code> ({job.target_mode.upper()})",
            f"• <b>Loops:</b> <code>{job.loops_done} / {loop_cap_str}</code>",
            f"• <b>Reports Sent:</b> <code>{job.reports_done}</code>",
            f"• <b>Active Workers:</b> <code>{alive}/{len(job.workers)}</code>",
            f"• <b>Elapsed:</b> <code>{elapsed_str}</code>",
            f"• <b>Activity:</b> <code>{_escape_html(job.last_flow)}</code>",
        ]
        if job.status == "running":
            lines.append("\n<i>If you need to cancel this process, type /cancel.</i>")
        return "\n".join(lines)

    def _push_job_edit(self, job: UserJob, force: bool = False) -> None:
        if not job.message_id:
            return
        txt = self._job_text(job)
        if not force and txt == job.last_rendered_text:
            return
        if self.tg.edit_message(job.chat_id, job.message_id, txt):
            job.last_rendered_text = txt

    def _ranking_text(self) -> str:
        rows = self.state.leaderboard()
        if not rows:
            return "🏆 <b>Deleted Accounts Ranking</b>\nNo recorded deletions yet."
        medals = ["🥇", "🥈", "🥉"]
        lines = ["🏆 <b>Deleted Accounts Leaderboard</b>"]
        for idx, row in enumerate(rows[:15], start=1):
            badge = medals[idx - 1] if idx <= 3 else f"<b>{idx}.</b>"
            name = _escape_html(row.get("name") or f"User {row.get('uid')}")
            deleted = int(row.get("deleted_accounts", 0) or 0)
            reports = int(row.get("reports_sent", 0) or 0)
            lines.append(f"{badge} <b>{name}</b> — <code>{deleted}</code> deleted (<code>{reports}</code> reports)")
        return "\n".join(lines)

    def start_report(
        self,
        uid: int,
        user_name: str,
        chat_id: int,
        target_mode: str,
        raw_url: str,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> None:
        with self._user_lock(uid):
            is_admin = self.is_admin(uid)
            accounts = self.store.snapshot()
            if not accounts:
                self.tg.send_message(
                    chat_id,
                    "⚠️ <b>No FB accounts configured.</b> Ask the administrator to run <code>/addcookie</code>.",
                    reply_to_message_id=reply_to_message_id,
                    message_thread_id=message_thread_id,
                )
                return
            if target_mode not in ("profile", "page"):
                self.tg.send_message(
                    chat_id,
                    "❌ <b>Invalid Format.</b> Use: <code>/report &lt;profile|page&gt; &lt;url&gt;</code>",
                    reply_to_message_id=reply_to_message_id,
                    message_thread_id=message_thread_id,
                )
                return
            try:
                target_url = normalize_target_url(raw_url)
            except Exception as exc:
                self.tg.send_message(
                    chat_id,
                    f"❌ <b>Invalid URL:</b> <code>{_escape_html(exc)}</code>",
                    reply_to_message_id=reply_to_message_id,
                    message_thread_id=message_thread_id,
                )
                return

            with self.jobs_lock:
                existing = self.active_jobs_by_uid.get(uid)
                if existing and existing.status == "running":
                    self.tg.send_message(
                        chat_id,
                        f"⚠️ <b>You already have an active process</b> (<code>{existing.job_id}</code>).\n"
                        f"<i>If you need to cancel this process, type /cancel.</i>",
                        reply_to_message_id=reply_to_message_id,
                        message_thread_id=message_thread_id,
                    )
                    return

            rem_cd = self.state.get_cooldown_remaining(uid, is_admin=is_admin)
            if rem_cd > 0:
                mins, secs = divmod(rem_cd, 60)
                self.tg.send_message(
                    chat_id,
                    f"⏳ <b>Rate Limit Active</b>\nPlease wait <code>{mins}m {secs}s</code> before starting another <code>/report</code>.",
                    reply_to_message_id=reply_to_message_id,
                    message_thread_id=message_thread_id,
                )
                return

            max_loops = 0 if is_admin else MAX_USER_LOOPS
            with self.jobs_lock:
                self._job_counter += 1
                job_id = f"job_{uid}_{self._job_counter}"

            msg_id = (
                self.tg.send_message(
                    chat_id,
                    f"⏳ <b>Initializing job</b> <code>{job_id}</code>...\n<i>If you need to cancel this process, type /cancel.</i>",
                    reply_to_message_id=reply_to_message_id,
                    message_thread_id=message_thread_id,
                )
                or 0
            )

            job = UserJob(
                job_id=job_id,
                uid=uid,
                user_name=user_name,
                chat_id=chat_id,
                message_id=msg_id,
                target_mode=target_mode,
                target_url=target_url,
                max_loops=max_loops,
                reply_to_message_id=reply_to_message_id,
                message_thread_id=message_thread_id,
            )
            with self.jobs_lock:
                self.active_jobs_by_uid[uid] = job

            threading.Thread(target=self._run_job_thread, args=(job, accounts), name=f"job-{job_id}", daemon=True).start()

    def _run_job_thread(self, job: UserJob, accounts: list[CookieAccount]) -> None:
        ui_q: queue.Queue[dict[str, Any]] = queue.Queue()
        workers: list[AccountWorker] = []
        for acc in accounts:
            w = AccountWorker(
                account_id=acc.account_id,
                label=acc.label,
                cookies=list(acc.cookies),
                ui_queue=ui_q,
                tg=self.tg,
                chat_id=job.chat_id,
                user_name=job.user_name,
                target_mode=job.target_mode,
                target_url=job.target_url,
                max_loops=job.max_loops,
                browser_semaphore=self.browser_semaphore,
                executable_path=self.exe_path,
                reply_to_message_id=job.reply_to_message_id,
                message_thread_id=job.message_thread_id,
                dead_evidence_lock=job.dead_evidence_lock,
                dead_evidence_sent=job.dead_evidence_sent,
                mode="attack",
            )
            workers.append(w)
        job.workers = workers

        last_edit = 0.0
        job_dead_recorded = False
        try:
            while not self.shutdown_event.is_set():
                drained = False
                while True:
                    try:
                        ev = ui_q.get_nowait()
                    except queue.Empty:
                        break
                    drained = True
                    etype = ev.get("type")
                    if etype == "progress":
                        flow = str(ev.get("flow") or "")
                        if flow == "LOOP_DONE":
                            job.loops_done += 1
                            self.state.record_loop(job.uid)
                            job.last_flow = f"Loop #{job.loops_done} completed"
                        elif flow and flow != "ENGINE_START":
                            job.reports_done += 1
                            self.state.record_report(job.uid)
                            job.last_flow = f"Sent: {flow}"
                    elif etype == "loop_limit_reached":
                        job.status = "completed"
                        job.last_flow = f"Reached {job.max_loops}-loop limit"
                        job.cancel_event.set()
                    elif etype == "dead":
                        if not job_dead_recorded:
                            job_dead_recorded = True
                            job.deleted_found += 1
                            job.status = "deleted"
                            job.last_flow = f"Deleted ({ev.get('reason', 'unavailable')})"
                            self.state.record_deleted_account(job.uid)
                        job.dead_evidence_sent.set()
                        job.cancel_event.set()
                        for w in workers:
                            w.cancel()
                    elif etype == "log" and ev.get("level") == "error":
                        job.last_flow = f"Error: {str(ev.get('message') or '')[:80]}"

                if drained and job.message_id and (time.monotonic() - last_edit) >= 3.0:
                    last_edit = time.monotonic()
                    self._push_job_edit(job)

                if job.cancel_event.is_set():
                    break
                if all(not w.thread.is_alive() for w in workers):
                    if job.status == "running":
                        job.status = "completed"
                        job.last_flow = "Completed"
                    break
                time.sleep(0.35)

            if job.cancel_event.is_set() and job.status == "running":
                job.status = "cancelled"
                job.last_flow = "Cancelled by user"

            for w in workers:
                w.cancel()
            for w in workers:
                w.thread.join(timeout=35.0)
        finally:
            self.state.mark_report_ended(job.uid)
            self._push_job_edit(job, force=True)
            with self.jobs_lock:
                if self.active_jobs_by_uid.get(job.uid) is job:
                    del self.active_jobs_by_uid[job.uid]

    def cancel_user_job(self, uid: int) -> tuple[bool, str]:
        with self.jobs_lock:
            job = self.active_jobs_by_uid.get(uid)
            if not job or job.status != "running":
                return False, "You have no active report process to cancel."
            job_id = job.job_id
            workers = list(job.workers)
            job.cancel_event.set()

        with self._user_lock(uid):
            with self.jobs_lock:
                cur = self.active_jobs_by_uid.get(uid)
                if cur is job and cur.status == "running":
                    cur.status = "cancelled"
                    cur.last_flow = "Cancelled by user"

        for w in workers:
            w.cancel()
        return True, f"Cancelled job <code>{_escape_html(job_id)}</code>."

    def run_admin_login_check(self, chat_id: int, message_thread_id: int | None = None) -> None:
        accounts = self.store.snapshot()
        if not accounts:
            self.tg.send_message(chat_id, "⚠️ No stored accounts.", message_thread_id=message_thread_id)
            return
        self.tg.send_message(
            chat_id,
            f"🔍 Capturing login screenshots for <b>{len(accounts)}</b> account(s)...",
            message_thread_id=message_thread_id,
        )

        def _worker() -> None:
            ui_q: queue.Queue[dict[str, Any]] = queue.Queue()
            workers = [
                AccountWorker(
                    account_id=acc.account_id,
                    label=acc.label,
                    cookies=list(acc.cookies),
                    ui_queue=ui_q,
                    tg=self.tg,
                    chat_id=chat_id,
                    user_name="Admin",
                    target_mode="page",
                    target_url=FACEBOOK_HOME_URL,
                    max_loops=1,
                    browser_semaphore=self.browser_semaphore,
                    executable_path=self.exe_path,
                    message_thread_id=message_thread_id,
                    mode="login",
                )
                for acc in accounts
            ]
            for w in workers:
                w.thread.join(timeout=60.0)
            results: dict[str, tuple[bool, str]] = {}
            while True:
                try:
                    ev = ui_q.get_nowait()
                    if ev.get("type") == "login_result":
                        results[str(ev.get("account_id"))] = (
                            bool(ev.get("logged_in")),
                            str(ev.get("reason") or ("Logged In" if ev.get("logged_in") else "Not Logged In")),
                        )
                except queue.Empty:
                    break
            for acc in accounts:
                ok, reason = results.get(acc.account_id, (False, "Timeout / No Response"))
                new_status = "Logged In" if ok else f"Expired/Invalid ({reason})"
                self.store.update_status(acc.account_id, new_status)

        threading.Thread(target=_worker, name="admin-login", daemon=True).start()

    def _apply_user_auth_command(
        self,
        admin_chat_id: int,
        raw_arg: str,
        status: str,
        message_thread_id: int | None = None,
    ) -> None:
        arg = raw_arg.strip().lstrip("@")
        if not arg.isdigit():
            cmd_name = "/approve" if status == "approved" else "/reject"
            self.tg.send_message(
                admin_chat_id,
                f"❌ Usage: <code>{cmd_name} &lt;tg_id&gt;</code>",
                message_thread_id=message_thread_id,
            )
            return
        target_uid = int(arg)
        entry = self.state.set_user_status(target_uid, status)
        target_name = str(entry.get("name") or f"User {target_uid}")

        if status == "approved":
            self.tg.send_message(
                admin_chat_id,
                f"✅ <b>Approved</b> <code>{_escape_html(target_name)}</code> (<code>{target_uid}</code>).",
                message_thread_id=message_thread_id,
            )
            self.tg.send_message(
                target_uid,
                f"✅ <b>Access Approved!</b>\nYou can now use <code>{APP_TITLE}</code> in DM and approved groups.\nType /start to view commands.",
            )
        else:
            self.tg.send_message(
                admin_chat_id,
                f"❌ <b>Rejected</b> <code>{_escape_html(target_name)}</code> (<code>{target_uid}</code>).",
                message_thread_id=message_thread_id,
            )
            self.tg.send_message(
                target_uid,
                "❌ <b>Access Rejected.</b>\nYour request to use this bot was declined by the administrator.",
            )

    def _parse_command(self, text: str) -> tuple[str, list[str]]:
        if not text:
            return "", []
        parts = text.split(None, 2)
        raw_cmd = parts[0].lower()
        if "@" in raw_cmd:
            cmd_part, target_bot = raw_cmd.split("@", 1)
            if self.tg.bot_username and target_bot.strip() != self.tg.bot_username:
                return "", parts
            cmd = cmd_part
        else:
            cmd = raw_cmd
        return cmd, parts

    def handle_message(self, msg: dict[str, Any]) -> None:
        user = msg.get("from") or {}
        if user.get("is_bot"):
            return
        uid_raw = user.get("id")
        if uid_raw is None:
            return
        uid = int(uid_raw)
        chat = msg.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is None:
            return
        chat_key = int(chat_id)
        chat_type = str(chat.get("type") or "private").lower()
        chat_title = str(chat.get("title") or "").strip()
        is_group = chat_type in ("group", "supergroup")
        msg_id = int(msg.get("message_id") or 0) or None
        thread_id = int(msg.get("message_thread_id") or 0) or None

        first = str(user.get("first_name") or "").strip()
        last = str(user.get("last_name") or "").strip()
        username = str(user.get("username") or "").strip()
        display_name = f"{first} {last}".strip() or (f"@{username}" if username else f"User {uid}")
        text = str(msg.get("text") or "").strip()
        cmd, parts = self._parse_command(text)

        if is_group and not cmd:
            return

        entry, created = self.state.ensure_user(uid, display_name, username=username, default_status="pending")
        status = str(entry.get("status") or "pending")
        is_admin = self.is_admin(uid)

        if not is_admin and status != "approved":
            if status == "rejected":
                if not is_group or cmd in ("/start", "/report", "/cancel", "/status"):
                    self.tg.send_message(
                        chat_key,
                        "⛔ <b>Access Rejected.</b> You are not allowed to use this bot.",
                        reply_to_message_id=msg_id,
                        message_thread_id=thread_id,
                    )
                return
            if created or cmd in ("/start", "/report"):
                self._notify_admin_approval_request(uid, display_name, username, chat_type, chat_title, chat_key)
            if not is_group or cmd in ("/start", "/report", "/cancel", "/status"):
                self.tg.send_message(
                    chat_key,
                    f"⏳ <b>Pending Admin Approval</b>\n<code>{_escape_html(display_name)}</code> (<code>{uid}</code>) is not approved yet.",
                    reply_to_message_id=msg_id,
                    message_thread_id=thread_id,
                )
            return

        if not text or not cmd:
            return

        if cmd == "/start":
            self.tg.send_message(
                chat_key,
                self._help_text(is_admin),
                reply_to_message_id=msg_id,
                message_thread_id=thread_id,
            )
            return

        if cmd == "/ranking":
            self.tg.send_message(
                chat_key,
                self._ranking_text(),
                reply_to_message_id=msg_id,
                message_thread_id=thread_id,
            )
            return

        if cmd == "/cancel":
            ok, info = self.cancel_user_job(uid)
            self.tg.send_message(
                chat_key,
                f"{'🛑' if ok else 'ℹ️'} {info}",
                reply_to_message_id=msg_id,
                message_thread_id=thread_id,
            )
            return

        if cmd == "/status":
            with self.jobs_lock:
                job = self.active_jobs_by_uid.get(uid)
            if job:
                self.tg.send_message(
                    chat_key,
                    self._job_text(job),
                    reply_to_message_id=msg_id,
                    message_thread_id=thread_id,
                )
            else:
                self.tg.send_message(
                    chat_key,
                    "ℹ️ You have no active report process.",
                    reply_to_message_id=msg_id,
                    message_thread_id=thread_id,
                )
            return

        if cmd == "/report":
            if len(parts) < 3:
                self.tg.send_message(
                    chat_key,
                    "❌ Usage: <code>/report &lt;profile|page&gt; &lt;url&gt;</code>",
                    reply_to_message_id=msg_id,
                    message_thread_id=thread_id,
                )
                return
            self.start_report(
                uid=uid,
                user_name=display_name,
                chat_id=chat_key,
                target_mode=parts[1].strip().lower(),
                raw_url=parts[2].strip(),
                reply_to_message_id=msg_id,
                message_thread_id=thread_id,
            )
            return

        if cmd in ("/approve", "/reject", "/login", "/addcookie", "/delcookie", "/cookies"):
            if not is_admin:
                self.tg.send_message(
                    chat_key,
                    "⛔ <b>Admin Only.</b> This command is restricted to the administrator.",
                    reply_to_message_id=msg_id,
                    message_thread_id=thread_id,
                )
                return

            if cmd == "/approve":
                arg = parts[1] if len(parts) > 1 else ""
                self._apply_user_auth_command(chat_key, arg, "approved", message_thread_id=thread_id)
                return

            if cmd == "/reject":
                arg = parts[1] if len(parts) > 1 else ""
                self._apply_user_auth_command(chat_key, arg, "rejected", message_thread_id=thread_id)
                return

            if cmd == "/cookies":
                accs = self.store.snapshot()
                if not accs:
                    self.tg.send_message(chat_key, "🍪 No stored accounts.", message_thread_id=thread_id)
                    return
                lines = ["🍪 <b>Stored Accounts</b>"]
                for a in accs:
                    lines.append(f"• <code>{a.account_id}</code> — <b>{_escape_html(a.label)}</b> (<code>{_escape_html(a.status)}</code>)")
                self.tg.send_message(chat_key, "\n".join(lines), message_thread_id=thread_id)
                return

            if cmd == "/addcookie":
                raw_cookie = text[len(parts[0]):].strip()
                if not raw_cookie:
                    self.tg.send_message(
                        chat_key,
                        "❌ Usage: <code>/addcookie &lt;json or c_user=...; xs=...;&gt;</code>",
                        message_thread_id=thread_id,
                    )
                    return
                try:
                    acc = self.store.add_cookie(raw_cookie)
                    self.tg.send_message(
                        chat_key,
                        f"✅ <b>Cookie Saved</b>\n• <b>ID:</b> <code>{acc.account_id}</code>\n• <b>Label:</b> <code>{_escape_html(acc.label)}</code>",
                        message_thread_id=thread_id,
                    )
                except Exception as exc:
                    self.tg.send_message(
                        chat_key,
                        f"❌ <b>Error:</b> <code>{_escape_html(exc)}</code>",
                        message_thread_id=thread_id,
                    )
                return

            if cmd == "/delcookie":
                acc_id = parts[1].strip() if len(parts) > 1 else ""
                if not acc_id:
                    self.tg.send_message(chat_key, "❌ Usage: <code>/delcookie &lt;acc_id&gt;</code>", message_thread_id=thread_id)
                    return
                removed = self.store.remove(acc_id)
                self.tg.send_message(
                    chat_key,
                    f"🗑️ <b>{'Removed' if removed else 'Not found'}:</b> <code>{_escape_html(acc_id)}</code>",
                    message_thread_id=thread_id,
                )
                return

            if cmd == "/login":
                self.run_admin_login_check(chat_key, message_thread_id=thread_id)
                return

        if not is_group:
            self.tg.send_message(chat_key, self._help_text(is_admin), reply_to_message_id=msg_id)

    def poll_forever(self) -> None:
        if not self.tg.enabled():
            _log_line("Missing TG_BOT_TOKEN or TG_ADMIN_UID.", "error")
            return
        self.tg.delete_webhook()
        self.tg.fetch_me()
        self.tg.set_commands()
        offset: int | None = None
        backoff = 1.0
        _log_line(f"{APP_TITLE} online | Admin: {self.tg.admin_uid} | Max browsers: {MAX_CONCURRENT_BROWSERS}", "ok")
        self.tg.send_message(self.tg.admin_uid, self._help_text(True))

        try:
            while not self.shutdown_event.is_set():
                updates, timed_out = self.tg.get_updates(offset=offset, timeout=20)
                if timed_out:
                    time.sleep(min(backoff, 5.0))
                    backoff = min(backoff * 1.5, 5.0)
                    continue
                backoff = 1.0
                for upd in updates:
                    uid = upd.get("update_id")
                    if isinstance(uid, int):
                        offset = uid + 1
                    if "message" in upd and isinstance(upd["message"], dict):
                        try:
                            self._msg_executor.submit(self.handle_message, upd["message"])
                        except RuntimeError:
                            break
        finally:
            self._msg_executor.shutdown(wait=False, cancel_futures=True)


def main() -> int:
    if not TG_BOT_TOKEN:
        print("Error: TG_BOT_TOKEN is empty.", file=sys.stderr)
        return 1
    store = AccountStore(COOKIES_STORE_PATH)
    state = BotStateStore(STATE_STORE_PATH)
    tg = TelegramBotClient(TG_BOT_TOKEN, TG_ADMIN_UID)
    exe_path = find_browser_executable()
    service = MultiUserBotService(tg=tg, store=store, state=state, exe_path=exe_path)

    def _on_signal(_signum: int, _frame: Any) -> None:
        service.shutdown_event.set()
        with service.jobs_lock:
            uids = list(service.active_jobs_by_uid.keys())
        for uid in uids:
            service.cancel_user_job(uid)

    prev_int = signal.signal(signal.SIGINT, _on_signal)
    prev_term = signal.signal(signal.SIGTERM, _on_signal)
    try:
        service.poll_forever()
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
