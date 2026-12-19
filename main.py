#!/usr/bin/env python3
"""
FBMASSREPORTV3 — Flask API wrapper (single file).

Cookies: cookies.json (env COOKIES_FILE) — flat cookie array, or account objects.

Run:
    pip install flask playwright && playwright install chromium
    python app.py
"""
from __future__ import annotations

import atexit
import json
import os
import queue
import shutil
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from flask import Flask, jsonify, request, send_from_directory
from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

BASE_DIR = Path(__file__).resolve().parent
COOKIES_FILE = Path(os.environ.get("COOKIES_FILE", BASE_DIR / "cookies.json")).expanduser()
SCREENSHOTS_DIR = Path(os.environ.get("SCREENSHOTS_DIR", BASE_DIR / "dead_screenshots"))

FACEBOOK_HOME_URL = "https://www.facebook.com/"
APP_TITLE = "FBMASSREPORTV3 API"
APP_DEVELOPER = "Developed By CHDS Nico Adajar"

API_TOKEN = os.environ.get("API_TOKEN", "").strip()
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8000"))

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_ADMIN_UID = int(os.environ.get("TG_ADMIN_UID", "0"))

LOG_BUFFER: deque[dict[str, Any]] = deque(maxlen=3000)
_log_seq = 0
_log_lock = threading.Lock()


# ══════════════════════════ FLOW ENGINE (JS) ══════════════════════════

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
    autoStart: true
  };
  const HIGHLIGHT_CLICKS = false;
  const IS_MOBILE = /iPhone|iPad|iPod|Android/i.test(navigator.userAgent);
  const ORIGINAL_TITLE = document.title || 'Facebook';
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
    },
    balanced: {
      poll: IS_MOBILE ? 130 : 100,
      domDebounce: 45,
      afterMenu: IS_MOBILE ? 220 : 160,
      afterStep: IS_MOBILE ? 200 : 150,
      afterAction: IS_MOBILE ? 300 : 220,
      afterDone: IS_MOBILE ? 180 : 140,
      afterInput: IS_MOBILE ? 500 : 380,
      betweenReports: IS_MOBILE ? 400 : 300,
      betweenLoops: IS_MOBILE ? 1000 : 800,
      scrollInterval: IS_MOBILE ? 280 : 220,
      scrollStep: 320,
      metaConfirmWait: IS_MOBILE ? 600 : 480,
      metaRetypeDelay: 2200,
      stepTimeout: IS_MOBILE ? 20000 : 16000,
      optionalConfirmTicks: 2
    }
  };

  let currentSpeedMode = cfg.speedMode === 'balanced' ? 'balanced' : 'turbo';
  const getSpeed = () => SPEED_PRESETS[currentSpeedMode] || SPEED_PRESETS.turbo;

  const emitEvent = (payload) => {
    try {
      if (typeof window.__chdsPyEvent === 'function') {
        window.__chdsPyEvent(payload);
      }
    } catch {}
  };

  const logMsg = (text, level = 'info') => {
    emitEvent({ type: 'log', message: text, level });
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
    'Facebook Page name or URL',
    'Search for a Page',
    'Search by name or URL',
    'Type a name',
    'Facebookページ名またはURL',
    'Facebook पृष्ठको नाम वा URL',
    'Facebook पेज का नाम या URL'
  ]);

  const IGNORED_OPTION_TEXTS = new Set([
    'close', 'clear', 'remove', 'back', 'cancel', 'next', 'submit', 'done',
    'search', 'loading', 'no results', 'no results found'
  ]);

  const CLOSE_LABELS_SET = toNormalizedSet([
    'Close', '閉じる', 'बन्द गर्नुहोस्', 'बंद करें'
  ]);

  const KEYWORDS = {
    menu: [
      'Profile settings see more options', 'See options', 'More',
      'プロフィール設定のその他のオプションを見る', 'その他のオプション',
      'その他のアクション', 'プロフィール設定のその他のオプション',
      "प्रोफ़ाइल सेटिंग पर ले जाने वाला 'और विकल्प देखें' बटन"
    ],
    reportPage: ['Report Page', 'プロフィールを報告', 'प्रोफाइल रिपोर्ट गर्नुहोस्', 'प्रोफ़ाइल की रिपोर्ट करें'],
    reportProfile: ['Report profile', 'プロフィールを報告', 'प्रोफाइल रिपोर्ट गर्नुहोस्', 'प्रोफ़ाइल की रिपोर्ट करें'],
    somethingAboutPage: ['Something about this Page', 'このプロフィールに関すること', 'यो प्रोफाइलका बारेमा केही कुरा', 'इस प्रोफ़ाइल के बारे में कुछ जानकारी'],
    somethingAboutProfile: ['Something about this profile', 'このプロフィールに関すること', 'यो प्रोफाइलका बारेमा केही कुरा', 'इस प्रोफ़ाइल के बारे में कुछ जानकारी'],
    fakePage: ['Fake Page', '偽プロフィール', 'नक्कली प्रोफ़ाइल', 'फ़र्ज़ी प्रोफ़ाइल'],
    fakeProfile: ['Fake profile', '偽プロフィール', 'नक्कली प्रोफ़ाइल', 'फ़र्ज़ी प्रोफ़ाइल'],
    notRealPerson: ["They're not a real person", 'Not a real person', '実在しない人物である', 'उहाँ वास्तविक व्यक्ति होइन', 'ये कोई असली व्यक्ति नहीं है'],
    me: ['Me', '自分', 'म', 'मैं'],
    celebrity: ['A celebrity or public figure', 'Celebrity or public figure', 'A celebrity', '有名人・著名人', 'सेलिब्रेटी वा प्रसिद्ध व्यक्ति', 'सेलिब्रिटी या सार्वजनिक हस्ती'],
    under18: ['Problem involving someone under 18', '18歳未満の人物が関わる問題', '18 वर्षभन्दा कम उमेरको कोही संलग्न भएको समस्या', 'यह 18 साल से कम उम्र के किसी व्यक्ति की समस्या से संबंधित है'],
    physicalAbuse: ['Physical abuse', '身体的虐待', 'शारीरिक दुर्व्यवहार', 'यह शारीरिक दुर्व्यवहार से संबंधित है'],
    bullyingOrHarassment: ['Bullying or harassment', 'いじめまたは嫌がらせ', 'बुलिङ वा उत्पीडन', 'बुलिंग या उत्पीड़न'],
    violent: ['Violent, hateful or disturbing content', '暴力的、不快、または悪意があるコンテンツ', 'हिंसात्मक, घृणापूर्ण वा बाधा पुर्‍याउने सामग्री', 'इसमें हिंसक, नफ़रत फैलाने वाला या असहज करने वाला कंटेंट है'],
    credibleThreat: ['Credible threat to safety', 'Credible threat', '信頼できる脅威', '脅迫', '暴力の脅威', '安全性への脅威', 'सुरक्षामा प्रमाणिक खतरा', 'यह सुरक्षा के लिए गंभीर खतरा है'],
    terrorism: ['Seems like terrorism', 'Terrorism', 'テロリズムだと思われる', 'आतङ्कवाद जस्तो देखिन्छ', 'यह आतंकवाद जैसा लग रहा है'],
    scamFraud: ['Scam, fraud or false information', '詐欺または虚偽の情報', 'स्क्याम, ठगी वा झुटो जानकारी', 'यह स्कैम, धोखाधड़ी या गलत जानकारी है'],
    fraudOrScam: ['Fraud or scam', '詐欺行為', 'ठगी वा स्क्याम', 'धोखाधड़ी या स्कैम'],
    falseInfo: ['Sharing false information'],
    spam: ['Spam', 'スパム', 'स्प्याम', 'स्पैम'],
    somethingElse: ['Something else', 'अरू केही', 'कोई और समस्या है', 'その他', 'その他の問題', 'その他の理由'],
    restrictedItems: ['Selling or promoting restricted items', 'Sale of regulated goods'],
    drugs: ['Drugs'],
    addictiveDrugs: ['Highly addictive drugs like cocaine, heroin or fentanyl', 'Highly addictive drugs, like cocaine, heroin or fentanyl', 'Highly addictive drugs'],
    weapons: ['Weapons'],
    alcohol: ['Alcohol'],
    tobacco: ['Tobacco'],
    gambling: ['Gambling'],
    animals: ['Animals'],
    nudeThreatUnder18: ['Threatening to share my nude images'],
    sexualExploitationUnder18: ['Seems like sexual exploitation'],
    adultContent: ['Adult content', '成人向けコンテンツ', 'वयस्क सामग्री', 'इसमें अश्लील कंटेंट है'],
    adultProstitution: ['Seems like prostitution', '売春だと思われる', 'वेश्यावृत्ति जस्तो देखिन्छ', 'यह कंटेंट वेश्यावृत्ति जैसा लग रहा है'],
    submit: ['Submit', 'Send', '送信', 'पेस गर्नुहोस्', 'सबमिट करें'],
    next: ['Next', '次へ', 'अर्को', 'आगे बढ़ें'],
    done: ['Done', '完了', 'सम्पन्न भयो', 'ओके']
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

  let antiSleepAudio = null;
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
    for (let i = 0; i < raw.length; i++) {
      if (isElementVisible(raw[i])) visible.push(raw[i]);
    }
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
    for (let i = 0; i < nodes.length; i++) {
      if (isElementVisible(nodes[i])) return true;
    }
    return false;
  }

  function isContainerLoadingOrBlank(container) {
    if (!container || !isElementVisible(container)) return true;
    if (hasVisibleLoaderIn(container)) return true;
    return (container.textContent || '').trim().length < 2;
  }

  function isScopeLoadingOrBlank(scopeType) {
    if (scopeType === 'document') {
      return !document.body || (document.body.textContent || '').trim().length < 2;
    }
    const scopes = getActiveScopes(scopeType);
    if (!scopes.length) return true;
    for (let i = 0; i < scopes.length; i++) {
      if (!isContainerLoadingOrBlank(scopes[i])) return false;
    }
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
        if (finalTarget && isElementVisible(finalTarget) && !isElementDisabled(finalTarget)) {
          fallbackMatches.push(finalTarget);
        }
      }
    }

    if (interactiveMatches.length > 0) {
      const unique = [...new Set(interactiveMatches)];
      return unique[unique.length - 1];
    }

    if (actionOnly) {
      const labeledButtons = root.querySelectorAll('button[aria-label], [role="button"][aria-label]');
      for (let i = 0; i < labeledButtons.length; i++) {
        const btn = labeledButtons[i];
        const aria = normalizeText(btn.getAttribute('aria-label') || '');
        if (!aria || !normalizedSet.has(aria) || !isElementVisible(btn) || isElementDisabled(btn)) continue;
        if (btn.getBoundingClientRect().height > 120) continue;
        const finalTarget = resolveClickableTarget(btn, root);
        if (finalTarget && isElementVisible(finalTarget) && !isElementDisabled(finalTarget)) return finalTarget;
      }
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
        if ((PAGE_INPUT_LABELS_SET.has(ariaLabel) || PAGE_INPUT_LABELS_SET.has(placeholder)) && isElementVisible(input) && !isElementDisabled(input)) {
          return input;
        }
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
    try {
      inputEl.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: true, data: value, inputType: 'insertText' }));
    } catch {
      inputEl.dispatchEvent(new Event('input', { bubbles: true }));
    }
    inputEl.dispatchEvent(new Event('change', { bubbles: true }));
    inputEl.dispatchEvent(new KeyboardEvent('keyup', { key: 'a', bubbles: true }));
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
      const avatarRows = [];
      for (const img of container.querySelectorAll('img, svg image')) {
        if (!isElementVisible(img)) continue;
        const row = img.closest('[role="option"], [role="button"], li, a, button, [tabindex]') || img.parentElement?.parentElement;
        if (row && container.contains(row)) avatarRows.push(row);
      }
      const matchedAvatar = pickFirstOrderedCandidate(avatarRows, inputEl, container);
      if (matchedAvatar) return matchedAvatar;
    }
    const dialogs = getVisibleContainersOrdered('[role="dialog"]');
    const inputRect = inputEl && isElementVisible(inputEl) ? inputEl.getBoundingClientRect() : null;
    for (const dialog of dialogs) {
      const rows = dialog.querySelectorAll('[role="option"], [role="button"], li, a, [tabindex="0"]');
      const belowCandidates = [];
      for (let i = 0; i < rows.length; i++) {
        const row = rows[i];
        if (!isValidTypeaheadCandidate(row, inputEl)) continue;
        const rect = row.getBoundingClientRect();
        if (inputRect && rect.top < inputRect.bottom - 10) continue;
        if (rect.width < 120) continue;
        const txt = normalizeText(row.textContent || '');
        if (!row.querySelector('img, svg image') && !txt.includes('meta')) continue;
        belowCandidates.push(row);
      }
      const matchedDialogRow = pickFirstOrderedCandidate(belowCandidates, inputEl, dialog);
      if (matchedDialogRow) return matchedDialogRow;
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
        if (!isSessionAlive(activeSession)) return false;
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
        if (await waitForTypeaheadConfirmation(inputEl, optionEl, speed.metaConfirmWait, activeSession)) {
          await sleep(speed.afterStep, activeSession);
          return true;
        }
        if (!isSessionAlive(activeSession)) return false;

        const innerTarget = optionEl.querySelector('[role="button"], a, span, img');
        if (innerTarget && innerTarget !== optionEl && isElementVisible(innerTarget)) {
          simulateClick(innerTarget, false, false);
          if (await waitForTypeaheadConfirmation(inputEl, optionEl, speed.metaConfirmWait, activeSession)) {
            await sleep(speed.afterStep, activeSession);
            return true;
          }
          if (!isSessionAlive(activeSession)) return false;
        }

        if (clickAttempts >= 2 && inputEl && isElementVisible(inputEl)) {
          inputEl.focus();
          inputEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', code: 'ArrowDown', keyCode: 40, which: 40, bubbles: true, cancelable: true }));
          await sleep(90, activeSession);
          inputEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }));
          if (await waitForTypeaheadConfirmation(inputEl, optionEl, speed.metaConfirmWait, activeSession)) {
            await sleep(speed.afterStep, activeSession);
            return true;
          }
          if (!isSessionAlive(activeSession)) return false;
        }
      } else {
        if (isTypeaheadSelectionConfirmed(inputEl, null) && (!inputEl || Date.now() - startTs >= 700)) return true;
        if (Date.now() - lastRetypeTs >= speed.metaRetypeDelay && inputEl && isElementVisible(inputEl)) {
          const nextVal = toggleSlash ? `${baseUrl}/` : baseUrl;
          toggleSlash = !toggleSlash;
          setReactInputValue(inputEl, nextVal);
          lastRetypeTs = Date.now();
          await sleep(speed.afterInput, activeSession);
          continue;
        }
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
    stopAntiSleep();
    logMsg(`Target unavailable (${reason || 'unavailable'}). Capturing evidence & stopping.`, 'dead');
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
      domObserver.observe(document.body, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ['aria-disabled', 'disabled', 'aria-busy', 'style', 'class']
      });
    }
  }

  function createSilentAudio() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return { play: () => Promise.resolve(), pause: () => {}, close: () => {} };
      const ctx = new AudioCtx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      gain.gain.value = 0.0001;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      return {
        play: () => ctx.resume().catch(() => {}),
        pause: () => ctx.suspend().catch(() => {}),
        close: () => { try { osc.stop(); ctx.close().catch(() => {}); } catch {} }
      };
    } catch {
      return { play: () => Promise.resolve(), pause: () => {}, close: () => {} };
    }
  }

  function startAntiSleep() {
    if (!antiSleepAudio) antiSleepAudio = createSilentAudio();
    antiSleepAudio.play();
  }

  function stopAntiSleep() {
    if (antiSleepAudio) antiSleepAudio.pause();
    document.title = ORIGINAL_TITLE;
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
      else document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true, cancelable: true }));
      const deadline = Date.now() + 900;
      while (Date.now() < deadline && isSessionAlive(activeSession)) {
        if (!getTopmostVisibleContainer('[role="dialog"]')) return;
        await waitNextTick(60, activeSession);
      }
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
        nextVisibleStreak = 0;
        atBottomStreak = 0;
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
        } else {
          nextVisibleStreak = 0;
        }
      }

      if (step.scrollable && Date.now() - loadedSince >= 140) {
        const now = Date.now();
        if (now - lastScrollTime >= speed.scrollInterval) {
          lastScrollTime = now;
          if (!scrollActiveDialog(speed.scrollStep)) {
            atBottomStreak++;
            if (atBottomStreak >= 2) { resetActiveDialogScroll(); atBottomStreak = 0; }
          } else {
            atBottomStreak = 0;
          }
          continue;
        }
      }
      await waitNextTick(speed.poll, activeSession);
    }
    return null;
  }

  async function waitForPostClickTransition(step, nextStep, clickedEl, activeSession) {
    const speed = getSpeed();
    if (step.special === 'menu') {
      await sleep(speed.afterMenu, activeSession);
      const deadline = Date.now() + 3500;
      while (Date.now() < deadline && isSessionAlive(activeSession) && !checkAndHandleDie()) {
        if (nextStep && locateStepElement(nextStep)) return;
        if (!isScopeLoadingOrBlank('dropdown')) return;
        await waitNextTick(speed.poll, activeSession);
      }
      return;
    }
    if (step.done) {
      await sleep(speed.afterDone, activeSession);
      const deadline = Date.now() + 4000;
      while (Date.now() < deadline && isSessionAlive(activeSession) && !checkAndHandleDie()) {
        if (!getTopmostVisibleContainer('[role="dialog"]')) return;
        await waitNextTick(speed.poll, activeSession);
      }
      return;
    }
    if (step.action) {
      await sleep(speed.afterAction, activeSession);
      const stepSet = step.keywordSet || toNormalizedSet(step.keywords);
      const deadline = Date.now() + 2600;
      while (Date.now() < deadline && isSessionAlive(activeSession) && !checkAndHandleDie()) {
        const stillSameButton = clickedEl && clickedEl.isConnected && isElementVisible(clickedEl) && stepSet.has(normalizeText(clickedEl.textContent || ''));
        const activeDialog = getTopmostVisibleContainer('[role="dialog"]');
        const dialogBusy = activeDialog ? hasVisibleLoaderIn(activeDialog) : false;
        if (!stillSameButton && !dialogBusy) return;
        if (nextStep && !nextStep.special && !stillSameButton && locateStepElement(nextStep)) return;
        await waitNextTick(speed.poll, activeSession);
      }
      return;
    }
    await sleep(speed.afterStep, activeSession);
    const deadline = Date.now() + 2500;
    while (Date.now() < deadline && isSessionAlive(activeSession) && !checkAndHandleDie()) {
      const activeDialog = getTopmostVisibleContainer('[role="dialog"]');
      const dialogBusy = activeDialog ? hasVisibleLoaderIn(activeDialog) : false;
      if (!dialogBusy) {
        if (!clickedEl || !clickedEl.isConnected || !isElementVisible(clickedEl)) return;
        if (nextStep && locateStepElement(nextStep)) return;
        if (Date.now() - (deadline - 2500) >= 220) return;
      }
      await waitNextTick(speed.poll, activeSession);
    }
  }

  async function runReportFlow(flow, activeSession) {
    for (let i = 0; i < flow.steps.length; i++) {
      if (!isSessionAlive(activeSession) || checkAndHandleDie()) return false;
      const step = flow.steps[i];
      const nextStep = i + 1 < flow.steps.length ? flow.steps[i + 1] : null;

      if (step.special === 'input') {
        const ok = await runInputStep(step, activeSession);
        if (ok === 'timeout') { await closeStuckDialogs(activeSession); return false; }
        if (!ok || !isSessionAlive(activeSession) || checkAndHandleDie()) return false;
        continue;
      }
      if (step.special === 'meta') {
        const ok = await runMetaSelectStep(step, activeSession);
        if (ok === 'timeout') { await closeStuckDialogs(activeSession); return false; }
        if (!ok || !isSessionAlive(activeSession) || checkAndHandleDie()) return false;
        continue;
      }

      let clicked = false;
      while (!clicked && isSessionAlive(activeSession)) {
        if (checkAndHandleDie()) return false;
        const result = await waitForStepTarget(step, nextStep, activeSession);
        if (!result || !isSessionAlive(activeSession) || checkAndHandleDie()) return false;
        if (result.timedOut) {
          logMsg(`Skip "${flow.name}" (missing: ${step.name})`, 'warn');
          await closeStuckDialogs(activeSession);
          return false;
        }
        if (result.proceedToNext) { clicked = true; break; }
        clicked = simulateClick(result.element);
        if (clicked) await waitForPostClickTransition(step, nextStep, result.element, activeSession);
        else await waitNextTick(getSpeed().poll, activeSession);
      }
      if (!isSessionAlive(activeSession) || checkAndHandleDie()) return false;
    }

    if (!isSessionAlive(activeSession) || checkAndHandleDie()) return false;
    totalReports += 1;
    emitEvent({ type: 'progress', reports: totalReports, loops: loopCount, flow: flow.name });
    return true;
  }

  async function startEngine(selectedMode, speedMode) {
    if (isRunning) return;
    currentSpeedMode = speedMode === 'balanced' ? 'balanced' : 'turbo';
    sessionToken++;
    const activeSession = sessionToken;
    totalReports = Math.max(totalReports, Number(window.__CHDS_CONFIG__?.initialReports) || 0);
    loopCount = Math.max(loopCount, Number(window.__CHDS_CONFIG__?.initialLoops) || 0);
    isStopped = false;
    dieTriggered = false;
    isRunning = true;

    startAntiSleep();
    startObservers();
    if (dieTriggered) return;

    const flows = buildFlowsForMode(selectedMode === 'profile' ? 'profile' : 'page');
    logMsg(`Engine started (${selectedMode.toUpperCase()} | ${currentSpeedMode.toUpperCase()} | ${flows.length} flows)`, 'info');
    emitEvent({ type: 'progress', reports: totalReports, loops: loopCount, flow: 'ENGINE_START' });

    while (isSessionAlive(activeSession)) {
      for (let idx = 0; idx < flows.length; idx++) {
        if (!isSessionAlive(activeSession) || checkAndHandleDie()) break;
        await runReportFlow(flows[idx], activeSession);
        if (isSessionAlive(activeSession)) await sleep(getSpeed().betweenReports, activeSession);
      }
      if (isSessionAlive(activeSession)) {
        loopCount += 1;
        emitEvent({ type: 'progress', reports: totalReports, loops: loopCount, flow: 'LOOP_DONE' });
        await sleep(getSpeed().betweenLoops, activeSession);
      }
    }

    stopObservers();
    if (!dieTriggered) {
      isRunning = false;
      stopAntiSleep();
      emitEvent({ type: 'stopped', reports: totalReports, loops: loopCount });
    }
  }

  window.__chdsStartEngine = startEngine;

  window.__chdsGetStats = () => ({
    reports: Math.max(0, Number(totalReports) || 0),
    loops: Math.max(0, Number(loopCount) || 0)
  });

  window.__chdsAutoReportCleanup = () => {
    emitEvent({
      type: 'stats_sync',
      reports: Math.max(0, Number(totalReports) || 0),
      loops: Math.max(0, Number(loopCount) || 0)
    });
    isStopped = true;
    isRunning = false;
    dieTriggered = false;
    sessionToken++;
    wakeAllWaiters();
    stopObservers();
    stopAntiSleep();
    if (antiSleepAudio && typeof antiSleepAudio.close === 'function') antiSleepAudio.close();
  };

  if (cfg.autoStart) {
    startEngine(cfg.targetMode || 'page', cfg.speedMode || 'turbo');
  }
})();
"""


# ══════════════════════════ logging ══════════════════════════

def _log_line(msg: str, level: str = "info", label: str | None = None) -> None:
    global _log_seq
    ts = time.strftime("%H:%M:%S")
    with _log_lock:
        _log_seq += 1
        seq = _log_seq
        LOG_BUFFER.append({"seq": seq, "ts": ts, "level": level.lower(), "label": label, "message": msg})
    prefix = f"[{label}] " if label else ""
    print(f"[{ts}] [{level.upper():<7}] {prefix}{msg}", flush=True)


class TelegramNotifier:
    def __init__(self, token: str, chat_id: int) -> None:
        self.token = token.strip()
        self.chat_id = int(chat_id)
        self.base_url = f"https://api.telegram.org/bot{self.token}" if self.token else ""
        self._lock = threading.Lock()

    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def send_message(self, text: str, parse_mode: str = "HTML") -> None:
        if not self.enabled():
            return
        payload = json.dumps({
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/sendMessage",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self._lock:
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    resp.read()
            except Exception as exc:
                _log_line(f"Telegram sendMessage failed: {exc}", "warn")

    def send_photo(self, photo_path: Path, caption: str = "") -> None:
        if not self.enabled() or not photo_path.exists():
            return
        boundary = f"----ChdsBoundary{int(time.time() * 1000)}"
        parts: list[bytes] = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{self.chat_id}\r\n".encode()
        ]
        if caption:
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption[:1000]}\r\n".encode()
            )
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"parse_mode\"\r\n\r\nHTML\r\n".encode())
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"{photo_path.name}\"\r\n"
            f"Content-Type: image/png\r\n\r\n".encode()
            + photo_path.read_bytes()
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            f"{self.base_url}/sendPhoto",
            data=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with self._lock:
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    resp.read()
            except Exception as exc:
                _log_line(f"Telegram sendPhoto failed: {exc}", "warn")


# ══════════════════════════ browser helpers ══════════════════════════

def is_snap_stub(path_str: str) -> bool:
    p = Path(path_str)
    if not p.exists():
        return False
    try:
        if p.is_symlink() and "snap" in os.readlink(p).lower():
            return True
        if p.stat().st_size < 32768:
            content = p.read_bytes().decode("utf-8", errors="ignore").lower()
            if "chromium snap" in content or "requires the chromium snap" in content or "snapd" in content:
                return True
    except OSError:
        return False
    return False


def find_browser_executable() -> str | None:
    for env_key in ("CHROMIUM_PATH", "PLAYWRIGHT_CHROMIUM_EXECUTABLE"):
        env_path = os.environ.get(env_key, "").strip()
        if env_path and Path(env_path).exists() and not is_snap_stub(env_path):
            return env_path
    candidates = [
        "/usr/bin/chromium",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/data/data/com.termux/files/usr/bin/chromium",
        "chromium",
        "google-chrome",
        "google-chrome-stable",
    ]
    for cand in candidates:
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
            for binary in sorted(root.glob(pattern), reverse=True):
                if binary.is_file() and os.access(binary, os.X_OK):
                    return str(binary)
    return None


def _sanitize_same_site(val: Any) -> str | None:
    if not isinstance(val, str):
        return None
    low = val.strip().lower()
    if low in ("strict", "lax", "none"):
        return {"strict": "Strict", "lax": "Lax", "none": "None"}[low]
    return None


def parse_cookies_input(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        data = raw
    else:
        text = str(raw or "").strip()
        if not text:
            raise ValueError("Cookie input is empty.")
        if text.startswith("["):
            data = json.loads(text)
        else:
            parsed: list[dict[str, Any]] = []
            for segment in text.replace("\n", ";").split(";"):
                part = segment.strip()
                if not part or "=" not in part:
                    continue
                name, value = part.split("=", 1)
                if name.strip():
                    parsed.append({"name": name.strip(), "value": value.strip(), "domain": ".facebook.com", "path": "/"})
            if not parsed:
                raise ValueError("Could not parse any key=value cookies.")
            return parsed
    if not isinstance(data, list) or not data:
        raise ValueError("JSON cookie list must be a non-empty array.")
    normalized: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict) or "name" not in item or "value" not in item:
            continue
        cookie: dict[str, Any] = {
            "name": str(item["name"]).strip(),
            "value": str(item["value"]).strip(),
            "path": str(item.get("path") or "/"),
        }
        if item.get("domain"):
            cookie["domain"] = str(item["domain"]).strip()
        elif item.get("url"):
            cookie["url"] = str(item["url"]).strip()
        else:
            cookie["domain"] = ".facebook.com"
        if isinstance(item.get("httpOnly"), bool):
            cookie["httpOnly"] = item["httpOnly"]
        if isinstance(item.get("secure"), bool):
            cookie["secure"] = item["secure"]
        if isinstance(item.get("expires"), (int, float)) and item["expires"] > 0:
            cookie["expires"] = float(item["expires"])
        same_site = _sanitize_same_site(item.get("sameSite"))
        if same_site:
            cookie["sameSite"] = same_site
        normalized.append(cookie)
    if not normalized:
        raise ValueError("No valid cookie objects found.")
    return normalized


def normalize_target_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("Target URL is required.")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if not urlparse(url).netloc:
        raise ValueError("Invalid Target URL.")
    return url


# ══════════════════════════ store ══════════════════════════

@dataclass
class CookieAccount:
    account_id: str
    label: str
    cookies: list[dict[str, Any]]
    status: str = "Stored"
    is_dead: bool = False
    reports: int = 0
    loops: int = 0
    target_stats: dict[str, dict[str, int]] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)


class AccountStore:
    def __init__(self, path: Path = COOKIES_FILE) -> None:
        self.path = path
        self.accounts: list[CookieAccount] = []
        self._counter = 0
        self._lock = threading.Lock()
        self.load()

    def _next_id(self) -> str:
        self._counter += 1
        return f"acc_{self._counter}"

    def load(self) -> None:
        with self._lock:
            self.accounts.clear()
            self._counter = 0
            if not self.path.exists():
                _log_line(f"{self.path.name} not found — starting empty.", "warn")
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:
                _log_line(f"Could not read {self.path.name}: {exc}", "error")
                return

            if isinstance(raw, list) and raw and all(isinstance(i, dict) and "name" in i for i in raw):
                try:
                    cookies = parse_cookies_input(raw)
                except Exception as exc:
                    _log_line(f"Invalid cookies in {self.path.name}: {exc}", "error")
                    return
                c_user = next((c["value"] for c in cookies if c["name"] == "c_user"), "")
                acc_id = self._next_id()
                self.accounts.append(
                    CookieAccount(
                        account_id=acc_id,
                        label=f"FB ({c_user})" if c_user else acc_id,
                        cookies=cookies,
                    )
                )
                _log_line(f"Loaded 1 account from {self.path.name} ({len(cookies)} cookies).", "ok")
                return

            if not isinstance(raw, list):
                _log_line(f"{self.path.name} must contain a JSON array.", "error")
                return

            for item in raw:
                if not isinstance(item, dict):
                    continue
                acc_id = str(item.get("account_id") or self._next_id())
                if "_" in acc_id and acc_id.split("_")[-1].isdigit():
                    self._counter = max(self._counter, int(acc_id.split("_")[-1]))
                tstats: dict[str, dict[str, int]] = {}
                if isinstance(item.get("target_stats"), dict):
                    for k, v in item["target_stats"].items():
                        if isinstance(v, dict):
                            tstats[str(k)] = {
                                "reports": max(0, int(v.get("reports", 0) or 0)),
                                "loops": max(0, int(v.get("loops", 0) or 0)),
                            }
                try:
                    cookies = parse_cookies_input(item.get("cookies") or [])
                except Exception:
                    cookies = []
                is_dead = bool(item.get("is_dead", False))
                self.accounts.append(
                    CookieAccount(
                        account_id=acc_id,
                        label=str(item.get("label") or acc_id),
                        cookies=cookies,
                        status="Stopped" if is_dead else str(item.get("status") or "Stored"),
                        is_dead=is_dead,
                        reports=max(0, int(item.get("reports", 0) or 0)),
                        loops=max(0, int(item.get("loops", 0) or 0)),
                        target_stats=tstats,
                        evidence=[str(x) for x in (item.get("evidence") or [])],
                    )
                )
            _log_line(f"Loaded {len(self.accounts)} account(s) from {self.path.name}.", "ok")

    def save(self) -> None:
        with self._lock:
            payload = [
                {
                    "account_id": a.account_id,
                    "label": a.label,
                    "cookies": a.cookies,
                    "status": a.status,
                    "is_dead": a.is_dead,
                    "reports": a.reports,
                    "loops": a.loops,
                    "target_stats": a.target_stats,
                    "evidence": a.evidence[-20:],
                }
                for a in self.accounts
            ]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                tmp.replace(self.path)
            except Exception as exc:
                _log_line(f"Save failed: {exc}", "error")

    def add(self, raw: Any, label: str = "") -> CookieAccount:
        cookies = parse_cookies_input(raw)
        acc_id = self._next_id()
        c_user = next((c["value"] for c in cookies if c["name"] == "c_user"), "")
        acc = CookieAccount(
            account_id=acc_id,
            label=label.strip() or (f"FB ({c_user})" if c_user else acc_id),
            cookies=cookies,
        )
        with self._lock:
            self.accounts.append(acc)
        self.save()
        return acc

    def remove(self, ids: list[str]) -> int:
        wanted = set(ids)
        with self._lock:
            before = len(self.accounts)
            self.accounts = [a for a in self.accounts if a.account_id not in wanted]
        self.save()
        return before - len(self.accounts)

    def find(self, account_id: str | None) -> CookieAccount | None:
        if not account_id:
            return None
        for acc in self.accounts:
            if acc.account_id == account_id:
                return acc
        return None

    def select(self, ids: Any) -> list[CookieAccount]:
        if not ids:
            return list(self.accounts)
        wanted = set(ids)
        return [a for a in self.accounts if a.account_id in wanted]


# ══════════════════════════ worker ══════════════════════════

@dataclass
class AccountWorker:
    account_id: str
    label: str
    cookies: list[dict[str, Any]]
    ui_queue: queue.Queue
    tg: TelegramNotifier
    executable_path: str | None = None
    initial_reports: int = 0
    initial_loops: int = 0
    cmd_queue: queue.Queue = field(default_factory=queue.Queue)
    stop_event: threading.Event = field(default_factory=threading.Event)
    _epoch_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _command_epoch: int = field(default=0, repr=False)
    thread: threading.Thread = field(init=False)

    def __post_init__(self) -> None:
        self.thread = threading.Thread(target=self._run, name=f"pw-{self.account_id}", daemon=True)
        self.thread.start()

    def _emit(self, payload: dict[str, Any]) -> None:
        self.ui_queue.put({**payload, "account_id": self.account_id})

    def send(self, cmd: str, data: Any = None, interrupt_running: bool = False) -> None:
        with self._epoch_lock:
            if interrupt_running:
                self._command_epoch += 1
                self.stop_event.set()
            epoch = self._command_epoch
        self.cmd_queue.put((cmd, data, epoch))

    def _current_epoch(self) -> int:
        with self._epoch_lock:
            return self._command_epoch

    def _take_screenshot(self, pg: Page | None, tag: str) -> Path | None:
        if pg is None:
            return None
        try:
            if pg.is_closed():
                return None
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            out = SCREENSHOTS_DIR / f"{self.account_id}_{int(time.time())}_{tag}.png"
            pg.screenshot(path=str(out), full_page=False, timeout=15000)
            return out
        except Exception as exc:
            _log_line(f"Screenshot failed ({tag}): {exc}", "warn", self.label)
            return None

    def _run(self) -> None:
        pw: Playwright | None = None
        browser: Browser | None = None
        context: BrowserContext | None = None
        page: Page | None = None
        reports_seen = max(0, int(self.initial_reports))
        loops_seen = max(0, int(self.initial_loops))
        active_attack_epoch = 0
        current_target_url = ""
        target_start_reports = 0
        target_start_loops = 0
        is_attacking = False
        shutdown_requested = False

        def sync_stats(pg: Page | None) -> None:
            nonlocal reports_seen, loops_seen
            if pg is None:
                return
            try:
                if not pg.is_closed():
                    stats = pg.evaluate(
                        "() => typeof window.__chdsGetStats === 'function' ? window.__chdsGetStats() : null"
                    )
                    if isinstance(stats, dict):
                        reports_seen = max(reports_seen, int(stats.get("reports", 0) or 0))
                        loops_seen = max(loops_seen, int(stats.get("loops", 0) or 0))
            except Exception:
                pass

        def cleanup_js(pg: Page | None) -> None:
            if pg is None:
                return
            sync_stats(pg)
            try:
                if not pg.is_closed():
                    pg.evaluate(
                        "() => { if (typeof window.__chdsAutoReportCleanup === 'function') window.__chdsAutoReportCleanup(); }"
                    )
            except Exception:
                pass

        def launch_browser() -> None:
            nonlocal browser, context, page
            if pw is None:
                raise RuntimeError("Playwright not initialized.")
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
                context = None
                page = None
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
                browser = None
            kwargs: dict[str, Any] = {
                "headless": True,
                "args": [
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-blink-features=AutomationControlled",
                ],
            }
            exe = self.executable_path
            if exe and Path(exe).exists() and not is_snap_stub(exe):
                kwargs["executable_path"] = exe
            try:
                browser = pw.chromium.launch(**kwargs)
            except Exception:
                if "executable_path" in kwargs:
                    kwargs.pop("executable_path")
                    browser = pw.chromium.launch(**kwargs)
                else:
                    raise

        def ensure_context() -> tuple[BrowserContext, Page]:
            nonlocal context, page
            if browser is None:
                launch_browser()
            assert browser is not None
            alive = False
            if context is not None and page is not None:
                try:
                    alive = not page.is_closed()
                except Exception:
                    alive = False
            if not alive:
                if context is not None:
                    try:
                        context.close()
                    except Exception:
                        pass
                context = browser.new_context(viewport={"width": 1280, "height": 820})
                if self.cookies:
                    context.add_cookies(self.cookies)
                page = context.new_page()
                page.set_default_timeout(20000)

                def on_event(_src: Any, event: dict[str, Any]) -> None:
                    nonlocal reports_seen, loops_seen, is_attacking
                    if not isinstance(event, dict):
                        return
                    ev = dict(event)
                    if "reports" in ev:
                        reports_seen = max(reports_seen, int(ev["reports"] or 0))
                        ev["reports"] = reports_seen
                    if "loops" in ev:
                        loops_seen = max(loops_seen, int(ev["loops"] or 0))
                        ev["loops"] = loops_seen
                    if ev.get("type") == "stats_sync":
                        return
                    if self._current_epoch() != active_attack_epoch or self.stop_event.is_set():
                        return
                    if ev.get("type") in ("dead", "stopped"):
                        is_attacking = False
                    ev["target_url"] = current_target_url
                    ev["target_reports"] = max(0, reports_seen - target_start_reports)
                    ev["target_loops"] = max(0, loops_seen - target_start_loops)
                    self._emit(ev)
                    if ev.get("type") == "dead":
                        self.cmd_queue.put(("dead_sequence", {
                            "reason": str(ev.get("reason") or "unavailable"),
                            "target_url": current_target_url,
                            "target_reports": ev["target_reports"],
                            "target_loops": ev["target_loops"],
                        }, active_attack_epoch))

                page.expose_binding("__chdsPyEvent", on_event)
            assert context is not None and page is not None
            return context, page

        def run_attack(pg: Page, params: dict[str, Any], epoch: int) -> None:
            nonlocal reports_seen, loops_seen, is_attacking, active_attack_epoch
            nonlocal current_target_url, target_start_reports, target_start_loops
            active_attack_epoch = epoch
            is_attacking = True
            cleanup_js(pg)
            current_target_url = str(params["target_url"])
            target_mode = str(params["target_mode"])
            speed_mode = str(params.get("speed_mode", "turbo"))
            reports_seen = max(reports_seen, int(params.get("reports", reports_seen)))
            loops_seen = max(loops_seen, int(params.get("loops", loops_seen)))
            target_start_reports = max(0, int(params.get("target_base_reports", 0) or 0))
            target_start_loops = max(0, int(params.get("target_base_loops", 0) or 0))
            self._emit({
                "type": "account_status",
                "status": f"Attacking ({target_mode.upper()} | {speed_mode.upper()})",
                "dead": False,
                "reports": reports_seen,
                "loops": loops_seen,
                "target_url": current_target_url,
                "target_reports": target_start_reports,
                "target_loops": target_start_loops,
            })
            pg.goto(current_target_url, wait_until="domcontentloaded", timeout=35000)
            if self.stop_event.is_set() or pg.is_closed() or epoch != self._current_epoch():
                is_attacking = False
                return
            pg.evaluate(
                """([mode, spd, rep, lp]) => {
                    window.__CHDS_CONFIG__ = {targetMode: mode, speedMode: spd,
                        initialReports: rep, initialLoops: lp, autoStart: true};
                }""",
                [target_mode, speed_mode, reports_seen, loops_seen],
            )
            pg.evaluate(FLOW_ENGINE_JS)

        try:
            with sync_playwright() as p:
                pw = p
                launch_browser()

                while True:
                    try:
                        cmd, data, epoch = self.cmd_queue.get(timeout=0.5)
                    except queue.Empty:
                        if page is not None and not page.is_closed() and is_attacking:
                            try:
                                page.wait_for_timeout(100)
                            except Exception:
                                pass
                        continue

                    if cmd == "shutdown":
                        shutdown_requested = True
                        cleanup_js(page)
                        break

                    if cmd == "dead_sequence":
                        if epoch != active_attack_epoch or epoch != self._current_epoch() or shutdown_requested:
                            continue
                        d = data if isinstance(data, dict) else {}
                        reason = str(d.get("reason") or "unavailable")
                        target_url = str(d.get("target_url") or current_target_url)
                        tr = int(d.get("target_reports", 0) or 0)
                        tl = int(d.get("target_loops", 0) or 0)

                        shot1 = self._take_screenshot(page, "shot_1")
                        if shot1:
                            self._emit({"type": "evidence", "path": shot1.name})
                            self.tg.send_photo(shot1, caption=f"📸 <b>Evidence (1/2)</b>\n• State: <code>{reason}</code>\n• URL: <code>{target_url}</code>")
                        try:
                            if page is not None and not page.is_closed():
                                page.reload(wait_until="domcontentloaded", timeout=25000)
                                page.wait_for_timeout(1200)
                        except Exception as exc:
                            _log_line(f"Auto-refresh note: {exc}", "stopped", self.label)
                        shot2 = self._take_screenshot(page, "shot_2")
                        if shot2:
                            self._emit({"type": "evidence", "path": shot2.name})
                            self.tg.send_photo(shot2, caption=f"📸 <b>Evidence (2/2)</b>\n• State: <code>content isn't available</code>\n• URL: <code>{target_url}</code>")

                        self.tg.send_message(
                            f"💀 <b>Target Is Deleted</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                            f"• <b>URL:</b> <code>{target_url}</code>\n• <b>Reason:</b> <code>{reason}</code>"
                        )
                        self._emit({
                            "type": "account_status", "status": "Stopped", "dead": True,
                            "reports": reports_seen, "loops": loops_seen,
                            "target_url": target_url, "target_reports": tr, "target_loops": tl,
                        })
                        self._emit({"type": "log", "message": f"Target Is Deleted | URL: {target_url}", "level": "stopped"})
                        shutdown_requested = True
                        break

                    self.stop_event.clear()
                    try:
                        if cmd == "login":
                            is_attacking = False
                            _, pg = ensure_context()
                            cleanup_js(pg)
                            pg.goto(FACEBOOK_HOME_URL, wait_until="domcontentloaded", timeout=30000)
                            self._emit({"type": "account_status", "status": "Logged In", "dead": False,
                                        "reports": reports_seen, "loops": loops_seen})
                            self._emit({"type": "log", "message": "Opened facebook.com with stored cookies.", "level": "info"})
                        elif cmd == "attack":
                            _, pg = ensure_context()
                            run_attack(pg, dict(data), epoch)
                        elif cmd == "stop_refresh":
                            is_attacking = False
                            _, pg = ensure_context()
                            cleanup_js(pg)
                            if not shutdown_requested:
                                try:
                                    pg.goto(FACEBOOK_HOME_URL, wait_until="domcontentloaded", timeout=25000)
                                except Exception:
                                    pass
                            self._emit({"type": "account_status", "status": "Stopped", "dead": False,
                                        "reports": reports_seen, "loops": loops_seen,
                                        "target_url": current_target_url,
                                        "target_reports": max(0, reports_seen - target_start_reports),
                                        "target_loops": max(0, loops_seen - target_start_loops)})
                            self._emit({"type": "log",
                                        "message": f"Stopped & synced | Reports: {reports_seen} | Loops: {loops_seen}",
                                        "level": "stopped"})
                    except Exception as exc:
                        if not shutdown_requested and (not self.stop_event.is_set() or cmd == "stop_refresh"):
                            self._emit({"type": "log", "message": f"Error ({cmd}): {exc}", "level": "error"})
        except Exception as exc:
            self._emit({"type": "log", "message": f"Worker startup failed: {exc}", "level": "error"})
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass


class PlaywrightController:
    def __init__(self, ui_queue: queue.Queue, tg: TelegramNotifier, executable_path: str | None = None) -> None:
        self.ui_queue = ui_queue
        self.tg = tg
        self.executable_path = executable_path
        self._lock = threading.Lock()
        self._workers: dict[str, AccountWorker] = {}

    def worker(self, acc: CookieAccount) -> AccountWorker:
        with self._lock:
            w = self._workers.get(acc.account_id)
            if w is None or not w.thread.is_alive():
                w = AccountWorker(
                    account_id=acc.account_id,
                    label=acc.label,
                    cookies=list(acc.cookies),
                    ui_queue=self.ui_queue,
                    tg=self.tg,
                    executable_path=self.executable_path,
                    initial_reports=acc.reports,
                    initial_loops=acc.loops,
                )
                self._workers[acc.account_id] = w
            w.label = acc.label
            w.cookies = list(acc.cookies)
            return w

    def submit_login(self, accounts: list[CookieAccount]) -> None:
        for acc in accounts:
            self.worker(acc).send("login", interrupt_running=True)

    def submit_attack(self, payload: dict[str, Any]) -> None:
        target_url = str(payload["target_url"])
        for acc in payload["accounts"]:
            t = acc.target_stats.get(target_url, {})
            self.worker(acc).send(
                "attack",
                {
                    "target_url": target_url,
                    "target_mode": payload["target_mode"],
                    "speed_mode": payload.get("speed_mode", "turbo"),
                    "reports": acc.reports,
                    "loops": acc.loops,
                    "target_base_reports": int(t.get("reports", 0) or 0),
                    "target_base_loops": int(t.get("loops", 0) or 0),
                },
                interrupt_running=True,
            )

    def submit_stop(self, accounts: list[CookieAccount]) -> None:
        for acc in accounts:
            with self._lock:
                w = self._workers.get(acc.account_id)
            if w and w.thread.is_alive():
                w.send("stop_refresh", interrupt_running=True)

    def running_ids(self) -> list[str]:
        with self._lock:
            return [k for k, w in self._workers.items() if w.thread.is_alive()]

    def shutdown(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            if w.thread.is_alive():
                w.send("shutdown", interrupt_running=True)
        for w in workers:
            w.thread.join(timeout=5.0)


# ══════════════════════════ event drain ══════════════════════════

def _sync_target_stats(acc: CookieAccount, ev: dict[str, Any]) -> None:
    target_url = str(ev.get("target_url") or "").strip()
    if not target_url:
        return
    entry = acc.target_stats.setdefault(target_url, {"reports": 0, "loops": 0})
    if "target_reports" in ev:
        entry["reports"] = max(entry["reports"], int(ev["target_reports"] or 0))
    if "target_loops" in ev:
        entry["loops"] = max(entry["loops"], int(ev["target_loops"] or 0))


def _drain_events(ui_queue: queue.Queue, store: AccountStore) -> None:
    dirty = False
    while True:
        try:
            ev = ui_queue.get_nowait()
        except queue.Empty:
            break
        etype = ev.get("type")
        acc = store.find(ev.get("account_id"))
        label = acc.label if acc else None

        if etype == "log":
            lvl = str(ev.get("level", "info"))
            _log_line(str(ev.get("message", "")), "deleted" if lvl == "dead" else lvl, label)
        elif etype == "account_status" and acc:
            if "reports" in ev:
                acc.reports = max(acc.reports, int(ev["reports"] or 0))
            if "loops" in ev:
                acc.loops = max(acc.loops, int(ev["loops"] or 0))
            if "status" in ev:
                acc.status = str(ev["status"])
            if "dead" in ev:
                acc.is_dead = bool(ev["dead"])
            _sync_target_stats(acc, ev)
            dirty = True
        elif etype == "progress" and acc:
            acc.reports = max(acc.reports, int(ev.get("reports", acc.reports) or 0))
            acc.loops = max(acc.loops, int(ev.get("loops", acc.loops) or 0))
            _sync_target_stats(acc, ev)
            if not acc.is_dead:
                acc.status = f"Running ({acc.reports} rep | {acc.loops} lp)"
            flow = str(ev.get("flow", ""))
            if flow and flow not in ("ENGINE_START", "LOOP_DONE"):
                _log_line(f"Report sent: {flow} (Total: {acc.reports} | Loops: {acc.loops})", "ok", label)
            elif flow == "LOOP_DONE":
                _log_line(f"Loop #{acc.loops} completed (Total Reports: {acc.reports})", "ok", label)
            dirty = True
        elif etype == "dead" and acc:
            acc.is_dead = True
            acc.status = "Stopped"
            acc.reports = max(acc.reports, int(ev.get("reports", acc.reports) or 0))
            acc.loops = max(acc.loops, int(ev.get("loops", acc.loops) or 0))
            _sync_target_stats(acc, ev)
            _log_line(f"Target unavailable; capturing evidence ({ev.get('reason', 'unavailable')}).", "deleted", label)
            dirty = True
        elif etype == "evidence" and acc:
            name = str(ev.get("path") or "")
            if name:
                acc.evidence = (acc.evidence + [name])[-20:]
            dirty = True
        elif etype == "stopped" and acc and not acc.is_dead:
            acc.reports = max(acc.reports, int(ev.get("reports", acc.reports) or 0))
            acc.loops = max(acc.loops, int(ev.get("loops", acc.loops) or 0))
            _sync_target_stats(acc, ev)
            acc.status = "Stopped"
            dirty = True

    if dirty:
        store.save()


# ══════════════════════════ app ══════════════════════════

def create_app() -> Flask:
    app = Flask(__name__)
    store = AccountStore(COOKIES_FILE)
    tg = TelegramNotifier(TG_BOT_TOKEN, TG_ADMIN_UID)
    ui_queue: queue.Queue = queue.Queue()
    controller = PlaywrightController(ui_queue, tg, find_browser_executable())

    def drain_loop() -> None:
        while True:
            _drain_events(ui_queue, store)
            time.sleep(0.2)

    threading.Thread(target=drain_loop, name="event-drain", daemon=True).start()
    atexit.register(controller.shutdown)

    def require_token(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if API_TOKEN:
                supplied = request.headers.get("X-API-Token") or request.args.get("token", "")
                if supplied != API_TOKEN:
                    return jsonify({"ok": False, "error": "unauthorized"}), 401
            return fn(*a, **kw)
        return wrapper

    def acc_json(acc: CookieAccount) -> dict[str, Any]:
        return {
            "account_id": acc.account_id,
            "label": acc.label,
            "status": acc.status,
            "is_dead": acc.is_dead,
            "reports": acc.reports,
            "loops": acc.loops,
            "cookies": len(acc.cookies),
            "c_user": next((c["value"] for c in acc.cookies if c["name"] == "c_user"), None),
            "target_stats": acc.target_stats,
            "evidence": acc.evidence,
        }

    @app.get("/")
    def index():
        return jsonify({
            "app": APP_TITLE,
            "developer": APP_DEVELOPER,
            "cookies_file": str(COOKIES_FILE),
            "accounts": len(store.accounts),
            "flows": [
                "Scam - Fraud or scam", "Scam - Sharing false information", "Scam - Spam",
                "Violent - Credible threat to safety", "Violent - Seems like terrorism",
                "Fake - Not a real person", "Fake - Me", "Fake - Celebrity or public figure",
                "Under 18 - Physical abuse", "Under 18 - Bullying or harassment",
                "Something else", "Restricted - Highly addictive drugs", "Restricted - Weapons",
                "Restricted - Alcohol", "Restricted - Tobacco", "Restricted - Gambling",
                "Restricted - Animals", "Under 18 - Threatening nude images",
                "Under 18 - Sexual exploitation", "Adult - Prostitution",
            ],
            "endpoints": {
                "GET /health": "liveness",
                "GET /accounts": "list accounts",
                "POST /accounts": "{label?, cookies|raw}",
                "DELETE /accounts/<id>": "remove",
                "GET /status": "live stats",
                "POST /login": "{accounts?}",
                "POST /attack": "{url, mode?, speed?, accounts?, duration?}",
                "POST /stop": "{accounts?}",
                "GET /logs?since=<seq>": "log tail",
                "GET /screenshots/<file>": "evidence images",
            },
        })

    @app.get("/health")
    def health():
        return jsonify({"ok": True, "accounts": len(store.accounts), "running": controller.running_ids()})

    @app.get("/accounts")
    @require_token
    def list_accounts():
        return jsonify({"ok": True, "accounts": [acc_json(a) for a in store.accounts]})

    @app.post("/accounts")
    @require_token
    def add_account():
        data = request.get_json(silent=True) or {}
        raw = data.get("cookies") or data.get("raw") or request.get_data(as_text=True)
        try:
            acc = store.add(raw, str(data.get("label") or ""))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "account": acc_json(acc)}), 201

    @app.delete("/accounts/<account_id>")
    @require_token
    def delete_account(account_id: str):
        removed = store.remove([account_id])
        if not removed:
            return jsonify({"ok": False, "error": "not found"}), 404
        return jsonify({"ok": True, "removed": removed})

    @app.get("/status")
    @require_token
    def status():
        return jsonify({
            "ok": True,
            "running": controller.running_ids(),
            "accounts": [acc_json(a) for a in store.accounts],
        })

    @app.post("/login")
    @require_token
    def login():
        data = request.get_json(silent=True) or {}
        accounts = store.select(data.get("accounts"))
        if not accounts:
            return jsonify({"ok": False, "error": "no matching accounts"}), 404
        controller.submit_login(accounts)
        _log_line(f"Login check queued for {len(accounts)} account(s).", "info")
        return jsonify({"ok": True, "accounts": [a.account_id for a in accounts]})

    @app.post("/attack")
    @require_token
    def attack():
        data = request.get_json(silent=True) or {}
        try:
            target_url = normalize_target_url(str(data.get("url") or ""))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        mode = "page" if str(data.get("mode", "profile")).lower() == "page" else "profile"
        speed = "balanced" if str(data.get("speed", "turbo")).lower() == "balanced" else "turbo"
        accounts = store.select(data.get("accounts"))
        if not accounts:
            return jsonify({"ok": False, "error": "no matching accounts"}), 404

        for acc in accounts:
            acc.is_dead = False
            acc.status = f"Attacking ({mode.upper()} | {speed.upper()})"
            acc.target_stats.setdefault(target_url, {"reports": 0, "loops": 0})
        store.save()

        controller.submit_attack({
            "target_url": target_url,
            "target_mode": mode,
            "speed_mode": speed,
            "accounts": accounts,
        })
        _log_line(f"Attack queued: {target_url} | {mode.upper()} | {speed.upper()} | {len(accounts)} account(s)", "info")

        try:
            duration = float(data.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        if duration > 0:
            timer = threading.Timer(duration, controller.submit_stop, args=(accounts,))
            timer.daemon = True
            timer.start()

        return jsonify({
            "ok": True,
            "target_url": target_url,
            "mode": mode,
            "speed": speed,
            "accounts": [a.account_id for a in accounts],
            "duration": duration,
        })

    @app.post("/stop")
    @require_token
    def stop():
        data = request.get_json(silent=True) or {}
        accounts = store.select(data.get("accounts"))
        if not accounts:
            return jsonify({"ok": False, "error": "no matching accounts"}), 404
        controller.submit_stop(accounts)
        _log_line(f"Stop queued for {len(accounts)} account(s).", "warn")
        return jsonify({"ok": True, "accounts": [a.account_id for a in accounts]})

    @app.get("/logs")
    @require_token
    def logs():
        try:
            since = int(request.args.get("since", 0))
        except ValueError:
            since = 0
        with _log_lock:
            items = [e for e in LOG_BUFFER if e["seq"] > since]
        return jsonify({"ok": True, "logs": items, "last_seq": items[-1]["seq"] if items else since})

    @app.get("/screenshots/<path:name>")
    @require_token
    def screenshot(name: str):
        return send_from_directory(SCREENSHOTS_DIR, name)

    return app


app = create_app()

if __name__ == "__main__":
    _log_line(f"{APP_TITLE} — {APP_DEVELOPER}", "ok")
    _log_line(f"cookies file: {COOKIES_FILE}", "info")
    _log_line(f"accounts loaded: {len(app.view_functions) and ''}", "info")
    app.run(host=HOST, port=PORT, threaded=True)
