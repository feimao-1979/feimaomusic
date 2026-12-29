# -*- coding: utf-8 -*-
"""FeiMao Music desktop UI (PyQt5), powered by CharlesPikachu/musicdl."""
import base64
import difflib
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
import socket


def _force_ipv4_dns():
    """Prefer IPv4 addresses on networks where IPv6 DNS resolves but IPv6 has no route.

    Without this, requests/urllib3 tries the unreachable IPv6 address first and
    stalls ~3s per HTTP call before falling back to IPv4, making song searches
    take 1-2 minutes while another PC on the same LAN finishes in seconds.
    """
    if os.environ.get("FEIMAO_DISABLE_IPV4_PATCH") == "1":
        return
    original = socket.getaddrinfo

    def _ipv4_first(host, port, family=0, type=0, proto=0, flags=0):
        try:
            results = original(host, port, socket.AF_INET, type, proto, flags)
            if results:
                return results
        except (OSError, UnicodeError):
            pass
        return original(host, port, family, type, proto, flags)

    socket.getaddrinfo = _ipv4_first


_force_ipv4_dns()

import time
import threading
import requests
from urllib.parse import urlparse


def _install_fast_parser_networking():
    """Cap timeouts and short-circuit dead third-party parser APIs.

    musicdl tries ~30 third-party lyric/download resolver endpoints sequentially
    with timeout=10. Several of those hosts are dead on some networks and burn
    10s each before reaching a healthy 0.3s endpoint. Cap resolver timeouts to
    2.5s and temporarily skip hosts that fail twice in a row.
    """
    if os.environ.get("FEIMAO_DISABLE_FAST_API") == "1":
        return

    hosts = set()
    sources_dir = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "musicdl", "modules", "sources"
    )
    if os.path.isdir(sources_dir):
        try:
            for name in os.listdir(sources_dir):
                if not name.endswith(".py"):
                    continue
                with open(os.path.join(sources_dir, name), encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if "timeout=10" in line:
                            for m in re.finditer(r"https?://([A-Za-z0-9._-]+)", line):
                                hosts.add(m.group(1).lower())
        except OSError:
            pass
    # Fallback for packaged builds where source files are not shipped
    hosts |= {
        "ncm.kangqiovo.com", "api.chksz.com", "xwl.vincentzyu233.cn",
        "music.qinglvai.top", "api.bileizhen.top",
    }
    if not hosts:
        return

    orig_request = requests.sessions.Session.request
    lock = threading.Lock()
    fail_counts = {}
    dead_hosts = {}
    fast_timeout = 2.5
    dead_ttl = 60.0

    def _fast_request(self, method, url, **kwargs):
        host = (urlparse(url).hostname or "").lower()
        if host in dead_hosts:
            if time.time() - dead_hosts[host] < dead_ttl:
                raise requests.exceptions.ConnectionError(
                    f"skip dead parser host: {host}"
                )
            with lock:
                dead_hosts.pop(host, None)
                fail_counts.pop(host, None)
        if host in hosts:
            timeout = kwargs.get("timeout")
            if timeout is None:
                kwargs["timeout"] = fast_timeout
            elif isinstance(timeout, (int, float)):
                kwargs["timeout"] = min(timeout, fast_timeout)
            elif isinstance(timeout, tuple):
                kwargs["timeout"] = tuple(min(float(x), fast_timeout) for x in timeout)
        try:
            resp = orig_request(self, method, url, **kwargs)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if host in hosts:
                with lock:
                    n = fail_counts.get(host, 0) + 1
                    fail_counts[host] = n
                    if n >= 2:
                        dead_hosts[host] = time.time()
            raise
        else:
            if host in hosts:
                with lock:
                    fail_counts.pop(host, None)
                    dead_hosts.pop(host, None)
            return resp

    requests.sessions.Session.request = _fast_request


_install_fast_parser_networking()
from PyQt5.QtCore import (
    Qt, QSize, QEvent, QObject, QThread, pyqtSignal, QUrl, QTimer, QRectF, QPoint, QPointF,
    QMimeData, QItemSelection, QItemSelectionModel, QBuffer, QPropertyAnimation, QEasingCurve,
)
from PyQt5.QtGui import (
    QColor, QCursor, QDesktopServices, QDrag, QFont, QFontMetrics, QIcon,
    QPainter, QPainterPath, QPalette, QPixmap, QPolygonF, QRadialGradient, QPen,
)
from PyQt5.QtMultimedia import QMediaContent, QMediaPlaylist, QMediaPlayer
from PyQt5.QtWidgets import (
    QApplication, QWidget, QDialog, QFrame, QLabel, QLineEdit, QPushButton,
    QCheckBox, QComboBox, QTableWidget, QTableWidgetItem, QHeaderView,
    QProgressBar, QHBoxLayout, QVBoxLayout, QMessageBox, QAbstractItemView, QSizePolicy,
    QMenu, QTabWidget, QFileDialog, QInputDialog, QSlider, QListWidget, QListWidgetItem,
    QStackedWidget, QStyledItemDelegate,
)
from musicdl import musicdl

warnings.filterwarnings("ignore")

FROZEN = getattr(sys, "frozen", False)
ROOT = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
DATA_ROOT = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else ROOT
ASSETS_DIR = os.path.join(ROOT, "assets")
APP_NAME = "肥猫music"
APP_VERSION = "1.2"
APP_REPO = "feimao-1979/feimaomusic"
ICON_FILE = os.path.join(ASSETS_DIR, "feimao-studio.ico")
AVATAR_FILE = os.path.join(ASSETS_DIR, "feimao-icon.png")
BILIBILI_QR_FILE = os.path.join(ASSETS_DIR, "bilibili_qr.png")
BILIBILI_URL = "https://space.bilibili.com/3747585906970445?spm_id_from=333.1007.0.0"
CONFIG_FILE = os.path.join(DATA_ROOT, "feimao_config.json")
LYRICS_CACHE_DIR = os.path.join(DATA_ROOT, "lyrics_cache")
DEFAULT_DOWNLOAD_DIR = os.path.join(DATA_ROOT, "downloads")
CORE_VERSION = getattr(musicdl, "__version__", "2.14.2")
RELEASES_URL = f"https://github.com/{APP_REPO}/releases"
LATEST_API = f"https://api.github.com/repos/{APP_REPO}/releases/latest"
UPDATE_FILE_API = f"https://api.github.com/repos/{APP_REPO}/contents/feimao_gui.py"
APP_USER_MODEL_ID = "FeiMao.Music.Desktop"


def set_windows_app_id():
    """给进程一个独立的应用标识，任务栏才会使用软件自己的图标而不是 Python 的。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


set_windows_app_id()

SOURCES = [
    ("QQ音乐", "QQMusicClient"),
    ("网易云", "NeteaseMusicClient"),
    ("酷狗音乐", "KugouMusicClient"),
    ("酷我音乐", "KuwoMusicClient"),
    ("咪咕音乐", "MiguMusicClient"),
    ("千千静听", "QianqianMusicClient"),
    ("汽水音乐", "SodaMusicClient"),
    ("哔哩哔哩", "BilibiliMusicClient"),
    ("波点音乐", "BodianMusicClient"),
    ("街声", "StreetVoiceMusicClient"),
    ("5sing", "FiveSingMusicClient"),
    ("MOOV", "MOOVMusicClient"),
]
SOURCE_LABEL = {client: label for label, client in SOURCES}
DEFAULT_SOURCES = {client for _label, client in SOURCES}

SOURCE_COLORS = {
    "QQMusicClient": "#2B8AFF",
    "NeteaseMusicClient": "#E53935",
    "KugouMusicClient": "#F59E0B",
    "KuwoMusicClient": "#7C3AED",
    "MiguMusicClient": "#0EA5E9",
    "QianqianMusicClient": "#10B981",
    "SodaMusicClient": "#FF2C55",
    "BilibiliMusicClient": "#FB7299",
    "BodianMusicClient": "#F43F5E",
    "StreetVoiceMusicClient": "#6366F1",
    "FiveSingMusicClient": "#EC4899",
    "MOOVMusicClient": "#14B8A6",
}

QUALITY_MODES = [
    ("MP3 320k", "mp3_320"),
    ("MP3 128k", "mp3_128"),
    ("无损 FLAC", "lossless"),
]

SOUND_EFFECTS = ["原声", "流行", "摇滚", "爵士", "古典", "重低音", "人声", "电子"]

# ffmpeg audio filter chains applied when decoding to WAV cache
EFFECT_FILTERS = {
    "原声": "",
    "流行": "equalizer=f=110:t=q:w=1:g=3,equalizer=f=3500:t=q:w=1:g=2",
    "摇滚": "bass=g=6,equalizer=f=180:t=q:w=1:g=4,treble=g=4",
    "爵士": "equalizer=f=250:t=q:w=1:g=3,equalizer=f=1200:t=q:w=1:g=-2,treble=g=2",
    "古典": "equalizer=f=80:t=q:w=1:g=2,equalizer=f=3000:t=q:w=1:g=3",
    "重低音": "bass=g=12:f=120,equalizer=f=60:t=q:w=1:g=5",
    "人声": "equalizer=f=100:t=q:w=1:g=-3,equalizer=f=2200:t=q:w=2:g=5",
    "电子": "bass=g=8,equalizer=f=1000:t=q:w=1:g=-2,treble=g=5",
}

PLAYBACK_MODES = [
    (QMediaPlaylist.Loop, "列表循环"),
    (QMediaPlaylist.CurrentItemInLoop, "单曲循环"),
    (QMediaPlaylist.Sequential, "顺序播放"),
    (QMediaPlaylist.Random, "随机播放"),
]

THEMES = {
    "feimao": {
        "bg": "#FFF7EE", "card": "#FFFFFF", "border": "#F3E2CF",
        "text": "#3B2418", "title": "#2B1A12", "subtitle": "#A0785C",
        "section": "#6B4B36", "hint": "#B39178", "status": "#8B6A52",
        "input_bg": "#FFFBF6", "input_border": "#F0DAC2",
        "accent": "#F28C38", "accent_hover": "#DF761E",
        "accent_dark": "#C86E22", "accent_light": "#FFB36B",
        "accent_disabled": "#F4C39A",
        "soft": "#FFF3E6", "soft_hover": "#FFE6CC",
        "chip_checked_bg": "#FFE9D2", "chip_checked_text": "#C85F11",
        "chip_text": "#8B6A52", "row_hover": "#FFF4E8", "row_alt": "#FFFCF8",
        "head_bg": "#FFFBF6", "head_text": "#9C7A61", "line": "#FAF0E4",
        "progress_bg": "#FCEAD8", "scroll": "#EBD2B8", "combo_text": "#7A4E2D",
        "header": "#FFE9D2",
    },
    "ocean": {
        "bg": "#F4F7FC", "card": "#FFFFFF", "border": "#E3E9F3",
        "text": "#1F2937", "title": "#111827", "subtitle": "#6B7280",
        "section": "#4B5563", "hint": "#9CA3AF", "status": "#6B7280",
        "input_bg": "#F8FAFF", "input_border": "#DDE4F2",
        "accent": "#4C6FFF", "accent_hover": "#3B5BEB",
        "accent_dark": "#3453C9", "accent_light": "#8AA6FF",
        "accent_disabled": "#A9BCFF",
        "soft": "#F3F5FA", "soft_hover": "#E7EBF5",
        "chip_checked_bg": "#EAF0FF", "chip_checked_text": "#2F54EB",
        "chip_text": "#6B7280", "row_hover": "#F2F6FF", "row_alt": "#FAFBFF",
        "head_bg": "#F8FAFF", "head_text": "#6B7280", "line": "#F0F2F7",
        "progress_bg": "#E9EDF7", "scroll": "#D5DCEB", "combo_text": "#4B5563",
        "header": "#EAF0FF",
    },
    "matcha": {
        "bg": "#F3F8F2", "card": "#FFFFFF", "border": "#DDEBD9",
        "text": "#263528", "title": "#1A2A1C", "subtitle": "#71866F",
        "section": "#4C614C", "hint": "#96A994", "status": "#6E836C",
        "input_bg": "#FAFCF9", "input_border": "#D5E5D1",
        "accent": "#4E9A5A", "accent_hover": "#3D8248",
        "accent_dark": "#356B3E", "accent_light": "#86C691",
        "accent_disabled": "#A5D2AC",
        "soft": "#EDF5EC", "soft_hover": "#DCEBD9",
        "chip_checked_bg": "#DFF1DE", "chip_checked_text": "#2F7A3C",
        "chip_text": "#6C806A", "row_hover": "#F1F8F0", "row_alt": "#FBFEFA",
        "head_bg": "#FAFCF9", "head_text": "#819480", "line": "#EDF4EB",
        "progress_bg": "#DDECDA", "scroll": "#C9DEC6", "combo_text": "#4D674E",
        "header": "#DFF1DE",
    },
    "night": {
        "bg": "#171C24", "card": "#212834", "border": "#313B4A",
        "text": "#E5EAF2", "title": "#F5F7FB", "subtitle": "#94A0B4",
        "section": "#C4CEDD", "hint": "#7D8BA0", "status": "#9BA8BC",
        "input_bg": "#1A202A", "input_border": "#3B4658",
        "accent": "#F28C38", "accent_hover": "#FF9E4F",
        "accent_dark": "#C86E22", "accent_light": "#FFB36B",
        "accent_disabled": "#7A5234",
        "soft": "#2A3341", "soft_hover": "#364152",
        "chip_checked_bg": "#3D3026", "chip_checked_text": "#FFB36B",
        "chip_text": "#A7B3C5", "row_hover": "#2A3341", "row_alt": "#242C38",
        "head_bg": "#252D3A", "head_text": "#8C9AB0", "line": "#2D3745",
        "progress_bg": "#313B4A", "scroll": "#455265", "combo_text": "#D7DFEA",
        "header": "#2A3341",
    },
}

THEME_LABELS = [
    ("肥猫橙", "feimao"),
    ("晴空蓝", "ocean"),
    ("抹茶绿", "matcha"),
    ("夜间深色", "night"),
]

UI_STYLES = {
    "classic": {
        "label": "经典双栏",
        "desc": "左右等分：播放面板 + 搜索下载面板，当前默认布局",
    },
    "glass_dark": {
        "label": "毛玻璃暗色",
        "desc": "深色背景 + 半透明卡片 + 大封面旋转动画，参考 MiraiPlayer",
    },
    "apple_minimal": {
        "label": "极简优雅",
        "desc": "Apple Music 风格：超大封面、逐字歌词高亮、丝滑过渡",
    },
    "spotify_sidebar": {
        "label": "侧边栏布局",
        "desc": "左侧导航栏 + 底部固定播放控制条，参考 Spotify / MusicPlayerPython",
    },
    "lyrics_immersive": {
        "label": "歌词沉浸",
        "desc": "全屏歌词展示 + 封面取色氛围光 + 黑胶唱片动画",
    },
}

UI_STYLE_LABELS = [(v["label"], k) for k, v in UI_STYLES.items()]

STYLE_TEMPLATE = """
QWidget#main_window {
    background: %(bg)s;
}
QWidget {
    background: transparent;
    color: %(text)s;
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: %(font)spt;
}
QFrame#card {
    background: %(card)s;
    border: 1px solid %(border)s;
    border-radius: 14px;
}
QFrame#cover_frame {
    background: %(card)s;
    border: 1px solid %(border)s;
    border-radius: 14px;
}
QFrame#divider { background: %(border)s; border: none; }
QFrame#header {
    background: %(header)s;
    border: none;
    border-bottom: 1px solid %(border)s;
}
QLabel#title, QLabel#dlg_title {
    font-size: %(title_font)spt; font-weight: 700; color: %(title)s;
}
QLabel#now_title { font-size: %(big_font)spt; font-weight: 700; color: %(title)s; }
QLabel#subtitle, QLabel#now_singer { font-size: %(small_font)spt; color: %(subtitle)s; }
QLabel#section { font-size: %(font)spt; font-weight: 600; color: %(section)s; }
QLabel#version { font-size: %(small_font)spt; color: %(hint)s; }
QLabel#hint { font-size: %(small_font)spt; color: %(hint)s; }
QLabel#status { font-size: %(small_font)spt; color: %(status)s; }
QLabel#time { font-size: %(small_font)spt; color: %(status)s; }
QLabel#cover {
    background: %(soft)s; border: 1px solid %(border)s; border-radius: 12px;
}
QLineEdit#search, QLineEdit#setting {
    background: %(input_bg)s; border: 1px solid %(input_border)s; border-radius: 8px;
    padding: 0 10px; height: 30px; font-size: %(small_font)spt; color: %(text)s;
}
QLineEdit#setting { height: 36px; font-size: %(font)spt; }
QLineEdit#search:focus { border: 1px solid %(accent)s; background: %(card)s; }
QComboBox#quality, QComboBox#setting {
    background: %(soft)s; border: 1px solid %(border)s; border-radius: 9px;
    padding: 0 10px; height: 44px; font-size: %(small_font)spt;
    font-weight: 600; color: %(combo_text)s;
}
QComboBox#setting { height: 36px; }
QComboBox#quality::drop-down, QComboBox#setting::drop-down { border: none; width: 20px; }

/* Retro bevelled push-buttons: raised face, pressed-in travel, same theme hues */
QPushButton {
    border: 2px solid %(scroll)s;
    border-top: 2px solid %(card)s;
    border-left: 2px solid %(border)s;
    border-bottom: 2px solid %(scroll)s;
    border-right: 2px solid %(scroll)s;
    border-radius: 7px;
    background: %(soft)s;
    color: %(chip_text)s;
    padding: 7px 14px;
    font-weight: 700;
    letter-spacing: 0.5px;
}
QPushButton#ghost {
    padding: 2px 10px;
    font-size: %(small_font)spt;
}
QPushButton:hover { background: %(soft_hover)s; border-color: %(accent)s; }
QPushButton:pressed {
    border: 2px solid %(scroll)s;
    border-top: 2px solid %(scroll)s;
    border-left: 2px solid %(scroll)s;
    border-bottom: 2px solid %(card)s;
    border-right: 2px solid %(card)s;
    padding: 9px 12px 5px 16px;
}
QPushButton:disabled { background: %(soft)s; color: %(hint)s; border-color: %(border)s; }
QPushButton#primary, QPushButton#settings_btn {
    background: %(accent)s;
    color: #FFFFFF;
    border: 2px solid %(accent_dark)s;
    border-top: 2px solid %(accent_light)s;
    border-left: 2px solid %(accent_light)s;
    min-width: 88px;
}
QPushButton#settings_btn { min-width: 0; padding: 6px 20px; }
QPushButton#primary:hover, QPushButton#settings_btn:hover {
    background: %(accent_hover)s;
    border-color: %(accent_dark)s;
}
QPushButton#primary:pressed, QPushButton#settings_btn:pressed {
    background: %(accent_dark)s;
    border: 2px solid %(accent_dark)s;
    border-top: 2px solid %(accent_dark)s;
    border-left: 2px solid %(accent_dark)s;
    border-bottom: 2px solid %(accent_light)s;
    border-right: 2px solid %(accent_light)s;
}
QPushButton#search_btn {
    background: %(accent)s;
    color: #FFFFFF;
    border: 2px solid %(accent_dark)s;
    border-top: 2px solid %(accent_light)s;
    border-left: 2px solid %(accent_light)s;
    border-radius: 7px;
    padding: 2px 14px;
    min-width: 72px;
    font-weight: 700;
}
QPushButton#search_btn:hover { background: %(accent_hover)s; }
QPushButton#search_btn:pressed { background: %(accent_dark)s; }
QPushButton#primary:disabled {
    background: %(accent_disabled)s;
    border: 2px solid %(border)s;
}
/* Round transport controls (reference: 汽水音乐 bottom bar) */
QPushButton#play_btn {
    background: %(accent)s;
    border: none; border-radius: 21px; padding: 0;
    min-width: 42px; max-width: 42px; min-height: 42px; max-height: 42px;
}
QPushButton#play_btn:hover { background: %(accent_hover)s; border: none; padding: 0; }
QPushButton#play_btn:pressed { background: %(accent_dark)s; border: none; padding: 0; }
QPushButton#transport_btn {
    background: transparent;
    border: none; border-radius: 18px; padding: 0;
    min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px;
}
QPushButton#transport_btn:hover { background: %(soft)s; border: none; padding: 0; }
QPushButton#transport_btn:pressed { background: %(chip_checked_bg)s; border: none; padding: 0; }

QPushButton#chip {
    background: %(soft)s; border: 1px solid %(border)s; border-radius: 13px;
    padding: 5px 11px; color: %(chip_text)s; font-size: %(small_font)spt; font-weight: 600;
    letter-spacing: 0;
}
QPushButton#chip:hover { background: %(soft_hover)s; border: 1px solid %(accent)s; }
QPushButton#chip:pressed { border: 1px solid %(accent)s; padding: 5px 11px; }
QPushButton#chip:checked {
    background: %(chip_checked_bg)s; border: 1px solid %(accent)s;
    color: %(chip_checked_text)s;
}
QTableWidget {
    background: %(card)s; border: none; outline: none; gridline-color: transparent;
    selection-background-color: %(chip_checked_bg)s; selection-color: %(text)s;
}
QTableWidget::item { padding: 0 10px; border-bottom: 1px solid %(line)s; }
QTableWidget::item:alternate { background: %(row_alt)s; }
QTableWidget::item:hover { background: %(row_hover)s; }
QHeaderView::section {
    background: %(head_bg)s; color: %(head_text)s; border: none;
    border-bottom: 1px solid %(border)s; padding: 4px;
    font-weight: 600; font-size: %(small_font)spt;
}
QProgressBar {
    background: %(progress_bg)s; border: none; border-radius: 6px;
    height: 12px; text-align: center; color: transparent;
}
QProgressBar#dl_progress {
    background: %(progress_bg)s; border: none; border-radius: 6px;
    min-height: 18px; max-height: 18px;
    text-align: center; color: %(title)s;
    font-size: %(small_font)spt; font-weight: 600;
}
QProgressBar::chunk { background: %(accent)s; border-radius: 6px; }
QSlider#seek { background: transparent; }
QSlider#seek::groove:horizontal {
    height: 2px; background: %(progress_bg)s; border-radius: 1px;
}
QSlider#seek::sub-page:horizontal {
    background: %(title)s; border-radius: 1px;
}
QSlider#seek::handle:horizontal {
    background: %(title)s; border: none;
    width: 10px; height: 10px; margin: -4px 0; border-radius: 5px;
}
QSlider#volume { background: transparent; }
QSlider#volume::groove:horizontal {
    height: 3px; background: rgba(255, 255, 255, 70); border-radius: 1px;
}
QSlider#volume::sub-page:horizontal {
    background: %(title)s; border-radius: 1px;
}
QSlider#volume::handle:horizontal {
    background: %(title)s; border: none;
    width: 10px; height: 10px; margin: -4px 0; border-radius: 5px;
}
QFrame#playlist_drawer {
    background: %(card)s; border-right: 1px solid %(border)s;
}
QListWidget {
    background: %(card)s; border: 1px solid %(border)s; border-radius: 10px;
    outline: none; padding: 4px;
}
QListWidget::item { padding: 8px 10px; border-radius: 6px; color: %(text)s; }
QListWidget::item:alternate { background: %(row_alt)s; }
QListWidget::item:selected { background: %(chip_checked_bg)s; color: %(chip_checked_text)s; }
QListWidget#playlist_list::item:selected { background: transparent; color: %(text)s; }
QListWidget#lyrics_view {
    background: transparent; border: none; border-radius: 0;
    outline: none; padding: 4px 8px;
}
QListWidget#lyrics_view::item {
    padding: 10px 6px; border: none; background: transparent;
    font-size: %(big_font)spt;
}
QListWidget#lyrics_view::item:selected { background: transparent; color: %(text)s; }
QLabel#bilibili_qr {
    background: #FFFFFF; border: 2px solid %(accent)s; border-radius: 4px;
}
QLabel#bilibili_label {
    background: transparent; color: %(accent)s;
    font-size: 18px; font-weight: 700;
}
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: %(scroll)s; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QMenu {
    background: %(card)s; border: 1px solid %(border)s; border-radius: 8px; padding: 4px;
}
QMenu::item { padding: 7px 18px; border-radius: 5px; color: %(text)s; }
QMenu::item:selected { background: %(chip_checked_bg)s; color: %(text)s; }
QToolTip {
    background: %(card)s; color: %(text)s; border: 1px solid %(border)s;
    border-radius: 6px; padding: 5px 10px; font-size: %(small_font)spt;
}
/* Standard Qt dialogs follow the active theme instead of Windows dark mode */
QDialog, QInputDialog, QMessageBox, QFileDialog {
    background: %(card)s;
    color: %(text)s;
}
QDialog QLabel, QInputDialog QLabel, QMessageBox QLabel, QFileDialog QLabel {
    background: transparent;
    color: %(text)s;
}
QDialog QLineEdit, QInputDialog QLineEdit, QMessageBox QLineEdit {
    background: %(input_bg)s;
    border: 1px solid %(input_border)s;
    border-radius: 8px;
    padding: 6px 10px;
    color: %(text)s;
    selection-background-color: %(accent)s;
    selection-color: #FFFFFF;
}
QDialog QLineEdit:focus, QInputDialog QLineEdit:focus {
    border: 1px solid %(accent)s;
    background: %(card)s;
}
QDialog QTextEdit, QMessageBox QTextEdit {
    background: %(input_bg)s; border: 1px solid %(input_border)s; color: %(text)s;
}
QComboBox#folder_pick {
    background: %(input_bg)s;
    border: 1px solid %(input_border)s;
    border-radius: 8px;
    padding: 6px 10px;
    height: 44px;
    font-size: %(font)spt;
    color: %(text)s;
}
QComboBox#folder_pick::drop-down { border: none; width: 24px; }
QComboBox#folder_pick QAbstractItemView {
    background: %(card)s; color: %(text)s;
    border: 1px solid %(border)s;
    selection-background-color: %(accent)s; selection-color: #FFFFFF;
}
QDialogButtonBox, QDialogButtonBox QPushButton { background: transparent; }
QTabWidget::pane {
    background: %(card)s; border: 1px solid %(border)s; border-radius: 10px; top: -1px; padding: 0;
}
QTabBar::tab {
    background: transparent; color: %(status)s; padding: 10px 24px;
    font-weight: 600; border-bottom: 2px solid transparent;
}
QTabBar::tab:selected { color: %(accent)s; border-bottom-color: %(accent)s; }
QTabBar::tab:hover { color: %(title)s; }
QPushButton#nav_btn {
    background: transparent; border: none; border-radius: 8px;
    padding: 10px 14px; text-align: left; font-weight: 600;
    color: %(chip_text)s;
}
QPushButton#nav_btn:hover { background: %(soft)s; }
QPushButton#pl_action {
    padding: 7px 4px; letter-spacing: 0;
    font-size: %(small_font)spt; font-weight: 600;
}
QPushButton#pl_del_btn {
    background: transparent; border: none; border-radius: 6px;
    color: %(hint)s; font-size: 18px; padding: 0; min-width: 30px; max-width: 30px;
    min-height: 30px; max-height: 30px;
}
QPushButton#pl_del_btn:hover { background: %(soft_hover)s; color: #FF6B6B; }
QPushButton#nav_btn:checked { background: %(chip_checked_bg)s; color: %(accent)s; }
QPushButton#extra_btn {
    background: transparent; border: none; border-radius: 6px;
    padding: 4px 8px; color: %(subtitle)s; font-size: %(small_font)spt;
}
QPushButton#extra_btn:hover { background: %(soft)s; color: %(title)s; }
QPushButton#extra_btn:checked { background: %(chip_checked_bg)s; color: %(accent)s; }
QPushButton#loop_btn { background: transparent; border: none; border-radius: 6px; padding: 0; }
QPushButton#loop_btn:hover { background: %(soft)s; }
QPushButton#win_btn {
    background: transparent; border: none; border-radius: 6px;
    padding: 6px 14px; color: %(subtitle)s; font-size: 18px; font-weight: 700;
    min-width: 36px; min-height: 30px;
}
QPushButton#win_btn:hover { background: %(soft)s; color: %(title)s; }
"""


def load_config():
    defaults = {
        "library_folders": [],
        "collapsed_folders": [],
        "download_dir": DEFAULT_DOWNLOAD_DIR,
        "theme": "feimao",
        "ui_style": "classic",
        "font_size": 10,
        "row_height": 42,
        "volume": 70,
        "playlist": [],
        "quality_mode": "mp3_320",
        "sound_effect": "原声",
        "playback_mode": "列表循环",
        "show_lyrics": True,
    }
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        defaults.update({k: v for k, v in data.items() if k in defaults})
    except Exception:
        pass
    if defaults["theme"] not in THEMES:
        defaults["theme"] = "feimao"
    if defaults.get("ui_style") not in UI_STYLES:
        defaults["ui_style"] = "classic"
    dl = defaults.get("download_dir") or ""
    if dl and not os.path.isdir(dl) and os.path.abspath(dl) != os.path.abspath(DEFAULT_DOWNLOAD_DIR):
        defaults["download_dir"] = DEFAULT_DOWNLOAD_DIR
    return defaults


CONFIG = load_config()


def save_config():
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as fp:
            json.dump(CONFIG, fp, ensure_ascii=False, indent=2)
    except Exception:
        pass


def get_download_dir():
    return CONFIG.get("download_dir") or DEFAULT_DOWNLOAD_DIR


def build_style(theme=None, font_size=None):
    palette = dict(THEMES[theme or CONFIG["theme"]])
    font = int(font_size or CONFIG["font_size"])
    palette.update({
        "font": font,
        "small_font": max(8, font - 1),
        "big_font": font + 1,
        "title_font": font + 8,
    })
    return STYLE_TEMPLATE % palette


def fmt_time(ms):
    ms = max(0, int(ms or 0))
    sec = ms // 1000
    return f"{sec // 60:02d}:{sec % 60:02d}"


def apply_quality_patch(mode):
    """Temporarily restrict musicdl's internal quality lists to MP3 (or leave lossless)."""
    if mode == "lossless":
        return []
    from musicdl.modules.utils import neteaseutils, kugouutils, qqutils
    from musicdl.modules.sources import netease, kugou, kuwo, migu, qianqian

    patches = []

    def set_value(obj, name, value):
        patches.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    if mode == "mp3_320":
        for mod in (neteaseutils, netease):
            set_value(mod, "MUSIC_QUALITIES", ["exhigh"])
        for mod in (kugouutils, kugou):
            set_value(mod, "MUSIC_QUALITIES", ("320",))
        set_value(kuwo.KuwoMusicClient, "MUSIC_QUALITIES", [(320, "mp3")])
        set_value(migu.MiguMusicClient, "MUSIC_QUALITIES", {"HQ": "mp3"})
        set_value(qianqian.QianqianMusicClient, "MUSIC_QUALITIES", ["320"])
        set_value(qqutils.SongFileType.SORTED_QUALITIES, "_value_",
                  [("M800", ".mp3"), ("M500", ".mp3")])
    elif mode == "mp3_128":
        for mod in (neteaseutils, netease):
            set_value(mod, "MUSIC_QUALITIES", ["standard"])
        for mod in (kugouutils, kugou):
            set_value(mod, "MUSIC_QUALITIES", ("128",))
        set_value(kuwo.KuwoMusicClient, "MUSIC_QUALITIES", [(320, "mp3")])
        set_value(migu.MiguMusicClient, "MUSIC_QUALITIES", {"LQ": "mp3"})
        set_value(qianqian.QianqianMusicClient, "MUSIC_QUALITIES", ["128"])
        set_value(qqutils.SongFileType.SORTED_QUALITIES, "_value_",
                  [("M500", ".mp3")])
    return patches


def restore_quality_patch(patches):
    for obj, name, value in reversed(patches):
        setattr(obj, name, value)


def read_audio_tags(path):
    """Read (title, artist, album) from a local audio file's metadata."""
    try:
        from mutagen import File as MutagenFile
        mf = MutagenFile(path)
        if mf is None or mf.tags is None:
            return "", "", ""
        tags = mf.tags

        def first(keys):
            for key in keys:
                val = tags.get(key)
                if isinstance(val, (list, tuple)):
                    val = val[0] if val else None
                if val is not None and str(val).strip():
                    return str(val).strip()
            return ""

        return (
            first(["TIT2", "title", "\xa9nam"]),
            first(["TPE1", "artist", "\xa9ART", "TPE2"]),
            first(["TALB", "album", "\xa9alb"]),
        )
    except Exception:
        return "", "", ""


def write_audio_tags(path, title="", artist="", album="", cover_bytes=None):
    """Best-effort write of title/artist/album/cover tags to a local audio file."""
    if not (title or artist or album or cover_bytes):
        return
    try:
        from mutagen import File as MutagenFile
        mf = MutagenFile(path, easy=True)
        if mf is None:
            return
        if mf.tags is None:
            mf.add_tags()
        if title:
            mf.tags["title"] = title
        if artist:
            mf.tags["artist"] = artist
        if album:
            mf.tags["album"] = album
        mf.save()
    except Exception:
        pass
    if cover_bytes:
        try:
            from mutagen.id3 import ID3, APIC
            try:
                tags = ID3(path)
            except Exception:
                tags = ID3()
            tags.delall("APIC")
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3,
                          desc="Cover", data=cover_bytes))
            tags.save(path, v2_version=3)
        except Exception:
            pass


class MetadataLookupWorker(QThread):
    """后台按歌名/歌手查询歌手、专辑与封面地址。"""

    found = pyqtSignal(int, str, str, str)  # index, artist, album, cover_url

    def __init__(self, index, title, singer="", parent=None):
        super().__init__(parent)
        self.index = index
        self.title = (title or "").strip()
        self.singer = (singer or "").strip()

    def run(self):
        if not self.title:
            return
        try:
            term = f"{self.singer} {self.title}".strip() if self.singer else self.title
            resp = requests.get(
                "https://itunes.apple.com/search",
                params={"term": term, "entity": "song", "limit": 10, "country": "tw"},
                timeout=8,
            )
            resp.raise_for_status()
            results = resp.json().get("results") or []
            needle = self.title.lower().replace(" ", "")
            exact = None
            for r in results:
                track = (r.get("trackName") or "").lower().replace(" ", "")
                artist = (r.get("artistName") or "").strip()
                if artist and (needle == track or needle in track or track in needle):
                    exact = r
                    break
            r = exact or (results[0] if results else None)
            if r and r.get("artistName"):
                art = (r.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
                self.found.emit(self.index, r["artistName"].strip(),
                                (r.get("collectionName") or "").strip(), art)
        except Exception:
            pass


class CoverFetchWorker(QThread):
    """后台下载专辑封面图片。"""

    cover = pyqtSignal(bytes)

    def __init__(self, url, parent=None):
        super().__init__(parent)
        self.url = url

    def run(self):
        try:
            resp = requests.get(self.url, timeout=10)
            resp.raise_for_status()
            data = resp.content
            if data and len(data) > 100:
                self.cover.emit(data)
        except Exception:
            pass


class LyricSearchWorker(QThread):
    """后台按歌名/歌手搜索同步歌词：网易云优先（华语最全），再退回 LRCLIB 等。"""

    found = pyqtSignal(str)
    failed = pyqtSignal()
    _INVALID = {"NULL", "None", "null", "none", ""}

    def __init__(self, title, singer="", parent=None):
        super().__init__(parent)
        self.title = title
        self.singer = singer or ""

    @staticmethod
    def _clean(text):
        return re.sub(r"[（(【\[].*?[）)】\]]", "", str(text or "")).strip()

    @staticmethod
    def _valid(lyric):
        text = (lyric or "").strip()
        return bool(text) and text not in LyricSearchWorker._INVALID and "纯音乐" not in text[:30]

    def _search_netease(self, title, singer):
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36",
            "Referer": "https://music.163.com",
        }
        keyword = f"{singer} {title}".strip() if singer else title
        resp = requests.post(
            "https://music.163.com/api/search/get",
            data={"s": keyword, "type": 1, "offset": 0, "limit": 6},
            headers=headers, timeout=5)
        songs = (resp.json().get("result") or {}).get("songs") or []
        clean_title = self._clean(title).lower()
        for song in songs[:4]:
            lrc_resp = requests.get(
                "https://music.163.com/api/song/lyric",
                params={"id": song.get("id"), "lv": 1, "kv": 1, "tv": -1},
                headers=headers, timeout=5)
            lyric = ((lrc_resp.json().get("lrc") or {}).get("lyric") or "").strip()
            name = self._clean(song.get("name", "")).lower()
            # Avoid obviously mismatched tracks (e.g. unrelated cover)
            if self._valid(lyric) and (not clean_title or clean_title in name or name in clean_title):
                return lyric
        return ""

    def run(self):
        title = self._clean(self.title)
        singer = self._clean(self.singer)
        # 1) 网易云音乐：华语歌曲覆盖最全，带同步时间轴
        try:
            lyric = self._search_netease(title, singer)
            if self._valid(lyric):
                self.found.emit(lyric)
                return
        except Exception:
            pass
        # 2) LRCLIB：海外/双语同步歌词
        try:
            from musicdl.modules.utils.lyric import LyricSearchClient
            _, lyric = LyricSearchClient.searchbylrclibapis(
                track_name=title, artist_name=singer)
            if self._valid(lyric):
                self.found.emit(lyric)
                return
        except Exception:
            pass
        # 3) 其它公开歌词 API 兜底
        try:
            from musicdl.modules.utils.lyric import LyricSearchClient
            _, lyric = LyricSearchClient().search(
                track_name=title, artist_name=singer,
                allowed_lyric_apis=("searchbylyricsovhapiv1", "searchbyhappiapiv1",
                                    "searchbymusixmatchapi"))
            if self._valid(lyric):
                self.found.emit(lyric)
                return
        except Exception:
            pass
        self.failed.emit()


class SearchWorker(QThread):
    source_result = pyqtSignal(str, list)
    source_done = pyqtSignal(str, int, str)
    finished_all = pyqtSignal()
    stopped = pyqtSignal()

    def __init__(self, sources, keyword, quality):
        super().__init__()
        self.sources = sources
        self.keyword = keyword
        self.quality = quality
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        patches = apply_quality_patch(self.quality)
        try:
            cfg = {src: {"search_size_per_source": 3} for src in self.sources}
            client = musicdl.MusicClient(music_sources=self.sources,
                                         init_music_clients_cfg=cfg)

            def search_one(src):
                if self._stop:
                    return src, [], ""
                try:
                    mc = client.music_clients[src]
                    songs = mc.search(
                        keyword=self.keyword,
                        num_threadings=client.clients_threadings[src],
                        request_overrides=client.requests_overrides[src],
                        rule=client.search_rules[src],
                    )
                    return src, list(songs or []), ""
                except Exception as exc:
                    return src, [], str(exc)[:160]

            pool = ThreadPoolExecutor(max_workers=min(len(self.sources), 6))
            try:
                futures = [pool.submit(search_one, src) for src in self.sources]
                for fut in as_completed(futures):
                    if self._stop:
                        break
                    src, songs, err = fut.result()
                    self.source_result.emit(src, songs)
                    self.source_done.emit(src, len(songs), err)
            finally:
                pool.shutdown(wait=not self._stop, cancel_futures=True)
            (self.stopped if self._stop else self.finished_all).emit()
        finally:
            restore_quality_patch(patches)


class DownloadWorker(QThread):
    progress = pyqtSignal(int)
    progress_detail = pyqtSignal(int, int, int)  # percent, downloaded bytes, total bytes
    finished_download = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, song, download_dir=None):
        super().__init__()
        self.song = song
        self.download_dir = download_dir or get_download_dir()

    def run(self):
        save_path = None
        try:
            song = self.song
            url = song.get("download_url")
            if not isinstance(url, str) or not url.startswith("http"):
                raise RuntimeError("该音源未提供可直接下载的链接，可能需要额外解密工具或该平台暂不支持。")

            headers = song.get("default_download_headers") or {}
            cookies = song.get("default_download_cookies") or {}
            os.makedirs(self.download_dir, exist_ok=True)
            song.work_dir = self.download_dir
            song._save_path = None
            save_path = song.save_path

            with requests.get(url, headers=headers, cookies=cookies, stream=True,
                              verify=False, timeout=60) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                done = 0
                with open(save_path, "wb") as fp:
                    for chunk in resp.iter_content(chunk_size=1024 * 64):
                        if not chunk:
                            continue
                        fp.write(chunk)
                        done += len(chunk)
                        if total:
                            pct = min(100, int(done / total * 100))
                            self.progress.emit(pct)
                            self.progress_detail.emit(pct, done, total)
            if total and done < total:
                raise RuntimeError(f"下载不完整（{done}/{total} 字节），请换音源重试")
            with open(save_path, "rb") as fp:
                head = fp.read(64)
            if len(head) < 16 or head.lstrip()[:16].lower().startswith(
                    (b"<html", b"<!doctype", b"<?xml", b"{\"code\"")):
                raise RuntimeError("下载内容不是音频文件，请换音源重试")
            try:
                from mutagen import File as MutagenFile
                mf = MutagenFile(save_path)
                if mf is None or not getattr(mf, "info", None) or mf.info.length <= 0:
                    raise RuntimeError("音频文件损坏或格式不受支持，请换音源重试")
            except ImportError:
                pass
            self.progress.emit(100)
            self.progress_detail.emit(100, done, total)
            self.finished_download.emit(save_path)
        except Exception as exc:
            if save_path and os.path.isfile(save_path):
                try:
                    os.remove(save_path)
                except Exception:
                    pass
            self.failed.emit(str(exc))


def version_tuple(v):
    nums = re.findall(r"\d+", v or "")
    if not nums:
        return (0, 0.0)
    # 版本号按小数语义比较：1.0 < 1.05 < 1.1
    return (int(nums[0]), float("0." + "".join(nums[1:])) if len(nums) > 1 else 0.0)


class SettingsDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.app = parent
        self.setWindowTitle(f"{APP_NAME} · 设置")
        self.setMinimumSize(560, 480)
        self.resize(600, 440)

        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(14)

        v.addWidget(QLabel("设置", objectName="dlg_title"))
        tabs = QTabWidget()
        tabs.addTab(self.build_update_tab(), "更新")
        tabs.addTab(self.build_ui_tab(), "UI")
        tabs.addTab(self.build_download_tab(), "下载目录")
        v.addWidget(tabs, 1)

        row = QHBoxLayout()
        row.addStretch()
        close_btn = QPushButton("关闭", objectName="primary")
        close_btn.setFixedWidth(100)
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        v.addLayout(row)

    def build_update_tab(self):
        w = QWidget()
        h = QHBoxLayout(w)
        gap = 28
        h.setContentsMargins(gap, 16, gap, 16)
        h.setSpacing(gap)
        left = QVBoxLayout()
        left.setSpacing(8)
        left.addWidget(QLabel(f"{APP_NAME}  v{APP_VERSION}", objectName="section"))
        left.addWidget(QLabel(f"内置内核：musicdl {CORE_VERSION}", objectName="status"))
        left.addWidget(QLabel("检查上游项目是否发布了新版本：", objectName="hint"))
        left.addStretch()
        self.check_btn = QPushButton("检查更新", objectName="primary")
        self.check_btn.setFixedSize(120, 40)
        self.check_btn.clicked.connect(self.check_update)
        left.addWidget(self.check_btn, alignment=Qt.AlignLeft)
        left.addSpacing(61)
        h.addLayout(left, 1)
        h.addLayout(self.app._build_bilibili_qr_box(
            size=186, with_label=True, align=Qt.AlignTop), 0)
        return w

    def check_update(self):
        self.check_btn.setEnabled(False)
        self.check_btn.setText("检查中...")
        try:
            requests.get(LATEST_API, timeout=3,
                         headers={"Accept": "application/vnd.github+json"})
        except Exception:
            pass
        self.check_btn.setEnabled(True)
        self.check_btn.setText("检查更新")

    def build_ui_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(22, 20, 22, 20)
        v.setSpacing(14)

        def combo_row(label, items, current):
            row = QHBoxLayout()
            row.addWidget(QLabel(label, objectName="section"))
            cb = QComboBox(objectName="setting")
            for text, value in items:
                cb.addItem(text, value)
            idx = cb.findData(current)
            if idx >= 0:
                cb.setCurrentIndex(idx)
            cb.setFixedWidth(200)
            row.addWidget(cb)
            row.addStretch()
            v.addLayout(row)
            return cb

        self.theme_combo = combo_row("主题配色", THEME_LABELS, CONFIG["theme"])
        self.theme_combo.currentIndexChanged.connect(self.on_ui_changed)
        self.font_combo = combo_row("界面字号", [("紧凑", 9), ("标准", 10), ("偏大", 12)],
                                    int(CONFIG["font_size"]))
        self.font_combo.currentIndexChanged.connect(self.on_ui_changed)
        self.row_combo = combo_row("表格行高", [("紧凑", 36), ("标准", 42), ("宽松", 52)],
                                   int(CONFIG["row_height"]))
        self.row_combo.currentIndexChanged.connect(self.on_ui_changed)
        v.addWidget(QLabel("修改后即时生效并自动保存", objectName="hint"))
        v.addStretch()
        return w

    def on_ui_changed(self):
        CONFIG["theme"] = self.theme_combo.currentData() or "feimao"
        CONFIG["font_size"] = int(self.font_combo.currentData() or 10)
        CONFIG["row_height"] = int(self.row_combo.currentData() or 42)
        save_config()
        self.app.apply_settings()
        self.app.rebuild_ui()

    def build_download_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(22, 20, 22, 20)
        v.setSpacing(12)
        v.addWidget(QLabel("下载文件保存位置", objectName="section"))
        self.path_edit = QLineEdit(get_download_dir(), objectName="setting")
        self.path_edit.setReadOnly(True)
        v.addWidget(self.path_edit)
        row = QHBoxLayout()
        browse_btn = QPushButton("浏览...", objectName="primary")
        browse_btn.clicked.connect(self.browse_dir)
        open_btn = QPushButton("打开目录", objectName="ghost")
        open_btn.clicked.connect(self.open_dir)
        reset_btn = QPushButton("恢复默认", objectName="ghost")
        reset_btn.clicked.connect(self.reset_dir)
        row.addWidget(browse_btn)
        row.addWidget(open_btn)
        row.addWidget(reset_btn)
        row.addStretch()
        v.addLayout(row)
        v.addWidget(QLabel("修改后自动保存，下载时会直接存入该目录", objectName="hint"))
        v.addStretch()
        return w

    def browse_dir(self):
        chosen = QFileDialog.getExistingDirectory(self, "选择下载目录", get_download_dir())
        if chosen:
            CONFIG["download_dir"] = chosen
            save_config()
            self.path_edit.setText(chosen)
            self.app.set_status(f"下载目录已改为：{chosen}")

    def open_dir(self):
        path = get_download_dir()
        os.makedirs(path, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def reset_dir(self):
        CONFIG["download_dir"] = DEFAULT_DOWNLOAD_DIR
        save_config()
        self.path_edit.setText(DEFAULT_DOWNLOAD_DIR)
        self.app.set_status(f"下载目录已恢复默认：{DEFAULT_DOWNLOAD_DIR}")


class IconButton(QPushButton):
    """Icon-only flat transport button; vector drawn to stay crisp on any theme."""

    def __init__(self, kind, parent=None, objectName=None):
        super().__init__(parent)
        if objectName:
            self.setObjectName(objectName)
        self.kind = kind
        self.setCursor(QCursor(Qt.PointingHandCursor))

    def set_icon_kind(self, kind):
        self.kind = kind
        self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange):
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        override = self.property("icon_color")
        color = QColor(override) if override else self.palette().color(QPalette.WindowText)
        p.setBrush(color)
        p.setPen(Qt.NoPen)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self.kind == "play":
            path = QPainterPath()
            path.moveTo(cx - 4, cy - 8)
            path.lineTo(cx + 7, cy)
            path.lineTo(cx - 4, cy + 8)
            path.closeSubpath()
            p.drawPath(path)
        elif self.kind == "pause":
            p.drawRect(int(cx) - 6, int(cy) - 7, 4, 14)
            p.drawRect(int(cx) + 2, int(cy) - 7, 4, 14)
        elif self.kind in ("prev", "next"):
            sign = -1 if self.kind == "prev" else 1
            p.drawRect(int(cx) + sign * 8 - 2, int(cy) - 7, 3, 14)
            path = QPainterPath()
            path.moveTo(cx + sign * 4, cy)
            path.lineTo(cx - sign * 4, cy - 6)
            path.lineTo(cx - sign * 4, cy + 6)
            path.closeSubpath()
            p.drawPath(path)
        p.end()


class EqualSplitter(QWidget):
    """Fixed 50/50 split container; children cannot be dragged or resized by the user."""
    GAP = 10

    def __init__(self, left, right, parent=None):
        super().__init__(parent)
        self.left = left
        self.right = right
        left.setParent(self)
        right.setParent(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w, h = self.width(), self.height()
        half = (w - self.GAP) // 2
        self.left.setGeometry(0, 0, half, h)
        self.right.setGeometry(half + self.GAP, 0, w - half - self.GAP, h)

    def sizeHint(self):
        return QSize(1060, 560)

    def minimumSizeHint(self):
        return QSize(600, 400)


class VinylCover(QWidget):
    """黑胶唱片封面：圆形封面 + 唱片纹理，播放时缓慢旋转；点击更换当前歌曲封面。"""

    clicked = pyqtSignal()

    def __init__(self, size=220, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self._angle = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._spin = False
        self.cover_pixmap = None
        self._press_pos = None
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setToolTip("点击更换当前歌曲封面")

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press_pos = event.pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            start = getattr(self, "_press_pos", None)
            if start is not None and (event.pos() - start).manhattanLength() < 8:
                self.clicked.emit()
            self._press_pos = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def set_cover(self, pixmap):
        self.cover_pixmap = pixmap
        self.update()

    def set_spinning(self, on):
        if on == self._spin:
            return
        self._spin = on
        if on:
            self._timer.start(40)
        else:
            self._timer.stop()

    def _tick(self):
        self._angle = (self._angle + 1.2) % 360
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = self.width() / 2.0
        r = c - 4
        # 唱片主体
        p.save()
        p.translate(c, c)
        p.rotate(self._angle)
        disc = QColor("#1B1B22")
        p.setBrush(disc)
        p.setPen(QColor(255, 255, 255, 26))
        p.drawEllipse(int(-r), int(-r), int(r * 2), int(r * 2))
        # 唱片纹理（同心圆）—— 多圈细白线，模拟黑胶沟槽
        for i in range(1, 16):
            rr = r * (0.35 + i * 0.04)
            p.setPen(QColor(255, 255, 255, 18))
            p.drawEllipse(int(-rr), int(-rr), int(rr * 2), int(rr * 2))
        # 中心标签
        label_r = r * 0.38
        p.setBrush(QColor("#F28C38"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(int(-label_r), int(-label_r), int(label_r * 2), int(label_r * 2))
        # 封面（裁剪为圆形）
        if self.cover_pixmap and not self.cover_pixmap.isNull():
            pm = self.cover_pixmap.scaled(int(r * 1.3), int(r * 1.3),
                                          Qt.KeepAspectRatio, Qt.SmoothTransformation)
            path = QPainterPath()
            path.addEllipse(-r * 0.62, -r * 0.62, r * 1.24, r * 1.24)
            p.setClipPath(path)
            p.drawPixmap(int(-pm.width() / 2), int(-pm.height() / 2), pm)
        else:
            # 无封面时画一个音符占位
            p.setPen(QColor("#FFFFFF"))
            f = QFont("Segoe UI", int(r * 0.5))
            p.setFont(f)
            p.drawText(-r, -r // 2, r * 2, r, Qt.AlignCenter, "♪")
        p.restore()
        # 高光
        grad = QPainterPath()
        grad.addEllipse(-r, -r, r * 2, r * 2)
        p.setPen(Qt.NoPen)
        p.end()


class PlaylistToggleButton(QPushButton):
    """右下角播放队列按钮：三条横线图标，点击展开/收起播放列表面板。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(36, 36)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setFlat(True)
        self.setToolTip("播放队列")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx = self.width() / 2
        cy = self.height() / 2
        color = self.palette().color(QPalette.WindowText)
        p.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap))
        for dy in (-5, 0, 5):
            p.drawLine(int(cx - 8), int(cy + dy), int(cx + 6), int(cy + dy))
        # Small arrow at right of lines
        p.drawLine(int(cx + 4), int(cy - 6), int(cx + 9), int(cy))
        p.drawLine(int(cx + 4), int(cy + 6), int(cx + 9), int(cy))
        p.end()


class SpeakerButton(QPushButton):
    """线条风格喇叭图标按钮，图标直接绘制在按钮上，不会被 QSS 背景覆盖。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(36, 36)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setFlat(True)

    def setMuted(self, muted):
        self._muted = muted
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx = self.width() / 2
        cy = self.height() / 2
        color = self.palette().color(QPalette.WindowText)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

        # Outline speaker: small box + flared cone
        path = QPainterPath()
        path.moveTo(cx - 9, cy - 3)
        path.lineTo(cx - 6, cy - 3)
        path.lineTo(cx + 1, cy - 9)
        path.lineTo(cx + 1, cy + 9)
        path.lineTo(cx - 6, cy + 3)
        path.lineTo(cx - 9, cy + 3)
        path.closeSubpath()
        p.drawPath(path)

        if getattr(self, "_muted", False):
            p.drawLine(int(cx + 4), int(cy - 5), int(cx + 11), int(cy + 5))
        else:
            for r in (4, 7):
                rect = QRectF(cx + 1 - r, cy - r, r * 2, r * 2)
                p.drawArc(rect, -40 * 16, 80 * 16)
        p.end()


class VolumeControl(QWidget):
    """喇叭图标 + 内联水平音量滑块。"""

    def __init__(self, initial_value=70, parent=None):
        super().__init__(parent)

        # Speaker icon button (click to toggle mute)
        self._btn = SpeakerButton(self)
        self._btn.clicked.connect(self._toggle_mute)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._btn)

        # Inline horizontal slider (always visible, no popup)
        self.slider = QSlider(Qt.Horizontal, objectName="volume")
        self.slider.setRange(0, 100)
        self.slider.setValue(initial_value)
        self.slider.setFixedWidth(80)
        self.slider.valueChanged.connect(self._on_value_changed)
        layout.addWidget(self.slider)

        self._btn.setMuted(initial_value == 0)

        # Kept for on_volume_changed compatibility
        self.label = QLabel(str(initial_value), objectName="time")
        self.label.setVisible(False)

    def _on_value_changed(self, val):
        self._btn.setMuted(val == 0)
        self.update()

    def _toggle_mute(self):
        if self.slider.value() > 0:
            self._prev_vol = self.slider.value()
            self.slider.setValue(0)
        else:
            self.slider.setValue(getattr(self, "_prev_vol", 70))

    def value(self):
        return self.slider.value()

    def setValue(self, val):
        self.slider.setValue(val)
        self.label.setText(str(val))


class LoopTip(QFrame):
    """切换播放模式时上方弹出的白色气泡提示。"""

    def __init__(self, text, parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._text = text
        font = QFont("Microsoft YaHei UI", 9, QFont.Bold)
        self.setFixedSize(QFontMetrics(font).width(text) + 22, 32)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(0, 0, self.width(), self.height() - 6, 7, 7)
        cx = self.width() / 2
        p.drawPolygon(QPolygonF([
            QPointF(cx - 5, self.height() - 6),
            QPointF(cx + 5, self.height() - 6),
            QPointF(cx, self.height()),
        ]))
        p.setPen(QColor("#3B2418"))
        p.setFont(QFont("Microsoft YaHei UI", 9, QFont.Bold))
        p.drawText(QRectF(0, 0, self.width(), self.height() - 6), Qt.AlignCenter, self._text)


class LoopButton(QPushButton):
    """自绘循环模式图标：列表循环 / 单曲循环 / 顺序播放 / 随机播放。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("loop_btn")
        self.setFixedSize(30, 30)
        self.setToolTip("播放模式（点击切换）")
        self._mode = QMediaPlaylist.Loop
        self._tip = None

    def set_mode(self, mode):
        self._mode = mode
        self.update()

    def show_tip(self, text):
        if self._tip is not None:
            self._tip.hide()
        tip = LoopTip(text, self)
        pos = self.mapToGlobal(QPoint((self.width() - tip.width()) // 2, -tip.height() - 8))
        tip.move(pos)
        tip.show()
        self._tip = tip
        QTimer.singleShot(2500, tip.hide)

    def _icon_color(self):
        theme = THEMES.get(CONFIG.get("theme", "feimao"), THEMES["feimao"])
        return QColor(theme["accent"] if self.underMouse() else theme["subtitle"])

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        color = self._icon_color()
        p.setPen(QPen(color, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        w, h = self.width(), self.height()
        mode = self._mode
        if mode in (QMediaPlaylist.Loop, QMediaPlaylist.CurrentItemInLoop):
            ring = QRectF(5, 6, w - 10, h - 12)
            p.drawArc(ring, 195 * 16, 145 * 16)
            p.drawArc(ring, 15 * 16, 145 * 16)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawPolygon(QPolygonF([
                QPointF(w - 6, 11), QPointF(w - 11, 10), QPointF(w - 8, 6)]))
            p.drawPolygon(QPolygonF([
                QPointF(6, h - 11), QPointF(11, h - 10), QPointF(8, h - 6)]))
            if mode == QMediaPlaylist.CurrentItemInLoop:
                p.setPen(color)
                p.setFont(QFont("Segoe UI", 7, QFont.Bold))
                p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, "1")
        elif mode == QMediaPlaylist.Sequential:
            p.drawLine(6, h // 2, w - 9, h // 2)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawPolygon(QPolygonF([
                QPointF(w - 5, h / 2), QPointF(w - 11, h / 2 - 4), QPointF(w - 11, h / 2 + 4)]))
        else:
            p.drawLine(6, 9, w - 10, h - 9)
            p.drawLine(6, h - 9, w - 10, 9)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawPolygon(QPolygonF([
                QPointF(w - 5, h - 9), QPointF(w - 11, h - 9), QPointF(w - 9, h - 14)]))
            p.drawPolygon(QPolygonF([
                QPointF(w - 5, 9), QPointF(w - 11, 9), QPointF(w - 9, 14)]))


class ClickableLabel(QLabel):
    """可点击的标签，用于顶部当前歌曲信息。"""

    clicked = pyqtSignal()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


def parse_song_drag_indexes(text):
    """Parse single or multiple dragged song indexes from QMimeData text."""
    if not text or not text.startswith("feimao-song-index:"):
        return []
    raw = text.split(":", 1)[1]
    try:
        return [int(x) for x in raw.split(",") if x.strip().isdigit()]
    except ValueError:
        return []


class PlaylistItemWidget(QWidget):
    """播放列表单项：封面缩略图 + 歌名 + 歌手 + 移除按钮。"""

    clicked = pyqtSignal()
    cover_clicked = pyqtSignal()
    dot_clicked = pyqtSignal()

    def __init__(self, title, singer, cover_pixmap=None, album="", on_delete=None,
                 song_index=None, on_drop_song=None, drop_folder=None,
                 get_drag_indexes=None, on_select_range=None, on_select_start=None,
                 on_drag_begin=None, parent=None):
        super().__init__(parent)
        self._song_index = song_index
        self._drag_start = None
        self._drag_selected = set()
        self._on_drop_song = on_drop_song
        self._drop_folder = drop_folder
        self._folder = drop_folder
        self._get_drag_indexes = get_drag_indexes
        self._on_select_range = on_select_range
        self._on_select_start = on_select_start
        self._on_drag_begin = on_drag_begin
        self._hover = False
        if on_drop_song is not None:
            self.setAcceptDrops(True)
        self.setFixedHeight(84)
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 4, 8, 4)
        h.setSpacing(10)
        # 左侧圆形选择点占位（未选中空心，选中绿色实心）
        h.addSpacing(22)

        # Cover thumbnail (small rounded square); click to replace this song's cover
        cover_label = QLabel()
        cover_label.setFixedSize(52, 52)
        cover_label.setAlignment(Qt.AlignCenter)
        cover_label.setCursor(QCursor(Qt.PointingHandCursor))
        cover_label.setToolTip("点击更换封面")
        self._cover_label = cover_label
        if cover_pixmap and not cover_pixmap.isNull():
            cover_label.setPixmap(cover_pixmap.scaled(
                48, 48, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            cover_label.setText("♪")
            cover_label.setStyleSheet("color: #888; font-size: 20px;")
        h.addWidget(cover_label)

        # Text info
        text_v = QVBoxLayout()
        text_v.setContentsMargins(0, 0, 0, 0)
        text_v.setSpacing(0)
        title_lbl = QLabel(title)
        title_lbl.setObjectName("pl_item_title")
        title_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        title_lbl.setFixedHeight(22)
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 500; color: #000000;")
        self._title_label = title_lbl
        sub = str(singer or album or "").strip()
        singer_lbl = QLabel(sub)
        singer_lbl.setObjectName("pl_item_singer")
        singer_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        singer_lbl.setFixedHeight(20)
        singer_lbl.setStyleSheet("font-size: 14px; color: #000000;")
        self._singer_label = singer_lbl
        text_v.addSpacing(15)
        text_v.addWidget(title_lbl)
        if sub:
            text_v.addWidget(singer_lbl)
        text_v.addStretch(1)
        h.addLayout(text_v, 1)
        h.setAlignment(text_v, Qt.AlignTop)

        del_btn = QPushButton("×", objectName="pl_del_btn")
        del_btn.setToolTip("从播放列表移除")
        del_btn.setCursor(QCursor(Qt.PointingHandCursor))
        if on_delete:
            del_btn.clicked.connect(on_delete)
        h.addWidget(del_btn)

    def _widget_under_cursor(self, global_pos):
        viewport = self.parentWidget()
        if viewport is None:
            return None
        lw = viewport.parentWidget()
        if lw is None:
            return None
        li = lw.itemAt(viewport.mapFromGlobal(global_pos))
        if li is None:
            return None
        return lw.itemWidget(li)

    def _is_dot_area(self, pos):
        return 4 <= pos.x() <= 32 and abs(pos.y() - self.height() / 2) <= 16

    def _is_text_area(self, pos):
        for lbl in (getattr(self, "_title_label", None), getattr(self, "_singer_label", None)):
            if lbl is not None and lbl.geometry().contains(pos):
                return True
        return False

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_start = event.pos()
            self._dragging = False
            self._range_dragged = False
            self._dot_pressed = self._is_dot_area(event.pos())
            # 普通点击只播放，不改动已固定的选择；Shift/Ctrl 点击才做范围/多选
            mods = event.modifiers()
            if (not self._dot_pressed and self._song_index is not None
                    and self._on_select_start
                    and (mods & (Qt.ShiftModifier | Qt.ControlModifier))):
                self._on_select_start(self._song_index)
            # 记录按下瞬间已选中的歌曲，避免拖动途中范围选择污染拖拽内容
            if self._dot_pressed:
                self._drag_selected = {self._song_index}
            else:
                self._drag_selected = set(self._get_drag_indexes()) if self._get_drag_indexes else set()
            # Accept press so Qt grabs the mouse for this row; then all
            # subsequent mouse moves (up or down) are delivered here.
            event.accept()
            return
        if event.button() == Qt.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (event.buttons() & Qt.LeftButton and self._song_index is not None
                and self._drag_start is not None
                and (event.pos() - self._drag_start).manhattanLength()
                >= QApplication.startDragDistance()):
            target = self._widget_under_cursor(event.globalPos())
            moving_to_folder = isinstance(target, LibraryFolderHeader) or (
                isinstance(target, PlaylistItemWidget)
                and target._folder != self._folder
                and target._song_index != self._song_index)
            if moving_to_folder:
                checked = sorted(self._drag_selected)
                if self._song_index not in checked or not checked:
                    checked = [self._song_index]
                if self._on_drag_begin:
                    self._on_drag_begin(sorted(self._drag_selected))
                payload = ",".join(str(i) for i in checked)
                self._dragging = True
                drag = QDrag(self)
                mime = QMimeData()
                mime.setText(f"feimao-song-index:{payload}")
                drag.setMimeData(mime)
                drag.exec_(Qt.MoveAction)
                self._drag_start = None
                self._dragging = False
                event.accept()
                return
            # Hold left button and drag over songs in the same folder: range-select
            if isinstance(target, PlaylistItemWidget) and target._song_index is not None:
                if self._on_select_range:
                    self._on_select_range(
                        target._song_index, bool(event.modifiers() & Qt.ControlModifier))
                    self._range_dragged = True
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            start = getattr(self, "_drag_start", None)
            if (not getattr(self, "_dragging", False)
                    and not getattr(self, "_range_dragged", False)
                    and start is not None):
                mods = event.modifiers()
                short_click = (event.pos() - start).manhattanLength() < 8
                if (not (mods & (Qt.ShiftModifier | Qt.ControlModifier))
                        and short_click
                        and (getattr(self, "_dot_pressed", False)
                             or self._is_text_area(start))):
                    self.dot_clicked.emit()
                elif not (mods & Qt.ShiftModifier):
                    cover = getattr(self, "_cover_label", None)
                    if cover is not None and cover.geometry().contains(start) and short_click:
                        self.cover_clicked.emit()
                    else:
                        self.clicked.emit()
            self._drag_start = None
            self._dot_pressed = False
            self._range_dragged = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def dragEnterEvent(self, event):
        text = event.mimeData().text() if event.mimeData().hasText() else ""
        if parse_song_drag_indexes(text) and self._on_drop_song is not None:
            event.acceptProposedAction()
            self._hover = True
            self.update()

    def dragMoveEvent(self, event):
        text = event.mimeData().text() if event.mimeData().hasText() else ""
        if parse_song_drag_indexes(text) and self._on_drop_song is not None:
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._hover = False
        self.update()

    def dropEvent(self, event):
        text = event.mimeData().text() if event.mimeData().hasText() else ""
        indexes = parse_song_drag_indexes(text)
        if indexes and self._on_drop_song is not None:
            self._on_drop_song(indexes, self._drop_folder)
            event.acceptProposedAction()
        self._hover = False
        self.update()

    def paintEvent(self, event):
        """Draw selection / drop highlight background and the circular select dot."""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = self.rect()
        if self.property("selected") or self.property("range_selected") or self._hover:
            if self._hover:
                color, alpha = QColor("#000000"), 28
            elif self.property("range_selected"):
                color, alpha = QColor("#000000"), 16
            else:
                color, alpha = QColor("#FFFFFF"), 14
            color.setAlpha(alpha)
            p.setBrush(color)
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(rect.adjusted(4, 1, -4, -1), 8, 8)
        checked = bool(self.property("range_selected"))
        if checked:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#22C55E"))
        else:
            p.setPen(QPen(QColor("#B8AFA5"), 2))
            p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPoint(18, rect.center().y()), 6, 6)
        p.end()
        super().paintEvent(event)


class FolderPlayButton(QPushButton):
    """歌库夹播放键：橙色圆形 + 居中白色三角。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(24, 24)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self._hover = False

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = self.rect()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#DF761E" if self._hover else "#F28C38"))
        p.drawEllipse(rect.adjusted(1, 1, -1, -1))
        # 三角形左侧面积偏大，向右下做视觉补偿使重心落在圆心
        cx, cy = rect.center().x() + 1.5, rect.center().y() + 1.0
        tri = QPainterPath()
        tri.moveTo(cx - 3, cy - 6)
        tri.lineTo(cx + 5, cy)
        tri.lineTo(cx - 3, cy + 6)
        tri.closeSubpath()
        p.setBrush(QColor("#FFFFFF"))
        p.drawPath(tri)


class LibraryFolderHeader(QFrame):
    """歌库夹分组头：可折叠、播放夹内歌曲、接收拖拽进来的歌曲。"""

    def __init__(self, name, count, on_drop_song, on_delete=None, on_toggle=None,
                 on_play=None, collapsed=False, drop_target=None,
                 parent=None):
        super().__init__(parent)
        self.folder_name = name
        self._drop_target = name if drop_target is None else drop_target
        self.setAcceptDrops(True)
        self.setFixedHeight(40)
        self._on_drop_song = on_drop_song
        self._on_toggle = on_toggle
        self._hover = False
        h = QHBoxLayout(self)
        h.setContentsMargins(6, 2, 8, 2)
        h.setSpacing(0)
        if on_play:
            play_btn = FolderPlayButton()
            play_btn.setToolTip("只播放该歌库夹内的歌曲")
            play_btn.clicked.connect(lambda _checked=False, cb=on_play: cb())
            h.addWidget(play_btn)
            h.addSpacing(14)
        icon_lbl = QLabel("📁")
        icon_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        h.addWidget(icon_lbl)
        h.addSpacing(11)
        lbl = QLabel(f"{name} ({count} 首)", objectName="hint")
        lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        h.addWidget(lbl)
        h.addStretch()
        if on_delete:
            del_btn = QPushButton("×", objectName="pl_del_btn")
            del_btn.setToolTip("删除歌库夹（歌曲移到未分类）")
            del_btn.clicked.connect(lambda _checked=False, cb=on_delete: cb())
            h.addWidget(del_btn)

    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.LeftButton and self._on_toggle
                and self.childAt(event.pos()) is None):
            self._on_toggle()
        super().mouseReleaseEvent(event)

    def dragEnterEvent(self, event):
        text = event.mimeData().text() if event.mimeData().hasText() else ""
        if parse_song_drag_indexes(text):
            event.acceptProposedAction()
            self._hover = True
            self.update()

    def dragMoveEvent(self, event):
        text = event.mimeData().text() if event.mimeData().hasText() else ""
        if parse_song_drag_indexes(text):
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._hover = False
        self.update()

    def dropEvent(self, event):
        text = event.mimeData().text() if event.mimeData().hasText() else ""
        indexes = parse_song_drag_indexes(text)
        if indexes:
            self._on_drop_song(indexes, self._drop_target)
            event.acceptProposedAction()
        self._hover = False
        self.update()

    def paintEvent(self, event):
        if self._hover:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setBrush(QColor(0, 0, 0, 20))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(self.rect().adjusted(2, 1, -2, -1), 6, 6)
            p.end()
        super().paintEvent(event)


class SidebarNav(QWidget):
    """侧边栏导航：图标 + 文字，点击切换页面。"""

    def __init__(self, on_navigate, parent=None):
        super().__init__(parent)
        self._on_navigate = on_navigate
        self.setFixedWidth(180)
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 16, 12, 16)
        v.setSpacing(6)
        self.buttons = {}
        for key, text in (("player", "播放"), ("download", "下载"), ("settings", "设置")):
            btn = QPushButton(text, objectName="nav_btn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _=False, k=key: self._on_navigate(k))
            v.addWidget(btn)
            self.buttons[key] = btn
        v.addStretch()

    def set_active(self, key):
        for k, btn in self.buttons.items():
            btn.setChecked(k == key)


class SongCoverLabel(QLabel):
    """自适应填满封面框的圆角歌曲封面；无封面时显示歌名和歌手；点击更换封面。"""

    clicked = pyqtSignal()

    def __init__(self, size=None, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        self.setObjectName("song_cover")
        self._title = ""
        self._singer = ""
        self._source_pixmap = None
        self._press_pos = None
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setToolTip("点击更换当前歌曲封面")
        self.setScaledContents(False)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        if size:
            self.setFixedSize(size, size)
        self.set_cover(None)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press_pos = event.pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            start = getattr(self, "_press_pos", None)
            if start is not None and (event.pos() - start).manhattanLength() < 8:
                self.clicked.emit()
            self._press_pos = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render_cover()

    def set_info(self, title, singer):
        self._title = title or ""
        self._singer = singer or ""
        if self._source_pixmap is None:
            self._show_placeholder()

    def _show_placeholder(self):
        self.setPixmap(QPixmap())
        text = "\n".join(x for x in (self._title, self._singer) if x)
        if text:
            self.setText(text)
            self.setStyleSheet("font-size: 20px; font-weight: 600; color: #B08868;")
        else:
            self.setText("♪")
            self.setStyleSheet("font-size: 40px; color: #B08868;")

    def _render_cover(self):
        if self._source_pixmap is None:
            return
        w, h = self.width(), self.height()
        if w < 2 or h < 2:
            return
        self.setText("")
        self.setStyleSheet("")
        # Scale to fill the container, then clip to rounded rect
        scaled = self._source_pixmap.scaled(
            w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        rounded = QPixmap(w, h)
        rounded.fill(Qt.transparent)
        p = QPainter(rounded)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0, 0, w, h, 14, 14)
        p.setClipPath(path)
        x = (w - scaled.width()) // 2
        y = (h - scaled.height()) // 2
        p.drawPixmap(x, y, scaled)
        p.end()
        self.setPixmap(rounded)

    def set_cover(self, pixmap):
        if pixmap is None or pixmap.isNull():
            self._source_pixmap = None
            self._show_placeholder()
            return
        self._source_pixmap = pixmap
        self._render_cover()


class LyricItemDelegate(QStyledItemDelegate):
    """KTV 式逐字高亮：已唱到的字橙色，未唱到的字灰色。"""

    def paint(self, painter, option, index):
        text = index.data(Qt.DisplayRole) or ""
        progress = index.data(Qt.UserRole + 1)
        bigger = bool(index.data(Qt.UserRole + 2))
        font = LyricsView._lyric_font(bold=bigger, bigger=bigger)
        painter.save()
        painter.setClipRect(option.rect)
        max_w = max(1, option.rect.width() - 4)
        fm = QFontMetrics(font)
        total_w = fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)
        # Shrink font only when a line is too wide to fit inside the box
        while total_w > max_w and font.pointSize() > 7:
            font.setPointSize(font.pointSize() - 1)
            fm = QFontMetrics(font)
            total_w = fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)
        painter.setFont(font)
        x = option.rect.x() + max(0, (option.rect.width() - total_w) / 2.0)
        y = option.rect.center().y() + fm.ascent() / 2.0 - fm.descent() / 2.0
        if progress is None:
            color = index.data(Qt.UserRole + 3) or QColor("#9CA3AF")
            painter.setPen(color)
            painter.drawText(QPointF(x, y), text)
        else:
            cut = int(len(text) * max(0.0, min(1.0, progress)))
            sung, rest = text[:cut], text[cut:]
            painter.setPen(QColor("#F28C38"))
            painter.drawText(QPointF(x, y), sung)
            painter.setPen(QColor("#9CA3AF"))
            rest_w = fm.horizontalAdvance(sung) if hasattr(fm, "horizontalAdvance") else fm.width(sung)
            painter.drawText(QPointF(x + rest_w, y), rest)
        painter.restore()


class LyricsView(QListWidget):
    """歌词视图：当前行按播放进度逐字高亮，并随进度缓慢平滑向上滚动。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("lyrics_view")
        self._lines = []
        self._timings = []  # [(start_s, end_s), ...]
        self._last_scroll_idx = -1
        self.setItemDelegate(LyricItemDelegate(self))
        self.setFrameStyle(QFrame.NoFrame)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._scroll_anim = QPropertyAnimation(self.verticalScrollBar(), b"value", self)

    @staticmethod
    def _lyric_font(bold=False, bigger=False):
        size = int(CONFIG.get("font_size", 10)) + 6 + (2 if bigger else 0)
        f = QFont("Microsoft YaHei UI", size)
        f.setBold(bold)
        return f

    def set_lyrics(self, lines, timings=None):
        self._scroll_anim.stop()
        self._last_scroll_idx = -1
        self._lines = lines
        self._timings = timings or []
        self.clear()
        single = len(lines) == 1
        for text in lines:
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole + 3, QColor("#B08868") if single else QColor("#9CA3AF"))
            self.addItem(item)
        self.verticalScrollBar().setValue(0)

    def highlight(self, index, progress=None):
        for i in range(self.count()):
            item = self.item(i)
            item.setData(Qt.UserRole + 1, progress if i == index else None)
            item.setData(Qt.UserRole + 2, i == index)
            item.setFont(self._lyric_font(i == index, i == index))
        self.update()

    def _smooth_scroll_to(self, target, duration=700, easing=QEasingCurve.OutCubic):
        """Animate the vertical scrollbar toward target so lyrics drift up smoothly."""
        bar = self.verticalScrollBar()
        if bar is None or bar.maximum() <= 0:
            return
        target = max(0, min(bar.maximum(), int(round(target))))
        if abs(bar.value() - target) < 2:
            return
        anim = self._scroll_anim
        # Keep the ongoing animation when its destination is already close enough
        if (anim.state() == QPropertyAnimation.Running
                and abs(anim.endValue() - target) < 24):
            return
        anim.stop()
        anim.setDuration(duration)
        anim.setEasingCurve(easing)
        anim.setStartValue(bar.value())
        anim.setEndValue(target)
        anim.start()

    def set_progress(self, pos_s):
        """按当前播放秒数定位歌词行并计算行内逐字进度，同时缓慢向上滚动。"""
        if not self._timings:
            return
        idx = -1
        for i, (start, _end) in enumerate(self._timings):
            if start <= pos_s:
                idx = i
            else:
                break
        if idx < 0:
            return
        start, end = self._timings[idx]
        progress = max(0.0, min(1.0,
                               (pos_s - start) / (end - start) if end > start else 0.0))
        self.highlight(idx, progress)
        item = self.item(idx)
        if item is None:
            return
        bar = self.verticalScrollBar()
        rect = self.visualItemRect(item)
        row_h = max(1, rect.height())
        viewport_h = self.viewport().height()
        content_y = bar.value() + rect.y()
        # Center the current line and drift slowly upward across the line duration
        target = content_y - (viewport_h - row_h) / 2.0 + progress * row_h
        line_changed = idx != self._last_scroll_idx
        self._last_scroll_idx = idx
        self._smooth_scroll_to(
            target,
            duration=750 if line_changed else 420,
            easing=QEasingCurve.OutCubic if line_changed else QEasingCurve.Linear,
        )


class AmbientGlow(QWidget):
    """封面取色氛围光背景：半透明径向渐变。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._color = QColor("#F28C38")

    def set_color(self, color):
        if isinstance(color, str):
            color = QColor(color)
        self._color = color
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        grad = QColor(self._color)
        grad.setAlpha(46)
        transparent = QColor(self._color)
        transparent.setAlpha(0)
        g = QRadialGradient(self.width() / 2, self.height() * 0.3,
                            max(self.width(), self.height()) * 0.8)
        g.setColorAt(0, grad)
        g.setColorAt(1, transparent)
        p.fillRect(self.rect(), g)
        p.end()


def find_ffmpeg():
    local = os.path.join(ROOT, "ffmpeg.exe")
    if os.path.isfile(local):
        return local
    return shutil.which("ffmpeg")


def decode_to_wav(src_path, wav_path, effect="原声"):
    """用随软件附带的 ffmpeg.exe 将本地音频解码为 44.1kHz 16-bit WAV，可套用音效滤镜。"""
    exe = find_ffmpeg()
    if not exe:
        raise RuntimeError("缺少音频解码组件 ffmpeg.exe")
    cmd = [exe, "-y", "-hide_banner", "-loglevel", "error", "-i", src_path,
           "-vn", "-ac", "2", "-ar", "44100"]
    filt = EFFECT_FILTERS.get(effect, "")
    if filt:
        cmd += ["-af", filt]
    cmd += ["-c:a", "pcm_s16le", "-f", "wav", wav_path]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, timeout=300)
    if not os.path.isfile(wav_path) or os.path.getsize(wav_path) == 0:
        raise RuntimeError("音频解码失败")


class DecodeWorker(QThread):
    """后台将本地音频解码为 WAV 缓存，避免切歌时阻塞界面。"""
    ready = pyqtSignal(str, str)
    failed = pyqtSignal(str, str)

    def __init__(self, url, wav_path, effect, key, parent=None):
        super().__init__(parent)
        self.url, self.wav_path, self.effect, self.key = url, wav_path, effect, key

    def run(self):
        try:
            tmp = self.wav_path + ".tmp"
            decode_to_wav(QUrl(self.url).toLocalFile(), tmp, self.effect)
            os.replace(tmp, self.wav_path)
            self.ready.emit(self.key, QUrl.fromLocalFile(self.wav_path).toString())
        except Exception as exc:
            self.failed.emit(self.key, str(exc)[:300])


class AudioPlayer(QObject):
    """兼容 QMediaPlayer 接口；本地音频经 ffmpeg 转为 WAV 缓存后由 Qt 播放。"""

    positionChanged = pyqtSignal("qint64")
    durationChanged = pyqtSignal("qint64")
    stateChanged = pyqtSignal(QMediaPlayer.State)
    error = pyqtSignal(QMediaPlayer.Error)
    mediaStatusChanged = pyqtSignal(QMediaPlayer.MediaStatus)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._player = QMediaPlayer(self)
        self._playlist = None
        self._error_string = ""
        self._generation = 0
        self._effect = "原声"
        self._cache_dir = os.path.join(tempfile.gettempdir(), "feimao_audio_cache")
        self._player.positionChanged.connect(self.positionChanged)
        self._player.durationChanged.connect(self.durationChanged)
        self._player.stateChanged.connect(self.stateChanged)
        self._player.error.connect(self.error)
        self._player.mediaStatusChanged.connect(self.mediaStatusChanged)
        self._decode_worker = None
        self._prefetch_worker = None

    def setPlaylist(self, playlist):
        self._playlist = playlist
        self._playlist.currentIndexChanged.connect(self._on_playlist_index)

    def _wav_path(self, url, effect=None):
        path = QUrl(url).toLocalFile()
        os.makedirs(self._cache_dir, exist_ok=True)
        st = os.stat(path)
        key = hashlib.md5(
            f"{path}|{st.st_size}|{int(st.st_mtime)}|{effect or self._effect}".encode("utf-8")
        ).hexdigest()
        return os.path.join(self._cache_dir, key + ".wav")

    def _decode_url(self, url, effect=None):
        wav_path = self._wav_path(url, effect)
        if not os.path.isfile(wav_path):
            tmp = wav_path + ".tmp"
            decode_to_wav(QUrl(url).toLocalFile(), tmp, effect or self._effect)
            os.replace(tmp, wav_path)
        return QUrl.fromLocalFile(wav_path).toString()

    def _resolve_media_url(self, url):
        if not url.startswith("file:"):
            return url
        path = QUrl(url).toLocalFile()
        if not os.path.isfile(path) or path.lower().endswith(".wav"):
            return url
        return self._decode_url(url)

    def _start_decode(self, url, wav_path, key, play=True):
        worker = DecodeWorker(url, wav_path, self._effect, key, self)
        if play:
            self._decode_worker = worker
            worker.ready.connect(lambda k, p: self._on_decoded(k, p, True))
            worker.failed.connect(self._on_decode_failed)
        else:
            self._prefetch_worker = worker
            worker.ready.connect(lambda k, p: self._on_decoded(k, p, False))
            worker.failed.connect(lambda k, msg: None)
        worker.start()

    def _on_decoded(self, key, playable, play):
        if not play or key != str(self._generation):
            return
        self._load_after_stop(key, playable)

    def _on_decode_failed(self, key, msg):
        if key != str(self._generation):
            return
        self._error_string = msg
        self.error.emit(QMediaPlayer.ResourceError)

    def _prefetch_next(self, index):
        if self._playlist is None or index + 1 >= self._playlist.mediaCount():
            return
        media = self._playlist.media(index + 1)
        url = media.canonicalUrl().toString() if media else ""
        if not url.startswith("file:"):
            return
        path = QUrl(url).toLocalFile()
        if not os.path.isfile(path) or path.lower().endswith(".wav"):
            return
        wav_path = self._wav_path(url)
        if os.path.isfile(wav_path):
            return
        if self._prefetch_worker and self._prefetch_worker.isRunning():
            return
        self._start_decode(url, wav_path, "prefetch", play=False)

    def set_effect(self, name):
        """切换音效并重新加载当前歌曲（保持播放位置）。"""
        if name == self._effect:
            return
        self._effect = name
        if self._playlist is None or self._playlist.isEmpty():
            return
        idx = self._playlist.currentIndex()
        if not (0 <= idx < self._playlist.mediaCount()):
            return
        pos = self._player.position()
        was_playing = self._player.state() == QMediaPlayer.PlayingState
        media = self._playlist.currentMedia()
        url = media.canonicalUrl().toString() if media else ""
        try:
            playable = self._resolve_media_url(url)
        except Exception as exc:
            self._error_string = str(exc)[:300]
            self.error.emit(QMediaPlayer.ResourceError)
            return
        self._generation += 1
        gen = self._generation
        self._player.stop()
        def _reload():
            if gen != self._generation:
                return
            self._player.setMedia(QMediaContent(QUrl(playable)))
            if pos > 0:
                self._player.setPosition(pos)
            if was_playing:
                self._player.play()
        QTimer.singleShot(60, _reload)

    def _on_playlist_index(self, index):
        if self._playlist is None or not (0 <= index < self._playlist.mediaCount()):
            self._player.stop()
            return
        media = self._playlist.currentMedia()
        url = media.canonicalUrl().toString() if media else ""
        self._error_string = ""
        self._generation += 1
        gen = str(self._generation)
        self._player.stop()
        local = url.startswith("file:")
        path = QUrl(url).toLocalFile() if local else ""
        if not local or not os.path.isfile(path) or path.lower().endswith(".wav"):
            QTimer.singleShot(60, lambda: self._load_after_stop(gen, url))
            self._prefetch_next(index)
            return
        wav_path = self._wav_path(url)
        if os.path.isfile(wav_path):
            playable = QUrl.fromLocalFile(wav_path).toString()
            QTimer.singleShot(60, lambda: self._load_after_stop(gen, playable))
        else:
            self._start_decode(url, wav_path, gen, play=True)
        self._prefetch_next(index)

    def _load_after_stop(self, gen, playable):
        if gen != str(self._generation):
            return
        self._player.setMedia(QMediaContent(QUrl(playable)))
        self._player.play()

    def replay(self):
        """从头重播当前曲目（setCurrentIndex 同索引不会发信号，需显式重载）。"""
        if self._playlist is None or self._playlist.isEmpty():
            return
        idx = self._playlist.currentIndex()
        if 0 <= idx < self._playlist.mediaCount():
            self._on_playlist_index(idx)

    def play(self):
        if self._player.state() == QMediaPlayer.PausedState:
            self._player.play()
            return
        if self._playlist is not None and not self._playlist.isEmpty():
            idx = self._playlist.currentIndex()
            if idx < 0 or idx >= self._playlist.mediaCount():
                self._playlist.setCurrentIndex(0)
            else:
                self._on_playlist_index(idx)
        else:
            self._player.play()

    def pause(self):
        self._player.pause()

    def stop(self):
        self._player.stop()

    def state(self):
        return self._player.state()

    def duration(self):
        return self._player.duration()

    def position(self):
        return self._player.position()

    def setPosition(self, pos):
        self._player.setPosition(pos)

    def setVolume(self, val):
        self._player.setVolume(val)

    def volume(self):
        return self._player.volume()

    def errorString(self):
        return self._player.errorString() or self._error_string


class MusicDLApp(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("main_window")
        self.setWindowTitle(APP_NAME)
        if os.path.isfile(ICON_FILE):
            self.setWindowIcon(QIcon(ICON_FILE))
        self.setMinimumSize(1060, 640)
        self.records = []
        self.search_worker = None
        self.download_worker = None
        self.done_sources = 0
        self.total_sources = 0
        self._seeking = False
        self.playlist_items = []
        self.lyrics_lines = []
        self._lyric_worker = None
        self._lyric_key = None
        self._meta_workers = []
        self._selection_anchor = None
        self.library_folders = list(CONFIG.get("library_folders", []))
        self._collapsed_folders = {
            x for x in CONFIG.get("collapsed_folders", []) if isinstance(x, str)
        }
        self._play_scope = None
        self._shuffle_history = []
        self._row_to_index = {}
        self._index_to_row = {}
        self._drawer_hover_opened = False
        self._drawer_hide_timer = QTimer(self)
        self._drawer_hide_timer.setSingleShot(True)
        self._drawer_hide_timer.timeout.connect(self._hide_hover_drawer)
        self.nav_buttons = {}
        app = QApplication.instance()
        if app:
            app.installEventFilter(self)
        self.init_player()
        self.apply_settings()
        self.build_ui()
        # Snapshot saved config before startup scan (which saves playlist as a side effect)
        self._saved_playlist_config = list(CONFIG.get("playlist", []))
        self._loading_playlist = True
        self.scan_download_dir()
        self._load_saved_playlist()
        self._loading_playlist = False
        self._save_playlist()
        QTimer.singleShot(2000, self._auto_check_update)

    def _auto_check_update(self):
        try:
            resp = requests.get(LATEST_API, timeout=3,
                                headers={"Accept": "application/vnd.github+json"})
            resp.raise_for_status()
            tag = resp.json().get("tag_name") or ""
        except Exception:
            return
        if not tag or version_tuple(tag) <= version_tuple(APP_VERSION):
            return
        box = QMessageBox(self)
        box.setWindowTitle("发现新版本")
        box.setText(f"{APP_NAME} 有新版本：{tag}\n当前版本：v{APP_VERSION}\n\n是否立即更新并重启？")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.button(QMessageBox.Yes).setText("立即更新")
        box.button(QMessageBox.No).setText("以后再说")
        box.setDefaultButton(QMessageBox.Yes)
        if box.exec_() == QMessageBox.Yes:
            self._install_update()

    def _install_update(self):
        try:
            if FROZEN:
                import io
                import zipfile
                info = requests.get(LATEST_API, timeout=10,
                                    headers={"Accept": "application/vnd.github+json"}).json()
                asset = next((a for a in info.get("assets", [])
                              if a["name"].lower().endswith(".zip")), None)
                if not asset:
                    QDesktopServices.openUrl(QUrl(RELEASES_URL))
                    return
                resp = requests.get(asset["browser_download_url"], timeout=180, stream=True)
                resp.raise_for_status()
                archive = zipfile.ZipFile(io.BytesIO(resp.content))
                core = os.path.abspath(sys.executable)
                base = os.path.dirname(core)
                launcher = os.path.join(os.path.dirname(base), "肥猫music.exe")
                pairs = [("肥猫music/FeiMaoMusic.exe", core)]
                if os.path.isfile(launcher):
                    pairs.append(("肥猫music.exe", launcher))
                for arc_name, target in pairs:
                    data = archive.read(arc_name)
                    if len(data) < 10000:
                        raise RuntimeError("更新包内容无效")
                    tmp = target + ".new"
                    with open(tmp, "wb") as f:
                        f.write(data)
                    old = target + ".old"
                    if os.path.exists(old):
                        os.remove(old)
                    os.replace(target, old)
                    os.replace(tmp, target)
                subprocess.Popen([launcher if os.path.isfile(launcher) else core],
                                 cwd=os.path.dirname(launcher) if os.path.isfile(launcher) else base)
            else:
                resp = requests.get(UPDATE_FILE_API, timeout=10,
                                    headers={"Accept": "application/vnd.github+json"})
                resp.raise_for_status()
                content = base64.b64decode(resp.json()["content"])
                if len(content) < 10000 or b"APP_VERSION" not in content:
                    raise RuntimeError("更新文件内容无效")
                target = os.path.abspath(__file__)
                tmp = target + ".new"
                with open(tmp, "wb") as f:
                    f.write(content)
                shutil.copy2(target, target + ".bak")
                os.replace(tmp, target)
                launcher = os.path.join(ROOT, "launch_gui.py")
                subprocess.Popen([sys.executable, "-u", launcher], cwd=ROOT)
        except Exception as exc:
            QMessageBox.warning(self, "更新失败",
                                f"自动更新失败：{str(exc)[:200]}\n请稍后重试。")
            return
        QApplication.quit()

    def closeEvent(self, event):
        try:
            for w in (self.search_worker, self.download_worker, self._lyric_worker):
                if w is not None and w.isRunning():
                    w.quit()
                    if not w.wait(1500):
                        w.terminate()
                        w.wait(500)
            for w in getattr(self, "_meta_workers", []):
                if w is not None and w.isRunning():
                    w.quit()
                    if not w.wait(1000):
                        w.terminate()
            for w in (getattr(self.player, "_decode_worker", None),
                      getattr(self.player, "_prefetch_worker", None)):
                if w is not None and w.isRunning():
                    w.quit()
                    w.wait(1000)
            self.player.stop()
            if not getattr(self, "_loading_playlist", False):
                self._save_playlist()
        except Exception:
            pass
        event.accept()
        QApplication.quit()

    @staticmethod
    def _encode_cover(data):
        return base64.b64encode(data).decode("ascii") if isinstance(data, (bytes, bytearray)) else ""

    @staticmethod
    def _decode_cover(data):
        if isinstance(data, str) and data:
            try:
                return base64.b64decode(data)
            except Exception:
                return None
        return None

    def _save_playlist(self):
        """Persist playlist items and library folders to config so they survive restart."""
        if getattr(self, "_loading_playlist", False):
            return
        CONFIG["playlist"] = [
            {
                "title": it.get("title", ""), "singer": it.get("singer", ""),
                "album": it.get("album", ""), "lyric": it.get("lyric", ""),
                "url": it.get("url", ""), "folder": it.get("folder", ""),
                "cover": self._encode_cover(it.get("cover")),
            }
            for it in self.playlist_items
        ]
        CONFIG["library_folders"] = list(self.library_folders)
        CONFIG["collapsed_folders"] = sorted(
            x for x in self._collapsed_folders if isinstance(x, str)
        )
        save_config()

    def _load_saved_playlist(self):
        """Restore previously saved playlist items, folders, covers and order."""
        saved = getattr(self, "_saved_playlist_config", None)
        if saved is None:
            saved = CONFIG.get("playlist", [])
        by_url = {it["url"]: it for it in self.playlist_items}
        count = 0
        for it in saved:
            url = it.get("url") if isinstance(it, dict) else None
            if not url:
                continue
            saved_cover = self._decode_cover(it.get("cover"))
            folder = it.get("folder", "")
            if folder and folder not in self.library_folders:
                self.library_folders.append(folder)
            if url in by_url:
                # 启动扫描已加载同一首歌时，补回配置里保存的歌词、封面与歌库夹位置
                if it.get("lyric") and not by_url[url].get("lyric"):
                    by_url[url]["lyric"] = it["lyric"]
                if saved_cover:
                    by_url[url]["cover"] = saved_cover
                by_url[url]["folder"] = folder
                continue
            if url.startswith("file:") and not os.path.isfile(QUrl(url).toLocalFile()):
                continue
            if self.add_to_playlist(
                it.get("title", ""), it.get("singer", ""), url,
                album=it.get("album", ""), lyric=it.get("lyric", ""),
                cover=saved_cover, play_now=False, folder=folder,
                rebuild=False,
            ):
                by_url[url] = self.playlist_items[-1]
                count += 1
        # Restore the saved song order (startup scan uses alphabetical order)
        order = [it.get("url") for it in saved
                 if isinstance(it, dict) and it.get("url")]
        pos_by_url = {it["url"]: i for i, it in enumerate(self.playlist_items)}
        new_order = [pos_by_url[u] for u in order if u in pos_by_url]
        new_order += [i for i in range(len(self.playlist_items)) if i not in new_order]
        if new_order != list(range(len(self.playlist_items))):
            self._apply_playlist_order(new_order)
        elif count:
            self._populate_playlist_widget()
            self.set_status(f"已恢复 {count} 首保存的播放列表歌曲")

    def rebuild_ui(self):
        """切换界面风格时重建整个 UI（保留播放器状态）。"""
        if hasattr(self, "playlist_drawer"):
            self.playlist_drawer.setParent(None)
            self.playlist_drawer.deleteLater()
            del self.playlist_drawer
        layout = self.layout()
        if layout is not None:
            while layout.count():
                item = layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()
            QWidget().setLayout(layout)
        self.build_ui()

    def init_player(self):
        self.player = AudioPlayer(self)
        self.player._effect = CONFIG.get("sound_effect", "原声")
        self.playlist = QMediaPlaylist(self)
        mode_name = CONFIG.get("playback_mode", "列表循环")
        self.playlist.setPlaybackMode(
            next((m for m, n in PLAYBACK_MODES if n == mode_name), QMediaPlaylist.Loop))
        self.player.setPlaylist(self.playlist)
        self.player.setVolume(int(CONFIG.get("volume", 70)))
        self.player.positionChanged.connect(self.on_player_position)
        self.player.durationChanged.connect(self.on_player_duration)
        self.player.stateChanged.connect(self.on_player_state)
        self.player.error.connect(self.on_player_error)
        self.player.mediaStatusChanged.connect(self.on_media_status)
        self.playlist.currentIndexChanged.connect(self.on_playlist_index)

    def scan_download_dir(self):
        """Scan download directory for music files and add to playlist on startup."""
        dl_dir = get_download_dir()
        if not os.path.isdir(dl_dir):
            return
        audio_exts = {".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".wma"}
        try:
            files = sorted(os.listdir(dl_dir))
            count = 0
            for fname in files:
                ext = os.path.splitext(fname)[1].lower()
                if ext in audio_exts:
                    fpath = os.path.join(dl_dir, fname)
                    title = os.path.splitext(fname)[0]
                    parts = title.split(" - ", 1)
                    if len(parts) == 2:
                        name = parts[0].strip()
                        singer = parts[1].strip()
                        if singer.isdigit():
                            singer = ""
                    else:
                        name, singer = title, ""
                    tag_title, tag_artist, tag_album = read_audio_tags(fpath)
                    self.add_to_playlist(
                        tag_title or name, tag_artist or singer,
                        QUrl.fromLocalFile(fpath).toString(),
                        album=tag_album, play_now=False,
                    )
                    count += 1
            if count:
                self.set_status(f"启动扫描：已加载 {count} 首本地音乐到播放列表")
        except Exception:
            pass

    def refresh_playlist(self):
        """刷新播放列表：同步下载目录新增/失效的本地歌曲，保留已有顺序、归类和封面。"""
        dl_dir = get_download_dir()
        audio_exts = {".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".wma"}
        existing = set()
        for it in self.playlist_items:
            url = it.get("url", "")
            path = QUrl(url).toLocalFile() if url.startswith("file:") else (url if os.path.isfile(url) else "")
            if path:
                existing.add(os.path.normcase(os.path.abspath(path)))
        removed = 0
        for i in range(len(self.playlist_items) - 1, -1, -1):
            url = self.playlist_items[i].get("url", "")
            path = QUrl(url).toLocalFile() if url.startswith("file:") else (url if os.path.isfile(url) else "")
            if path and not os.path.isfile(path):
                if 0 <= i < self.playlist.mediaCount():
                    self.playlist.removeMedia(i)
                del self.playlist_items[i]
                existing.discard(os.path.normcase(os.path.abspath(path)))
                removed += 1
        added = 0
        if os.path.isdir(dl_dir):
            for fname in sorted(os.listdir(dl_dir)):
                if os.path.splitext(fname)[1].lower() not in audio_exts:
                    continue
                fpath = os.path.join(dl_dir, fname)
                key = os.path.normcase(os.path.abspath(fpath))
                if key in existing:
                    continue
                title = os.path.splitext(fname)[0]
                parts = title.split(" - ", 1)
                if len(parts) == 2:
                    name, singer = parts[0].strip(), parts[1].strip()
                    if singer.isdigit():
                        singer = ""
                else:
                    name, singer = title, ""
                tag_title, tag_artist, tag_album = read_audio_tags(fpath)
                self.add_to_playlist(tag_title or name, tag_artist or singer,
                                     QUrl.fromLocalFile(fpath).toString(),
                                     album=tag_album, play_now=False)
                existing.add(key)
                added += 1
        self._populate_playlist_widget()
        self._save_playlist()
        self.set_status(f"播放列表已刷新：新增 {added} 首，移除 {removed} 首失效歌曲")

    def apply_settings(self):
        app = QApplication.instance()
        if app:
            app.setStyleSheet(build_style())
        if hasattr(self, "table"):
            self.table.verticalHeader().setDefaultSectionSize(int(CONFIG["row_height"]))

    def on_ui_style_changed(self):
        """设置面板切换界面风格后重建主界面。"""
        self.rebuild_ui()

    def build_ui(self):
        style = CONFIG.get("ui_style", "classic")
        if style == "glass_dark":
            self.build_glass_dark_ui()
        elif style == "apple_minimal":
            self.build_apple_ui()
        elif style == "spotify_sidebar":
            self.build_spotify_ui()
        elif style == "lyrics_immersive":
            self.build_lyrics_ui()
        else:
            self.build_classic_ui()
        self._setup_playlist_drawer()
        self._update_song_display(self.playlist.currentIndex())
        self._apply_saved_ui_options()
        if hasattr(self, "lyrics_view"):
            self.lyrics_view.setContextMenuPolicy(Qt.CustomContextMenu)
            self.lyrics_view.customContextMenuRequested.connect(self._lyrics_context_menu)

    def _lyrics_context_menu(self, pos):
        menu = QMenu(self)
        act = menu.addAction("搜索当前歌曲歌词")
        act.triggered.connect(lambda: self._auto_search_lyrics(self.playlist.currentIndex(), force=True))
        menu.exec_(self.lyrics_view.mapToGlobal(pos))

    def _auto_search_lyrics(self, index, force=False):
        """本地无歌词时按歌名/歌手联网搜索同步歌词。"""
        if not (0 <= index < len(self.playlist_items)):
            return
        item = self.playlist_items[index]
        title = (item.get("title") or "").strip()
        if not title:
            return
        singer = (item.get("singer") or "").strip()
        key = (index, title, singer)
        if not force and self._lyric_key == key and self._lyric_worker and self._lyric_worker.isRunning():
            return
        self._lyric_key = key
        if hasattr(self, "lyrics_view"):
            self.lyrics_view.set_lyrics(["♪ 正在搜索歌词… ♪"])
        worker = LyricSearchWorker(title, singer, self)
        self._lyric_worker = worker
        worker.found.connect(lambda text, i=index, k=key: self._on_lyric_found(i, k, text))
        worker.failed.connect(lambda: self._on_lyric_failed(key))
        worker.start()

    def _on_lyric_found(self, index, key, text):
        if self._lyric_key != key or not (0 <= index < len(self.playlist_items)):
            return
        lines = self._parse_lrc(text)
        if not lines:
            self._on_lyric_failed(key)
            return
        self.playlist_items[index]["lyric"] = text
        self._save_lyric_files(index, text)
        self.lyrics_lines = lines
        if hasattr(self, "lyrics_view"):
            self.lyrics_view.set_lyrics([t for _, t in lines], self._lyric_timings(lines))
        self._save_playlist()
        self.set_status(f"已匹配歌词：{self.playlist_items[index]['title']}")

    @staticmethod
    def _lyric_cache_path(title, singer):
        key = hashlib.md5(f"{title}|{singer}".encode("utf-8")).hexdigest()
        return os.path.join(LYRICS_CACHE_DIR, key + ".lrc")

    @staticmethod
    def _lyric_timings(lines):
        """把 [(start, text)] 转为 [(start, end)]，供逐字进度高亮使用。"""
        return [(start, max(lines[i + 1][0] if i + 1 < len(lines) else start + 5.0,
                            start + 0.5))
                for i, (start, _text) in enumerate(lines)]

    def _save_lyric_files(self, index, text):
        """缓存歌词到本地，避免下次启动重复联网搜索。"""
        item = self.playlist_items[index]
        try:
            os.makedirs(LYRICS_CACHE_DIR, exist_ok=True)
            with open(self._lyric_cache_path(item.get("title", ""), item.get("singer", "")),
                      "w", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass
        url = item.get("url", "")
        if url.startswith("file:"):
            audio_path = QUrl(url).toLocalFile()
            if audio_path and os.path.isfile(audio_path):
                try:
                    with open(os.path.splitext(audio_path)[0] + ".lrc",
                              "w", encoding="utf-8") as f:
                        f.write(text)
                except Exception:
                    pass

    def _on_lyric_failed(self, key):
        if self._lyric_key != key:
            return
        if hasattr(self, "lyrics_view"):
            self.lyrics_view.set_lyrics(["♪ 暂无歌词 ♪"])
        self.set_status("未找到匹配的歌词")

    def build_cover_lyrics_row(self, parent_layout):
        """左侧封面(含紧贴其下的歌名/歌手) + 右侧无框大歌词的横向区域。"""
        row = QHBoxLayout()
        row.setSpacing(14)
        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        self.now_title = ClickableLabel("未播放", objectName="now_title")
        self.now_title.setAlignment(Qt.AlignRight)
        self.now_title.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.now_title.setCursor(QCursor(Qt.PointingHandCursor))
        self.now_title.setToolTip("点击播放 / 暂停")
        self.now_title.clicked.connect(self._on_current_song_clicked)
        info_col.addWidget(self.now_title)
        self.now_singer = ClickableLabel("从右侧搜索并播放歌曲", objectName="now_singer")
        self.now_singer.setAlignment(Qt.AlignRight)
        self.now_singer.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.now_singer.setCursor(QCursor(Qt.PointingHandCursor))
        self.now_singer.setToolTip("点击播放 / 暂停")
        self.now_singer.clicked.connect(self._on_current_song_clicked)
        info_col.addWidget(self.now_singer)
        left_col.addLayout(info_col)
        cover_frame = QFrame(objectName="cover_frame")
        cover_frame.setFixedHeight(355)
        cf = QVBoxLayout(cover_frame)
        cf.setContentsMargins(1, 1, 1, 1)
        self.song_cover = SongCoverLabel()
        self.song_cover.clicked.connect(
            lambda: self.change_song_cover(self.playlist.currentIndex()))
        cf.addWidget(self.song_cover)
        left_col.addWidget(cover_frame)
        left_col.addStretch(1)
        row.addLayout(left_col, 1)
        self.lyrics_view = LyricsView()
        self.lyrics_view.setFixedHeight(355)
        self.lyrics_view.set_lyrics(["♪ 播放歌曲后显示歌词 ♪"])
        shown = bool(CONFIG.get("show_lyrics", True))
        CONFIG["show_lyrics"] = shown
        self.lyrics_view.setVisible(shown)
        right_col = QVBoxLayout()
        right_col.setSpacing(0)
        right_col.addSpacing(48)
        right_col.addWidget(self.lyrics_view)
        right_col.addStretch(1)
        row.addLayout(right_col, 1)
        parent_layout.addSpacing(20)
        parent_layout.addStretch(3)
        parent_layout.addLayout(row)

    def build_playback_extras(self):
        """右下角功能按钮：音效 / 词 / 循环（喇叭已单独提供）。"""
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(2)
        h.addStretch()
        self.effect_btn = QPushButton("音效", objectName="extra_btn")
        self.effect_btn.clicked.connect(self._show_effect_menu)
        self.lyrics_btn = QPushButton("词", objectName="extra_btn")
        self.lyrics_btn.setCheckable(True)
        self.lyrics_btn.clicked.connect(self._toggle_lyrics)
        self.loop_btn = LoopButton()
        self.loop_btn.clicked.connect(self._cycle_playback_mode)
        for btn in (self.effect_btn, self.lyrics_btn, self.loop_btn):
            h.addWidget(btn)
        return w

    def _apply_saved_ui_options(self):
        if hasattr(self, "lyrics_view"):
            self.lyrics_view.setVisible(bool(CONFIG.get("show_lyrics", True)))
        self._update_extra_buttons()

    def _update_extra_buttons(self):
        if not hasattr(self, "effect_btn"):
            return
        self.effect_btn.setToolTip(f"音效：{CONFIG.get('sound_effect', '原声')}")
        self.lyrics_btn.setChecked(bool(CONFIG.get("show_lyrics", True)))
        self.lyrics_btn.setToolTip("显示 / 隐藏歌词")
        mode_label = CONFIG.get("playback_mode", "列表循环")
        mode = next((m for m, n in PLAYBACK_MODES if n == mode_label), QMediaPlaylist.Loop)
        self.loop_btn.set_mode(mode)
        self.loop_btn.setToolTip(f"播放模式：{mode_label}（点击切换）")

    def _show_control_tip(self, button, text):
        """在控制按钮上方弹出气泡提示，替代状态栏文字。"""
        if hasattr(self, "_control_tip") and self._control_tip is not None:
            self._control_tip.hide()
        tip = LoopTip(text, self)
        pos = button.mapToGlobal(QPoint((button.width() - tip.width()) // 2, -tip.height() - 8))
        tip.move(pos)
        tip.show()
        self._control_tip = tip
        QTimer.singleShot(2500, tip.hide)

    def _show_effect_menu(self):
        menu = QMenu(self)
        cur = CONFIG.get("sound_effect", "原声")
        for name in SOUND_EFFECTS:
            act = menu.addAction(name)
            act.setCheckable(True)
            act.setChecked(name == cur)
            act.triggered.connect(lambda _=False, n=name: self._set_effect(n))
        menu.exec_(QCursor.pos())

    def _set_effect(self, name):
        CONFIG["sound_effect"] = name
        save_config()
        if hasattr(self, "player") and hasattr(self.player, "set_effect"):
            self.player.set_effect(name)
        self._update_extra_buttons()
        self._show_control_tip(self.effect_btn, f"音效：{name}")

    def _toggle_lyrics(self):
        shown = not bool(CONFIG.get("show_lyrics", True))
        CONFIG["show_lyrics"] = shown
        if hasattr(self, "lyrics_view"):
            self.lyrics_view.setVisible(shown)
        save_config()
        self._update_extra_buttons()
        self._show_control_tip(self.lyrics_btn, "歌词已显示" if shown else "歌词已隐藏")

    def _toggle_maximize(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _cycle_playback_mode(self):
        cur = CONFIG.get("playback_mode", "列表循环")
        idx = next((i for i, (_, n) in enumerate(PLAYBACK_MODES) if n == cur), 0)
        mode, label = PLAYBACK_MODES[(idx + 1) % len(PLAYBACK_MODES)]
        self.playlist.setPlaybackMode(mode)
        self._shuffle_history.clear()
        CONFIG["playback_mode"] = label
        save_config()
        self._update_extra_buttons()
        self._show_control_tip(self.loop_btn, f"播放模式：{label}")

    def eventFilter(self, obj, event):
        """鼠标贴近左边缘自动弹出播放列表，移开后收起；点击抽屉外时收起。"""
        # Seek slider click-to-jump
        if obj is getattr(self, "seek_slider", None) and event.type() == QEvent.MouseButtonPress:
            if event.button() == Qt.LeftButton:
                val = int((event.pos().x() / self.seek_slider.width()) * 1000)
                val = max(0, min(1000, val))
                self._seeking = True
                self.seek_slider.setValue(val)
                if self.player.duration() > 0:
                    self.player.setPosition(int(val / 1000 * self.player.duration()))
            return False
        if isinstance(obj, QWidget) and obj.window() is self:
            drawer = getattr(self, "playlist_drawer", None)
            if drawer is not None:
                if event.type() == QEvent.MouseMove:
                    self._handle_drawer_hover(event.globalPos() or QCursor.pos())
                elif (event.type() == QEvent.MouseButtonPress and drawer.isVisible()):
                    pos = event.globalPos()
                    toggle_btn = getattr(self, "pl_toggle_btn", None)
                    in_drawer = (pos is not None
                                 and drawer.geometry().contains(drawer.mapFromGlobal(pos)))
                    on_toggle = (pos is not None and toggle_btn is not None
                                 and toggle_btn.geometry().contains(toggle_btn.mapFromGlobal(pos)))
                    if in_drawer:
                        drawer.raise_()
                        self._drawer_hover_opened = False
                    elif not on_toggle:
                        drawer.setVisible(False)
                        self._drawer_hover_opened = False
        return super().eventFilter(obj, event)

    def _handle_drawer_hover(self, pos):
        """鼠标移到窗口最左边时自动展开播放列表，离开抽屉后延时收起。"""
        drawer = getattr(self, "playlist_drawer", None)
        if drawer is None or pos is None:
            return
        origin = self.mapToGlobal(QPoint(0, 0))
        in_window = (origin.x() <= pos.x() < origin.x() + self.width()
                     and origin.y() <= pos.y() < origin.y() + self.height())
        near_edge = in_window and origin.x() <= pos.x() <= origin.x() + 10
        in_drawer = drawer.geometry().contains(drawer.mapFromGlobal(pos))
        if near_edge:
            self._drawer_hide_timer.stop()
            if not drawer.isVisible():
                drawer.setVisible(True)
                drawer.raise_()
                self._drawer_hover_opened = True
                self._update_playlist_highlight(self.playlist.currentIndex())
        elif self._drawer_hover_opened and not in_drawer:
            if not self._drawer_hide_timer.isActive():
                self._drawer_hide_timer.start(300)

    def _hide_hover_drawer(self, pos=None):
        drawer = getattr(self, "playlist_drawer", None)
        if drawer is None or not self._drawer_hover_opened:
            return
        pos = pos if pos is not None else QCursor.pos()
        if drawer.geometry().contains(drawer.mapFromGlobal(pos)):
            return
        origin = self.mapToGlobal(QPoint(0, 0))
        if origin.x() <= pos.x() <= origin.x() + 10:
            return
        drawer.setVisible(False)
        self._drawer_hover_opened = False

    def _setup_playlist_drawer(self):
        """Build the right-side click-to-open playlist drawer (shared by all UI styles)."""
        drawer = QFrame(self, objectName="playlist_drawer")
        drawer.setFixedWidth(440)
        drawer.setVisible(False)
        v = QVBoxLayout(drawer)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        self.playlist_widget = QListWidget(objectName="playlist_list")
        self.playlist_widget.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.playlist_widget.setSpacing(2)
        self.playlist_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.playlist_widget.customContextMenuRequested.connect(self.show_playlist_menu)
        self.playlist_widget.itemSelectionChanged.connect(self._sync_playlist_selection_visual)
        v.addWidget(self.playlist_widget, 1)

        pl_btns = QHBoxLayout()
        pl_btns.setSpacing(6)
        import_btn = QPushButton("导入音频", objectName="pl_action")
        import_btn.setToolTip("导入本地音频文件到播放列表")
        import_btn.clicked.connect(self.import_local_audio)
        folder_btn = QPushButton("新建歌库夹", objectName="pl_action")
        folder_btn.setToolTip("新建一个歌库夹，可把歌曲拖进去分组")
        folder_btn.clicked.connect(self.create_library_folder)
        pl_btns.addWidget(import_btn, 1)
        pl_btns.addWidget(folder_btn, 1)
        v.addLayout(pl_btns)

        self.playlist_drawer = drawer
        self._populate_playlist_widget()
        self._position_playlist_drawer()

    def _position_playlist_drawer(self):
        if hasattr(self, "playlist_drawer"):
            d = self.playlist_drawer
            d.setGeometry(0, 0, d.width(), self.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_playlist_drawer()

    def toggle_playlist_drawer(self):
        d = self.playlist_drawer
        self._position_playlist_drawer()
        self._drawer_hover_opened = False
        self._drawer_hide_timer.stop()
        d.setVisible(not d.isVisible())
        if d.isVisible():
            d.raise_()
            self._update_playlist_highlight(self.playlist.currentIndex())

    def _cover_pixmap(self, item):
        data = item.get("cover")
        if data:
            pix = QPixmap()
            if pix.loadFromData(data):
                return pix
        return QPixmap(AVATAR_FILE) if os.path.isfile(AVATAR_FILE) else None

    def _make_playlist_item_widget(self, item, index=None):
        """Create a rich list item (cover + title + singer + delete) for a playlist entry.

        index is the real song index in self.playlist_items / self.playlist, not the list row.
        """
        singer = item.get("singer", "")
        if singer and singer.strip().isdigit():
            singer = ""
        singer = singer or "未知歌手"
        cover_pixmap = self._cover_pixmap(item)
        on_delete = (lambda _checked=False, i=index: self.remove_playlist_item(i)
                     ) if index is not None else None
        widget = PlaylistItemWidget(
            item.get("title", ""), singer, cover_pixmap,
            album=item.get("album", ""), on_delete=on_delete,
            song_index=index,
            on_drop_song=lambda idxs, target: self._on_drop_songs_to_folder(idxs, target),
            drop_folder=item.get("folder", ""),
            get_drag_indexes=self._selected_song_indexes,
            on_select_range=self._on_playlist_range_select,
            on_select_start=self._on_playlist_select_start,
            on_drag_begin=self._on_playlist_drag_begin)
        if index is not None:
            widget.clicked.connect(lambda i=index: self._play_playlist_index(i))
            widget.cover_clicked.connect(lambda i=index: self.change_song_cover(i))
            widget.dot_clicked.connect(lambda i=index: self._toggle_playlist_song_selection(i))
        return widget

    def _selected_song_indexes(self):
        """Song indexes currently highlighted by press-drag selection."""
        indexes = set()
        for model_idx in self.playlist_widget.selectionModel().selectedRows():
            idx = self._row_to_index.get(model_idx.row())
            if idx is not None:
                indexes.add(idx)
        return sorted(indexes)

    def _on_playlist_select_start(self, index):
        """Anchor a hold-drag / Shift-click selection on the exact song that was pressed."""
        mods = QApplication.keyboardModifiers()
        shift = bool(mods & Qt.ShiftModifier)
        ctrl = bool(mods & Qt.ControlModifier)
        anchor = getattr(self, "_selection_anchor", None)
        if shift and anchor is not None:
            self._on_playlist_range_select(index, additive=ctrl, same_folder_only=False)
            return
        self._selection_anchor = index
        row = self._index_to_row.get(index)
        if row is not None:
            flags = (QItemSelectionModel.Select if ctrl
                     else QItemSelectionModel.ClearAndSelect) | QItemSelectionModel.Rows
            self.playlist_widget.selectionModel().select(
                self.playlist_widget.model().index(row, 0), flags)

    def _on_playlist_range_select(self, target_index, additive=False, same_folder_only=True):
        """Hold-drag or Shift-click: highlight all song rows from anchor to target."""
        anchor = getattr(self, "_selection_anchor", None)
        if anchor is None or anchor == target_index:
            return
        if not (0 <= anchor < len(self.playlist_items)) or not (
                0 <= target_index < len(self.playlist_items)):
            return
        a_row = self._index_to_row.get(anchor)
        t_row = self._index_to_row.get(target_index)
        if a_row is None or t_row is None:
            return
        folder = self.playlist_items[anchor].get("folder", "")
        if same_folder_only and self.playlist_items[target_index].get("folder", "") != folder:
            return
        lo, hi = sorted((a_row, t_row))
        flags = QItemSelectionModel.Select if additive else QItemSelectionModel.ClearAndSelect
        flags |= QItemSelectionModel.Rows
        selection = QItemSelection()
        for row in range(lo, hi + 1):
            idx = self._row_to_index.get(row)
            if idx is None:
                continue
            if same_folder_only and self.playlist_items[idx].get("folder", "") != folder:
                continue
            model_idx = self.playlist_widget.model().index(row, 0)
            selection.select(model_idx, model_idx)
        if not selection.isEmpty():
            self.playlist_widget.selectionModel().select(selection, flags)

    def _sync_playlist_selection_visual(self):
        for i in range(self.playlist_widget.count()):
            li = self.playlist_widget.item(i)
            w = self.playlist_widget.itemWidget(li)
            if isinstance(w, PlaylistItemWidget):
                w.setProperty("range_selected", li.isSelected())
                w.update()
        self._update_delete_checked_button()

    def _toggle_playlist_song_selection(self, index):
        """Toggle one song's selection when its circular dot is clicked."""
        row = self._index_to_row.get(index)
        if row is None:
            return
        self._selection_anchor = index
        flags = QItemSelectionModel.Toggle | QItemSelectionModel.Rows
        self.playlist_widget.selectionModel().select(
            self.playlist_widget.model().index(row, 0), flags)

    def _on_playlist_drag_begin(self, indexes):
        """Restore the fixed selection before drag, clearing drag-over highlights."""
        model = self.playlist_widget.model()
        selection = QItemSelection()
        for idx in indexes:
            row = self._index_to_row.get(idx)
            if row is not None:
                model_idx = model.index(row, 0)
                selection.select(model_idx, model_idx)
        self.playlist_widget.selectionModel().select(
            selection, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)

    def _update_delete_checked_button(self):
        btn = getattr(self, "delete_checked_btn", None)
        if btn is None:
            return
        count = len(self._selected_song_indexes())
        btn.setText(f"完全删除 ({count})" if count else "完全删除")
        btn.setEnabled(count > 0)
        btn.setToolTip("永久删除已选中的歌曲及其本地文件" if count
                       else "请先在播放列表中按住左键拖动选择歌曲")

    def _refresh_playlist_row(self, index):
        row = self._index_to_row.get(index)
        if row is None or not (0 <= index < len(self.playlist_items)):
            return
        widget = self._make_playlist_item_widget(self.playlist_items[index], index)
        list_item = self.playlist_widget.item(row)
        list_item.setSizeHint(widget.sizeHint())
        self.playlist_widget.setItemWidget(list_item, widget)
        self._update_playlist_highlight(self.playlist.currentIndex())

    def _track_worker(self, worker):
        worker.finished.connect(lambda w=worker: self._meta_workers.remove(w)
                                if w in self._meta_workers else None)
        self._meta_workers.append(worker)
        worker.start()

    def _lookup_metadata(self, index, title, singer=""):
        """Query artist/album/cover in background for local songs."""
        worker = MetadataLookupWorker(index, title, singer)
        worker.found.connect(self._on_metadata_found)
        self._track_worker(worker)

    def _on_metadata_found(self, index, artist, album, cover_url=""):
        if not (0 <= index < len(self.playlist_items)):
            return
        item = self.playlist_items[index]
        if artist and (not item.get("singer") or item["singer"].strip().isdigit()):
            item["singer"] = artist
        if album and not item.get("album"):
            item["album"] = album
        url = item.get("url", "")
        local_path = QUrl(url).toLocalFile() if url.startswith("file:") else ""
        if local_path and os.path.isfile(local_path):
            write_audio_tags(local_path, title=item["title"], artist=item.get("singer", ""),
                             album=item.get("album", ""))
        self._refresh_playlist_row(index)
        if self.playlist.currentIndex() == index:
            self.now_singer.setText(item.get("singer", "") or "正在播放")
            self._update_song_display(index)
        self._save_playlist()
        if cover_url and not item.get("cover"):
            worker = CoverFetchWorker(cover_url)
            worker.cover.connect(lambda data, i=index: self._on_cover_fetched(i, data))
            self._track_worker(worker)

    def _on_cover_fetched(self, index, data):
        if not (0 <= index < len(self.playlist_items)) or not data:
            return
        item = self.playlist_items[index]
        item["cover"] = data
        url = item.get("url", "")
        local_path = QUrl(url).toLocalFile() if url.startswith("file:") else ""
        if local_path and os.path.isfile(local_path):
            write_audio_tags(local_path, cover_bytes=data)
        self._refresh_playlist_row(index)
        if self.playlist.currentIndex() == index:
            self._update_song_display(index)
        self._save_playlist()

    def change_song_cover(self, index):
        """Pick an image and apply it to both the list row cover and the player cover."""
        if not (0 <= index < len(self.playlist_items)):
            self.set_status("请先选择一首歌曲再更换封面")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "更换歌曲封面", "", "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*)")
        if not path:
            return
        pix = QPixmap(path)
        if pix.isNull():
            self.set_status("无法读取该图片，请换一张封面")
            return
        if pix.width() > 600 or pix.height() > 600:
            pix = pix.scaled(600, 600, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        buf = QBuffer()
        buf.open(QBuffer.ReadWrite)
        pix.save(buf, "JPEG", 88)
        data = buf.data()
        buf.close()
        if not data:
            self.set_status("封面转换失败")
            return
        item = self.playlist_items[index]
        item["cover"] = bytes(data)
        url = item.get("url", "")
        local_path = QUrl(url).toLocalFile() if url.startswith("file:") else ""
        if local_path and os.path.isfile(local_path):
            write_audio_tags(local_path, cover_bytes=item["cover"])
        self._refresh_playlist_row(index)
        if self.playlist.currentIndex() == index:
            self._update_song_display(index)
        self._save_playlist()
        self.set_status(f"已更换「{item.get('title', '歌曲')}」的封面")

    def _add_folder_header(self, name, count, on_delete=None, drop_folder=None,
                           collapsed=False, on_play=None, on_toggle=None):
        """Insert a drop-enabled library folder header row."""
        target = name if drop_folder is None else drop_folder
        header = LibraryFolderHeader(
            name, count,
            on_drop_song=lambda idxs, _n, t=target: self._on_drop_songs_to_folder(idxs, t),
            on_delete=on_delete, on_toggle=on_toggle, on_play=on_play,
            drop_target=target, collapsed=collapsed)
        list_item = QListWidgetItem()
        list_item.setFlags(Qt.NoItemFlags)
        list_item.setSizeHint(QSize(0, 40))
        self.playlist_widget.addItem(list_item)
        self.playlist_widget.setItemWidget(list_item, header)

    def _schedule_playlist_rebuild(self):
        """Rebuild the drawer on the next event tick so the sender widget is not deleted mid-signal."""
        timer = getattr(self, "_rebuild_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._populate_playlist_widget)
            self._rebuild_timer = timer
        timer.start(0)

    def _toggle_folder_collapse(self, key):
        if key in self._collapsed_folders:
            self._collapsed_folders.discard(key)
        else:
            self._collapsed_folders.add(key)
        self._save_playlist()
        self._schedule_playlist_rebuild()

    def _play_folder(self, folder_name):
        """Play only songs inside the given library folder."""
        indexes = [i for i, it in enumerate(self.playlist_items)
                   if it.get("folder", "") == folder_name]
        if not indexes:
            self.set_status("该歌库夹还没有歌曲，可把歌曲拖进来")
            return
        self._play_scope = None
        self._play_playlist_index(indexes[0])
        self._play_scope = folder_name
        label = folder_name or "未分类"
        self.set_status(f"正在播放「{label}」内的 {len(indexes)} 首歌曲")

    def _scope_indexes(self):
        """Song indexes allowed to auto-play under the current folder scope."""
        count = len(self.playlist_items)
        if self._play_scope is None:
            return list(range(count))
        return [i for i, it in enumerate(self.playlist_items)
                if it.get("folder", "") == self._play_scope]

    def _append_playlist_song_row(self, index, item):
        """Append a song row while keeping list-row <-> song-index mapping in sync."""
        widget = self._make_playlist_item_widget(item, index)
        list_item = QListWidgetItem()
        list_item.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
        list_item.setSizeHint(widget.sizeHint())
        row = self.playlist_widget.count()
        self.playlist_widget.addItem(list_item)
        self.playlist_widget.setItemWidget(list_item, widget)
        self._row_to_index[row] = index
        self._index_to_row[index] = row

    def _populate_playlist_widget(self):
        """Rebuild the drawer from library folders + songs, with song-index row mapping."""
        self.playlist_widget.clear()
        self._row_to_index = {}
        self._index_to_row = {}
        in_folder = set()
        for name in self.library_folders:
            songs = [(i, it) for i, it in enumerate(self.playlist_items)
                     if it.get("folder") == name]
            in_folder.update(i for i, _ in songs)
            collapsed = name in self._collapsed_folders
            self._add_folder_header(
                name, len(songs), collapsed=collapsed,
                on_delete=lambda n=name: self.delete_library_folder(n),
                on_play=lambda n=name: self._play_folder(n),
                on_toggle=lambda n=name: self._toggle_folder_collapse(n))
            if not collapsed:
                for i, item in songs:
                    self._append_playlist_song_row(i, item)
        uncategorized = [(i, it) for i, it in enumerate(self.playlist_items)
                         if i not in in_folder]
        if uncategorized:
            collapsed = "" in self._collapsed_folders
            self._add_folder_header(
                "未分类", len(uncategorized), drop_folder="", collapsed=collapsed,
                on_play=lambda: self._play_folder(""),
                on_toggle=lambda: self._toggle_folder_collapse(""))
            if not collapsed:
                for i, item in uncategorized:
                    self._append_playlist_song_row(i, item)
        self._update_playlist_highlight(self.playlist.currentIndex())

    def _apply_playlist_order(self, new_order):
        """Apply a new song order to playlist_items and QMediaPlaylist, then save."""
        if len(new_order) != len(self.playlist_items):
            return
        old_items = self.playlist_items
        items = [old_items[i] for i in new_order]
        was_playing = self.player.state() == QMediaPlayer.PlayingState
        pos = self.player.position()
        current_url = self.playlist.currentMedia().canonicalUrl().toString()
        self.playlist.clear()
        self.playlist_items = items
        for it in items:
            self.playlist.addMedia(QMediaContent(QUrl(it["url"])))
        new_idx = next((i for i, it in enumerate(items) if it["url"] == current_url), -1)
        if new_idx >= 0:
            self.playlist.setCurrentIndex(new_idx)
            if was_playing:
                self.player.play()
                if pos > 0:
                    self.player.setPosition(pos)
        self._populate_playlist_widget()
        self._save_playlist()

    def _move_playlist_song(self, index, delta):
        """Move a song one position up/down within its folder and auto-save."""
        target = index + delta
        if not (0 <= index < len(self.playlist_items)) or not (0 <= target < len(self.playlist_items)):
            return
        if self.playlist_items[index].get("folder", "") != self.playlist_items[target].get("folder", ""):
            return
        order = list(range(len(self.playlist_items)))
        order[index], order[target] = order[target], order[index]
        self._apply_playlist_order(order)
        self.set_status("已调整歌曲顺序并自动保存")

    def create_library_folder(self):
        """Create a virtual library folder; songs can then be dragged into it."""
        name, ok = QInputDialog.getText(self, "新建歌库夹", "请输入歌库夹名称：")
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        if name == "未分类" or name in self.library_folders:
            QMessageBox.information(self, "新建歌库夹", "该歌库夹已存在，或名称不能使用")
            return
        self.library_folders.append(name)
        self._save_playlist()
        self._schedule_playlist_rebuild()
        self.set_status(f"已新建歌库夹「{name}」，把歌曲拖到它上面即可归类")

    def rename_library_folder(self, old_name):
        name, ok = QInputDialog.getText(self, "重命名歌库夹", "新的歌库夹名称：", text=old_name)
        if not ok:
            return
        name = name.strip()
        if not name or name == "未分类" or name in self.library_folders:
            QMessageBox.information(self, "重命名歌库夹", "该歌库夹已存在，或名称不能使用")
            return
        idx = self.library_folders.index(old_name)
        self.library_folders[idx] = name
        for item in self.playlist_items:
            if item.get("folder") == old_name:
                item["folder"] = name
        self._save_playlist()
        self._schedule_playlist_rebuild()
        self.set_status(f"歌库夹已重命名为「{name}」")

    def delete_library_folder(self, name):
        if name not in self.library_folders:
            return
        reply = QMessageBox.question(
            self, "删除歌库夹",
            f"确定删除歌库夹「{name}」吗？\n夹内歌曲将移到「未分类」，不会删除本地文件。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply != QMessageBox.Yes:
            return
        self.library_folders.remove(name)
        self._collapsed_folders.discard(name)
        if self._play_scope == name:
            self._play_scope = None
        for item in self.playlist_items:
            if item.get("folder") == name:
                item["folder"] = ""
        self._save_playlist()
        self._schedule_playlist_rebuild()
        self.set_status(f"已删除歌库夹「{name}」，歌曲已移到未分类")

    def _on_drop_songs_to_folder(self, song_indexes, folder_name):
        """Assign one or multiple dragged songs to a library folder ('' = uncategorized)."""
        valid = [i for i in song_indexes if 0 <= i < len(self.playlist_items)]
        if not valid:
            return
        changed = 0
        for i in valid:
            if self.playlist_items[i].get("folder", "") != folder_name:
                self.playlist_items[i]["folder"] = folder_name
                changed += 1
        if not changed:
            return
        if changed > 1:
            self.playlist_widget.clearSelection()
            self._update_delete_checked_button()
        self._save_playlist()
        self._schedule_playlist_rebuild()
        label = folder_name or "未分类"
        if changed == 1:
            title = self.playlist_items[valid[0]].get("title") or "歌曲"
            self.set_status(f"已将「{title}」移入「{label}」")
        else:
            self.set_status(f"已将 {changed} 首歌曲移入「{label}」")

    def build_classic_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Header ----
        header = QFrame(objectName="header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(24, 10, 24, 10)
        hl.addStretch()
        hl.addWidget(QLabel(f"v{APP_VERSION}", objectName="version"))
        hl.addSpacing(14)
        min_btn = QPushButton("─", objectName="win_btn")
        min_btn.clicked.connect(self.showMinimized)
        hl.addWidget(min_btn)
        max_btn = QPushButton("□", objectName="win_btn")
        max_btn.clicked.connect(self._toggle_maximize)
        hl.addWidget(max_btn)
        close_btn = QPushButton("✕", objectName="win_btn")
        close_btn.clicked.connect(self.close)
        hl.addWidget(close_btn)
        root.addWidget(header)

        # ---- Left: Player | Right: Download (fixed 50/50) ----
        body = EqualSplitter(self.build_player_panel(), self.build_download_panel())
        root.addWidget(body, 1)

        self.set_status("准备就绪 · 左侧播放，右侧搜索与下载")

    # ---------------- Left: playback ----------------
    def _open_bilibili(self, *_args):
        QDesktopServices.openUrl(QUrl(BILIBILI_URL))

    def _make_bilibili_label(self):
        name = ClickableLabel("B站", objectName="bilibili_label")
        name.setCursor(QCursor(Qt.PointingHandCursor))
        name.setToolTip("点击打开 B 站主页")
        name.setAlignment(Qt.AlignHCenter)
        name.clicked.connect(self._open_bilibili)
        return name

    def _build_bilibili_qr_box(self, size=150, spacing=6, with_label=True,
                               align=Qt.AlignBottom):
        """B 站二维码（可选下方文字），点击打开 B 站主页。"""
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(spacing)
        box.setAlignment(align)
        qr = ClickableLabel(objectName="bilibili_qr")
        qr.setFixedSize(size, size)
        qr.setAlignment(Qt.AlignCenter)
        qr.setCursor(QCursor(Qt.PointingHandCursor))
        qr.setToolTip("扫码或点击打开 B 站主页")
        if os.path.isfile(BILIBILI_QR_FILE):
            qr.setPixmap(QPixmap(BILIBILI_QR_FILE).scaled(
                size - 8, size - 8, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            qr.setText("二维码")
        qr.clicked.connect(self._open_bilibili)
        box.addWidget(qr, alignment=Qt.AlignHCenter)
        if with_label:
            box.addWidget(self._make_bilibili_label(), alignment=Qt.AlignHCenter)
        return box

    def build_player_panel(self):
        card = QFrame(objectName="card")
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(12)

        vinyl_wrap = QWidget()
        vinyl_wrap.setFixedHeight(420)
        vw = QVBoxLayout(vinyl_wrap)
        vw.setContentsMargins(90, 0, 0, 0)
        self.vinyl_cover = VinylCover(size=220)
        self.vinyl_cover.clicked.connect(
            lambda: self.change_song_cover(self.playlist.currentIndex()))
        if os.path.isfile(AVATAR_FILE):
            self.vinyl_cover.set_cover(QPixmap(AVATAR_FILE))
        vw.addStretch(4)
        vw.addWidget(self.vinyl_cover, alignment=Qt.AlignHCenter)
        vw.addStretch(1)
        v.addWidget(vinyl_wrap)

        self.build_cover_lyrics_row(v)

        v.addStretch(4)
        v.addSpacing(50)
        v.addStretch(1)

        self.seek_slider = QSlider(Qt.Horizontal, objectName="seek")
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setFixedHeight(12)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self.on_seek_released)
        self.seek_slider.installEventFilter(self)
        v.addWidget(self.seek_slider)

        # Volume control: speaker icon → click to expand slider
        self.volume_ctrl = VolumeControl(int(CONFIG.get("volume", 70)))
        self.volume_ctrl.slider.valueChanged.connect(self.on_volume_changed)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(20)
        left_block = QWidget()
        lb = QHBoxLayout(left_block)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(8)
        self.pl_toggle_btn = PlaylistToggleButton()
        self.pl_toggle_btn.clicked.connect(self.toggle_playlist_drawer)
        lb.addWidget(self.pl_toggle_btn)
        time_box = QHBoxLayout()
        time_box.setSpacing(4)
        self.time_cur = QLabel("00:00", objectName="time")
        self.time_total = QLabel(" / 00:00", objectName="time")
        time_box.addWidget(self.time_cur)
        time_box.addWidget(self.time_total)
        lb.addLayout(time_box)
        left_block.setFixedWidth(160)
        ctrl.addWidget(left_block)
        ctrl.addStretch(1)
        mid = QHBoxLayout()
        mid.setSpacing(24)
        prev_btn = IconButton("prev", objectName="transport_btn")
        prev_btn.setToolTip("上一首")
        prev_btn.clicked.connect(lambda: self.step_track(-1))
        self.play_btn = IconButton("play", objectName="play_btn")
        self.play_btn.setProperty("icon_color", "#FFFFFF")
        self.play_btn.setToolTip("播放 / 暂停")
        self.play_btn.clicked.connect(self.toggle_play)
        next_btn = IconButton("next", objectName="transport_btn")
        next_btn.setToolTip("下一首")
        next_btn.clicked.connect(lambda: self.step_track(1))
        mid.addWidget(prev_btn)
        mid.addWidget(self.play_btn)
        mid.addWidget(next_btn)
        mid.addWidget(self.volume_ctrl)
        ctrl.addLayout(mid)
        ctrl.addStretch(1)
        ctrl.addWidget(self.build_playback_extras())
        v.addLayout(ctrl)

        return card

    # ---------------- Right: search & download ----------------
    def build_download_progress_box(self):
        """下载进度条（含百分比、已下载大小与当前歌曲），空闲时隐藏。"""
        box = QWidget()
        box.setVisible(False)
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        self.dl_progress_label = QLabel("正在下载", objectName="hint")
        self.dl_progress = QProgressBar(objectName="dl_progress")
        self.dl_progress.setRange(0, 100)
        self.dl_progress.setValue(0)
        self.dl_progress.setTextVisible(True)
        self.dl_progress.setFormat("%p%")
        v.addWidget(self.dl_progress_label)
        v.addWidget(self.dl_progress)
        return box

    def add_source_chips(self, target_layout):
        """音源按钮居中排布，间距紧凑、文字完整显示。"""
        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        src_row.addStretch(1)
        src_row.addWidget(QLabel("音源", objectName="section"))
        src_row.addSpacing(4)
        self.chips = []
        for label, client_name in SOURCES:
            chip = QPushButton(label, objectName="chip")
            chip.setCheckable(True)
            chip.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            chip.setMinimumWidth(80)
            chip.setChecked(client_name in DEFAULT_SOURCES)
            chip.setProperty("client", client_name)
            src_row.addWidget(chip)
            self.chips.append(chip)
        src_row.addStretch(1)
        # 音源行隐藏，保留 chips 供搜索逻辑使用

    def _make_settings_button(self):
        btn = QPushButton("设置", objectName="ghost")
        btn.clicked.connect(self.open_settings)
        return btn

    def build_download_panel(self):
        card = QFrame(objectName="card")
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(12)

        self.add_source_chips(v)

        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self.search_input = QLineEdit(objectName="search")
        self.search_input.setPlaceholderText("输入歌曲名或歌手，例如：周杰伦 晴天")
        self.search_input.returnPressed.connect(self.search)
        self.search_btn = QPushButton("搜索", objectName="search_btn")
        self.search_btn.clicked.connect(self.search)
        self.stop_btn = QPushButton("停止", objectName="ghost")
        self.stop_btn.setToolTip("停止当前搜索")
        self.stop_btn.clicked.connect(self.stop_search)
        self.stop_btn.setVisible(False)
        dl_sel_btn = QPushButton("下载选中", objectName="ghost")
        dl_sel_btn.clicked.connect(self.download_selected)
        search_row.addWidget(self.search_input, 1)
        for btn in (self.search_btn, dl_sel_btn, self._make_settings_button(),
                    self.stop_btn):
            btn.setFixedHeight(30)
            search_row.addWidget(btn)
        v.addLayout(search_row)

        # Search progress bar
        self.search_progress = QProgressBar()
        self.search_progress.setRange(0, 100)
        self.search_progress.setValue(0)
        self.search_progress.setVisible(False)
        self.search_progress.setFixedHeight(6)
        v.addWidget(self.search_progress)

        self.dl_progress_box = self.build_download_progress_box()
        v.addWidget(self.dl_progress_box)

        self.table = QTableWidget()
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(["✓", "歌曲", "歌手", "专辑", "格式", "时长", "大小", "音源"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(int(CONFIG["row_height"]))
        hv = self.table.horizontalHeader()
        hv.setFixedHeight(28)
        hv.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 32)
        hv.setSectionResizeMode(1, QHeaderView.Stretch)
        hv.setSectionResizeMode(2, QHeaderView.Stretch)
        hv.setSectionResizeMode(3, QHeaderView.Stretch)
        for col in (4, 5, 6, 7):
            hv.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.table.doubleClicked.connect(self.download_selected)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_context_menu)
        v.addWidget(self.table, 1)

        bar = QHBoxLayout()
        self.status_label = QLabel("准备就绪", objectName="status")
        self.status_label.setVisible(False)
        self.progress = QProgressBar(objectName="dl_progress")
        self.progress.setFixedWidth(200)
        self.progress.setTextVisible(True)
        self.progress.setFormat("%p%")
        self.progress.setVisible(False)
        bar.addWidget(self.status_label, 1)
        bar.addWidget(self.progress)
        v.addLayout(bar)
        return card

    # ---------------- Style: Glassmorphism Dark ----------------
    def build_glass_dark_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame(objectName="header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(24, 10, 24, 10)
        hl.addStretch()
        hl.addWidget(QLabel(f"v{APP_VERSION}", objectName="version"))
        hl.addSpacing(14)
        min_btn = QPushButton("─", objectName="win_btn")
        min_btn.clicked.connect(self.showMinimized)
        hl.addWidget(min_btn)
        max_btn = QPushButton("□", objectName="win_btn")
        max_btn.clicked.connect(self._toggle_maximize)
        hl.addWidget(max_btn)
        close_btn = QPushButton("✕", objectName="win_btn")
        close_btn.clicked.connect(self.close)
        hl.addWidget(close_btn)
        root.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(16, 12, 16, 16)
        body.setSpacing(14)

        # ---- 左：大封面 + 播放信息 + 控制条 ----
        left = QFrame(objectName="card")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(28, 24, 28, 20)
        lv.setSpacing(16)

        self.vinyl_cover = VinylCover(size=220)
        self.vinyl_cover.clicked.connect(
            lambda: self.change_song_cover(self.playlist.currentIndex()))
        if os.path.isfile(AVATAR_FILE):
            self.vinyl_cover.set_cover(QPixmap(AVATAR_FILE))
        vinyl_wrap = QWidget()
        vinyl_wrap.setFixedHeight(270)
        vw = QVBoxLayout(vinyl_wrap)
        vw.setContentsMargins(0, 0, 0, 0)
        vw.addStretch(3)
        vw.addWidget(self.vinyl_cover, alignment=Qt.AlignHCenter)
        vw.addStretch(1)
        lv.addWidget(vinyl_wrap)

        self.build_cover_lyrics_row(lv)

        self.seek_slider = QSlider(Qt.Horizontal, objectName="seek")
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setFixedHeight(12)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self.on_seek_released)
        self.seek_slider.installEventFilter(self)
        lv.addWidget(self.seek_slider)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(24)
        left_block = QWidget()
        lb = QHBoxLayout(left_block)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(8)
        self.pl_toggle_btn = PlaylistToggleButton()
        self.pl_toggle_btn.clicked.connect(self.toggle_playlist_drawer)
        lb.addWidget(self.pl_toggle_btn)
        time_box = QHBoxLayout()
        time_box.setSpacing(4)
        self.time_cur = QLabel("00:00", objectName="time")
        self.time_total = QLabel(" / 00:00", objectName="time")
        time_box.addWidget(self.time_cur)
        time_box.addWidget(self.time_total)
        lb.addLayout(time_box)
        left_block.setFixedWidth(160)
        ctrl.addWidget(left_block)
        ctrl.addStretch(1)
        mid = QHBoxLayout()
        mid.setSpacing(24)
        prev_btn = IconButton("prev", objectName="transport_btn")
        prev_btn.setToolTip("上一首")
        prev_btn.clicked.connect(lambda: self.step_track(-1))
        self.play_btn = IconButton("play", objectName="play_btn")
        self.play_btn.setProperty("icon_color", "#FFFFFF")
        self.play_btn.setToolTip("播放 / 暂停")
        self.play_btn.clicked.connect(self.toggle_play)
        next_btn = IconButton("next", objectName="transport_btn")
        next_btn.setToolTip("下一首")
        next_btn.clicked.connect(lambda: self.step_track(1))
        mid.addWidget(prev_btn)
        mid.addWidget(self.play_btn)
        mid.addWidget(next_btn)
        # Volume control: speaker icon → click to expand slider
        self.volume_ctrl = VolumeControl(int(CONFIG.get("volume", 70)))
        self.volume_ctrl.slider.valueChanged.connect(self.on_volume_changed)
        mid.addWidget(self.volume_ctrl)
        ctrl.addLayout(mid)
        ctrl.addStretch(1)
        ctrl.addWidget(self.build_playback_extras())
        lv.addLayout(ctrl)

        body.addWidget(left, 5)

        # ---- 右：搜索下载（复用通用面板） ----
        right = QFrame(objectName="card")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(18, 16, 18, 16)
        rv.setSpacing(12)
        rv.addLayout(self.build_search_controls())
        rv.addWidget(self.build_result_table(), 1)
        rv.addLayout(self.build_status_bar())
        body.addWidget(right, 6)

        root.addLayout(body, 1)
        self.set_status("毛玻璃暗色 · 左侧大封面播放，右侧搜索下载")

    # ---------------- Style: Apple Minimal ----------------
    def build_apple_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame(objectName="header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(24, 10, 24, 10)
        hl.addStretch()
        hl.addWidget(QLabel(f"v{APP_VERSION}", objectName="version"))
        hl.addSpacing(14)
        min_btn = QPushButton("─", objectName="win_btn")
        min_btn.clicked.connect(self.showMinimized)
        hl.addWidget(min_btn)
        max_btn = QPushButton("□", objectName="win_btn")
        max_btn.clicked.connect(self._toggle_maximize)
        hl.addWidget(max_btn)
        close_btn = QPushButton("✕", objectName="win_btn")
        close_btn.clicked.connect(self.close)
        hl.addWidget(close_btn)
        root.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(16, 12, 16, 16)
        body.setSpacing(14)

        # ---- 左：极简播放（无封面，纯文字 + 控制条） ----
        left = QFrame(objectName="card")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(32, 32, 32, 24)
        lv.setSpacing(18)

        self.build_cover_lyrics_row(lv)

        self.seek_slider = QSlider(Qt.Horizontal, objectName="seek")
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setFixedHeight(12)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self.on_seek_released)
        self.seek_slider.installEventFilter(self)
        lv.addWidget(self.seek_slider)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(24)
        left_block = QWidget()
        lb = QHBoxLayout(left_block)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(8)
        self.pl_toggle_btn = PlaylistToggleButton()
        self.pl_toggle_btn.clicked.connect(self.toggle_playlist_drawer)
        lb.addWidget(self.pl_toggle_btn)
        time_box = QHBoxLayout()
        time_box.setSpacing(4)
        self.time_cur = QLabel("00:00", objectName="time")
        self.time_total = QLabel(" / 00:00", objectName="time")
        time_box.addWidget(self.time_cur)
        time_box.addWidget(self.time_total)
        lb.addLayout(time_box)
        left_block.setFixedWidth(160)
        ctrl.addWidget(left_block)
        ctrl.addStretch(1)
        mid = QHBoxLayout()
        mid.setSpacing(24)
        prev_btn = IconButton("prev", objectName="transport_btn")
        prev_btn.setToolTip("上一首")
        prev_btn.clicked.connect(lambda: self.step_track(-1))
        self.play_btn = IconButton("play", objectName="play_btn")
        self.play_btn.setProperty("icon_color", "#FFFFFF")
        self.play_btn.setToolTip("播放 / 暂停")
        self.play_btn.clicked.connect(self.toggle_play)
        next_btn = IconButton("next", objectName="transport_btn")
        next_btn.setToolTip("下一首")
        next_btn.clicked.connect(lambda: self.step_track(1))
        mid.addWidget(prev_btn)
        mid.addWidget(self.play_btn)
        mid.addWidget(next_btn)
        # Volume control: speaker icon → click to expand slider
        self.volume_ctrl = VolumeControl(int(CONFIG.get("volume", 70)))
        self.volume_ctrl.slider.valueChanged.connect(self.on_volume_changed)
        mid.addWidget(self.volume_ctrl)
        ctrl.addLayout(mid)
        ctrl.addStretch(1)
        ctrl.addWidget(self.build_playback_extras())
        lv.addLayout(ctrl)

        body.addWidget(left, 4)

        # ---- 右：搜索下载 ----
        right = QFrame(objectName="card")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(18, 16, 18, 16)
        rv.setSpacing(12)
        rv.addLayout(self.build_search_controls())
        rv.addWidget(self.build_result_table(), 1)
        rv.addLayout(self.build_status_bar())
        body.addWidget(right, 7)

        root.addLayout(body, 1)
        self.set_status("极简优雅 · 左侧纯文字播放，右侧搜索下载")

    # ---------------- Style: Spotify Sidebar ----------------
    def build_spotify_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 侧边导航 ----
        nav = QFrame(objectName="card")
        nav.setFixedWidth(180)
        nv = QVBoxLayout(nav)
        nv.setContentsMargins(14, 20, 14, 16)
        nv.setSpacing(6)
        nv.addSpacing(10)

        self.nav_stack = QStackedWidget()
        self.nav_pages = {}

        def nav_btn(key, text):
            btn = QPushButton(text, objectName="nav_btn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _=False, k=key: self.switch_nav(k))
            nv.addWidget(btn)
            self.nav_buttons[key] = btn
            return btn

        nav_btn("player", "播放")
        nav_btn("download", "搜索下载")
        nv.addStretch()

        # 页面：播放页（含播放列表）/ 下载页
        self.nav_pages["player"] = self.build_spotify_player_page()
        self.nav_pages["download"] = self.build_spotify_download_page()
        for page in self.nav_pages.values():
            self.nav_stack.addWidget(page)

        root.addWidget(nav)
        root.addWidget(self.nav_stack, 1)
        self.switch_nav("player")
        self.set_status("侧边栏布局 · 左侧导航切换播放 / 下载页")

    def switch_nav(self, key):
        if key in self.nav_pages:
            self.nav_stack.setCurrentWidget(self.nav_pages[key])
        for k, btn in self.nav_buttons.items():
            btn.setChecked(k == key)

    def build_spotify_player_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(14)

        self.build_cover_lyrics_row(v)

        v.addStretch(2)
        v.addSpacing(200)
        v.addStretch(1)

        self.seek_slider = QSlider(Qt.Horizontal, objectName="seek")
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setFixedHeight(12)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self.on_seek_released)
        self.seek_slider.installEventFilter(self)
        v.addWidget(self.seek_slider)

        # Volume control: speaker icon → click to expand slider
        self.volume_ctrl = VolumeControl(int(CONFIG.get("volume", 70)))
        self.volume_ctrl.slider.valueChanged.connect(self.on_volume_changed)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(24)
        left_block = QWidget()
        lb = QHBoxLayout(left_block)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(8)
        self.pl_toggle_btn = PlaylistToggleButton()
        self.pl_toggle_btn.clicked.connect(self.toggle_playlist_drawer)
        lb.addWidget(self.pl_toggle_btn)
        time_box = QHBoxLayout()
        time_box.setSpacing(4)
        self.time_cur = QLabel("00:00", objectName="time")
        self.time_total = QLabel(" / 00:00", objectName="time")
        time_box.addWidget(self.time_cur)
        time_box.addWidget(self.time_total)
        lb.addLayout(time_box)
        left_block.setFixedWidth(160)
        ctrl.addWidget(left_block)
        ctrl.addStretch(1)
        mid = QHBoxLayout()
        mid.setSpacing(24)
        prev_btn = IconButton("prev", objectName="transport_btn")
        prev_btn.clicked.connect(lambda: self.step_track(-1))
        self.play_btn = IconButton("play", objectName="play_btn")
        self.play_btn.setProperty("icon_color", "#FFFFFF")
        self.play_btn.clicked.connect(self.toggle_play)
        next_btn = IconButton("next", objectName="transport_btn")
        next_btn.clicked.connect(lambda: self.step_track(1))
        mid.addWidget(prev_btn)
        mid.addWidget(self.play_btn)
        mid.addWidget(next_btn)
        # Volume control: speaker icon → click to expand slider
        self.volume_ctrl = VolumeControl(int(CONFIG.get("volume", 70)))
        self.volume_ctrl.slider.valueChanged.connect(self.on_volume_changed)
        mid.addWidget(self.volume_ctrl)
        ctrl.addLayout(mid)
        ctrl.addStretch(1)
        ctrl.addWidget(self.build_playback_extras())
        v.addLayout(ctrl)

        return w

    def build_spotify_download_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(12)
        v.addLayout(self.build_search_controls())
        v.addWidget(self.build_result_table(), 1)
        v.addLayout(self.build_status_bar())
        return w

    # ---------------- Style: Lyrics Immersive ----------------
    def build_lyrics_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame(objectName="header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(24, 10, 24, 10)
        hl.addStretch()
        hl.addWidget(QLabel(f"v{APP_VERSION}", objectName="version"))
        hl.addSpacing(14)
        min_btn = QPushButton("─", objectName="win_btn")
        min_btn.clicked.connect(self.showMinimized)
        hl.addWidget(min_btn)
        max_btn = QPushButton("□", objectName="win_btn")
        max_btn.clicked.connect(self._toggle_maximize)
        hl.addWidget(max_btn)
        close_btn = QPushButton("✕", objectName="win_btn")
        close_btn.clicked.connect(self.close)
        hl.addWidget(close_btn)
        root.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(16, 12, 16, 16)
        body.setSpacing(14)

        # ---- 左：黑胶唱片 + 歌词 ----
        left = QFrame(objectName="card")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(24, 20, 24, 18)
        lv.setSpacing(12)

        self.vinyl_cover = VinylCover(size=220)
        self.vinyl_cover.clicked.connect(
            lambda: self.change_song_cover(self.playlist.currentIndex()))
        if os.path.isfile(AVATAR_FILE):
            self.vinyl_cover.set_cover(QPixmap(AVATAR_FILE))
        vinyl_wrap = QWidget()
        vinyl_wrap.setFixedHeight(270)
        vw = QVBoxLayout(vinyl_wrap)
        vw.setContentsMargins(0, 0, 0, 0)
        vw.addStretch(3)
        vw.addWidget(self.vinyl_cover, alignment=Qt.AlignHCenter)
        vw.addStretch(1)
        lv.addWidget(vinyl_wrap)

        self.build_cover_lyrics_row(lv)

        self.seek_slider = QSlider(Qt.Horizontal, objectName="seek")
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setFixedHeight(12)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self.on_seek_released)
        self.seek_slider.installEventFilter(self)
        lv.addWidget(self.seek_slider)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(24)
        left_block = QWidget()
        lb = QHBoxLayout(left_block)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(8)
        self.pl_toggle_btn = PlaylistToggleButton()
        self.pl_toggle_btn.clicked.connect(self.toggle_playlist_drawer)
        lb.addWidget(self.pl_toggle_btn)
        time_box = QHBoxLayout()
        time_box.setSpacing(4)
        self.time_cur = QLabel("00:00", objectName="time")
        self.time_total = QLabel(" / 00:00", objectName="time")
        time_box.addWidget(self.time_cur)
        time_box.addWidget(self.time_total)
        lb.addLayout(time_box)
        left_block.setFixedWidth(160)
        ctrl.addWidget(left_block)
        ctrl.addStretch(1)
        mid = QHBoxLayout()
        mid.setSpacing(24)
        prev_btn = IconButton("prev", objectName="transport_btn")
        prev_btn.clicked.connect(lambda: self.step_track(-1))
        self.play_btn = IconButton("play", objectName="play_btn")
        self.play_btn.setProperty("icon_color", "#FFFFFF")
        self.play_btn.clicked.connect(self.toggle_play)
        next_btn = IconButton("next", objectName="transport_btn")
        next_btn.clicked.connect(lambda: self.step_track(1))
        mid.addWidget(prev_btn)
        mid.addWidget(self.play_btn)
        mid.addWidget(next_btn)
        # Volume control: speaker icon → click to expand slider
        self.volume_ctrl = VolumeControl(int(CONFIG.get("volume", 70)))
        self.volume_ctrl.slider.valueChanged.connect(self.on_volume_changed)
        mid.addWidget(self.volume_ctrl)
        ctrl.addLayout(mid)
        ctrl.addStretch(1)
        ctrl.addWidget(self.build_playback_extras())
        lv.addLayout(ctrl)

        body.addWidget(left, 5)

        # ---- 右：搜索下载 ----
        right = QFrame(objectName="card")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(18, 16, 18, 16)
        rv.setSpacing(12)
        rv.addLayout(self.build_search_controls())
        rv.addWidget(self.build_result_table(), 1)
        rv.addLayout(self.build_status_bar())
        body.addWidget(right, 6)

        root.addLayout(body, 1)
        self.set_status("歌词沉浸 · 黑胶唱片 + 歌词视图（歌词功能即将上线）")

    # ---------------- Shared sub-builders ----------------
    def build_search_controls(self):
        """音源 chips + 搜索框 + 音质选择 + 搜索按钮。"""
        box = QVBoxLayout()
        box.setSpacing(10)

        self.add_source_chips(box)

        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self.search_input = QLineEdit(objectName="search")
        self.search_input.setPlaceholderText("输入歌曲名或歌手，例如：周杰伦 晴天")
        self.search_input.returnPressed.connect(self.search)
        self.search_btn = QPushButton("搜索", objectName="search_btn")
        self.search_btn.clicked.connect(self.search)
        self.stop_btn = QPushButton("停止", objectName="ghost")
        self.stop_btn.setToolTip("停止当前搜索")
        self.stop_btn.clicked.connect(self.stop_search)
        self.stop_btn.setVisible(False)
        dl_sel_btn = QPushButton("下载选中", objectName="ghost")
        dl_sel_btn.clicked.connect(self.download_selected)
        search_row.addWidget(self.search_input, 1)
        for btn in (self.search_btn, dl_sel_btn, self._make_settings_button(),
                    self.stop_btn):
            btn.setFixedHeight(30)
            search_row.addWidget(btn)
        box.addLayout(search_row)

        # Search progress bar
        self.search_progress = QProgressBar()
        self.search_progress.setRange(0, 100)
        self.search_progress.setValue(0)
        self.search_progress.setVisible(False)
        self.search_progress.setFixedHeight(6)
        box.addWidget(self.search_progress)

        self.dl_progress_box = self.build_download_progress_box()
        box.addWidget(self.dl_progress_box)

        return box

    def build_result_table(self):
        table = QTableWidget()
        table.setColumnCount(8)
        table.setHorizontalHeaderLabels(["✓", "歌曲", "歌手", "专辑", "格式", "时长", "大小", "音源"])
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.verticalHeader().setDefaultSectionSize(int(CONFIG["row_height"]))
        hv = table.horizontalHeader()
        hv.setFixedHeight(28)
        hv.setSectionResizeMode(0, QHeaderView.Fixed)
        table.setColumnWidth(0, 32)
        hv.setSectionResizeMode(1, QHeaderView.Stretch)
        hv.setSectionResizeMode(2, QHeaderView.Stretch)
        hv.setSectionResizeMode(3, QHeaderView.Stretch)
        for col in (4, 5, 6, 7):
            hv.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        table.doubleClicked.connect(self.download_selected)
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(self.show_context_menu)
        self.table = table
        return table

    def build_status_bar(self):
        bar = QHBoxLayout()
        self.status_label = QLabel("准备就绪", objectName="status")
        self.status_label.setVisible(False)
        self.progress = QProgressBar(objectName="dl_progress")
        self.progress.setFixedWidth(200)
        self.progress.setTextVisible(True)
        self.progress.setFormat("%p%")
        self.progress.setVisible(False)
        bar.addWidget(self.status_label, 1)
        bar.addWidget(self.progress)
        return bar

    # ---------------- Player logic ----------------
    @staticmethod
    def _norm_song_text(text, strip_brackets=False):
        s = str(text or "").lower()
        if strip_brackets:
            s = re.sub(r"[（(【\[][^）)】\]]*[）)】\]]", "", s)
        return re.sub(r"[\s\-_—·.,，。!！?？'\"`~:：/\\|]+", "", s)

    def _find_similar_songs(self, title, singer):
        """Return [(kind, entry)] for exact or near-duplicate songs already in the list."""
        t = self._norm_song_text(title)
        s = self._norm_song_text(singer)
        if not t:
            return []
        t_plain = self._norm_song_text(title, True)
        matches = []
        for it in self.playlist_items:
            nt = self._norm_song_text(it.get("title", ""))
            if not nt:
                continue
            ns = self._norm_song_text(it.get("singer", ""))
            if s and ns and s != ns and difflib.SequenceMatcher(None, s, ns).ratio() < 0.8:
                continue
            if nt == t:
                kind = "同名"
            else:
                nt_plain = self._norm_song_text(it.get("title", ""), True)
                short = min(len(t_plain), len(nt_plain))
                ratio = difflib.SequenceMatcher(None, t_plain, nt_plain).ratio()
                if short < 2 or not (ratio >= 0.8 or (short >= 3 and (
                        t_plain in nt_plain or nt_plain in t_plain))):
                    continue
                kind = "相似"
            matches.append((kind, it))
        return matches

    def _confirm_duplicate_song(self, title, singer, for_download=False):
        """Warn when the playlist already has an identical or similar song.

        Returns True to continue, False to skip (no download, no file saved).
        """
        matches = self._find_similar_songs(title, singer)
        if not matches:
            return True
        lines = []
        for kind, it in matches[:5]:
            name = (it.get("title") or "未知歌曲").strip()
            artist = (it.get("singer") or "").strip()
            lines.append(f"• {name}" + (f" - {artist}" if artist else "") + f"（{kind}）")
        if len(matches) > 5:
            lines.append(f"…等共 {len(matches)} 首")
        detail = "\n".join(lines)
        box = QMessageBox(self)
        box.setWindowTitle("发现同名/相似歌曲")
        box.setText(f"播放列表中已有同名或相似歌曲：\n{detail}\n\n" +
                    ("是否仍要下载并加入？" if for_download else "是否仍要加入播放列表？"))
        box.setIcon(QMessageBox.Question)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.button(QMessageBox.Yes).setText("仍然下载" if for_download else "仍然加入")
        box.button(QMessageBox.No).setText("不下载" if for_download else "不加入")
        box.setDefaultButton(QMessageBox.No)
        return box.exec_() == QMessageBox.Yes

    def add_to_playlist(self, title, singer, media_url, album="", lyric="", cover=None,
                        play_now=False, folder="", rebuild=True,
                        check_duplicate=False):
        if not media_url:
            self.set_status("该歌曲没有可播放的链接，可先下载后再播放本地文件")
            return False
        embedded_cover = None
        url_obj = QUrl(media_url)
        if url_obj.isLocalFile():
            local_path = url_obj.toLocalFile()
            if os.path.isfile(local_path):
                c, l = self._extract_local_media(local_path)
                embedded_cover = c
                if not lyric and l:
                    lyric = l
                tag_title, tag_artist, tag_album = read_audio_tags(local_path)
                if not title:
                    title = tag_title
                if not singer or singer.strip().isdigit():
                    singer = tag_artist
                if not album:
                    album = tag_album
        if check_duplicate and not self._confirm_duplicate_song(title, singer):
            return False
        index = len(self.playlist_items)
        self.playlist.addMedia(QMediaContent(QUrl(media_url)))
        self.playlist_items.append({
            "title": title, "singer": singer, "album": album,
            "lyric": lyric, "cover": cover or embedded_cover, "url": media_url,
            "folder": folder,
        })
        if rebuild:
            self._populate_playlist_widget()
        else:
            self._append_playlist_song_row(index, self.playlist_items[-1])
        self._save_playlist()
        if url_obj.isLocalFile() and not embedded_cover and title:
            self._lookup_metadata(index, title, singer)
        if play_now:
            self._play_scope = None
            self.playlist.setCurrentIndex(index)
            self.player.setVolume(int(CONFIG.get("volume", 70)))
            self.player.play()
        return True

    def play_song(self, song, play_now=True):
        title = song.get("song_name") or "未知歌曲"
        singer = song.get("singers") or ""
        album = song.get("album") or ""
        lyric = song.get("lyric") or ""
        url = song.get("download_url")
        return self.add_to_playlist(title, singer, url, album=album, lyric=lyric,
                                    play_now=play_now, check_duplicate=True)

    def toggle_play(self):
        if self.playlist.isEmpty():
            self.set_status("播放列表为空：可从右侧播放歌曲，或导入本地音频")
            return
        if self.player.state() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.setVolume(int(CONFIG.get("volume", 70)))
            self.player.play()

    def _on_current_song_clicked(self):
        """点击顶部歌名/歌手：有歌时播放/暂停，无歌时打开播放列表。"""
        if self.playlist.isEmpty():
            self.toggle_playlist_drawer()
        else:
            self.toggle_play()

    def on_volume_changed(self, val):
        self.player.setVolume(val)
        if hasattr(self, "volume_ctrl"):
            self.volume_ctrl.label.setText(str(val))
        CONFIG["volume"] = val
        save_config()

    def on_seek_released(self):
        self._seeking = False
        if self.player.duration() > 0:
            self.player.setPosition(int(self.seek_slider.value() / 1000 * self.player.duration()))

    def on_player_position(self, pos):
        duration = self.player.duration()
        if self.player._player.mediaStatus() == QMediaPlayer.EndOfMedia:
            self._seeking = False
            self.seek_slider.setValue(0)
            self.time_cur.setText("00:00")
            return
        if (not self._seeking or pos < 100) and duration > 0:
            self.seek_slider.setValue(int(pos / duration * 1000))
        self.time_cur.setText(fmt_time(pos))
        # Highlight current lyric line with karaoke-style per-character progress
        if hasattr(self, "lyrics_view") and self.lyrics_lines:
            self.lyrics_view.set_progress(pos / 1000.0)

    def on_player_duration(self, duration):
        self.time_total.setText(f" / {fmt_time(duration)}")

    def on_player_state(self, state):
        self.play_btn.set_icon_kind("pause" if state == QMediaPlayer.PlayingState else "play")
        if hasattr(self, "vinyl_cover"):
            self.vinyl_cover.set_spinning(state == QMediaPlayer.PlayingState)
        # Fallback: some backends emit StoppedState without EndOfMedia
        if (state == QMediaPlayer.StoppedState
                and self.player._player.mediaStatus() == QMediaPlayer.EndOfMedia
                and not getattr(self, "_handling_end", False)):
            self.on_media_status(QMediaPlayer.EndOfMedia)

    def on_player_error(self, _err):
        text = self.player.errorString() or "音频格式或网络链接不可用"
        self.set_status(f"播放失败：{text[:120]}，可先下载后再播放本地文件")

    def on_media_status(self, status):
        if status != QMediaPlayer.EndOfMedia:
            return
        if getattr(self, "_handling_end", False):
            return
        self._handling_end = True
        QTimer.singleShot(300, lambda: setattr(self, "_handling_end", False))
        self._seeking = False
        self.seek_slider.setValue(0)
        self.time_cur.setText("00:00")
        idx = self.playlist.currentIndex()
        candidates = self._scope_indexes()
        if not candidates:
            return
        mode = self.playlist.playbackMode()
        if mode == QMediaPlaylist.CurrentItemInLoop:
            self.player.replay()
            return
        if mode == QMediaPlaylist.CurrentItemOnce:
            self.player.stop()
            return
        pos = candidates.index(idx) if idx in candidates else -1
        if mode == QMediaPlaylist.Sequential:
            if 0 <= pos < len(candidates) - 1:
                self.playlist.setCurrentIndex(candidates[pos + 1])
            else:
                self.player.stop()
        elif mode == QMediaPlaylist.Random:
            target = self._pick_random_index(candidates, idx)
            if target == idx:
                self.player.replay()
            else:
                self.playlist.setCurrentIndex(target)
        else:  # QMediaPlaylist.Loop
            if len(candidates) == 1:
                self.player.replay()
            else:
                nxt = candidates[(pos + 1) % len(candidates)] if pos >= 0 else candidates[0]
                self.playlist.setCurrentIndex(nxt)

    def _pick_random_index(self, candidates, current):
        """Pick a random song from candidates, avoiding immediate repeats."""
        pool = [i for i in candidates if i != current]
        if not pool:
            return current if current in candidates else (candidates[0] if candidates else None)
        recent = set(self._shuffle_history[-min(3, len(self._shuffle_history)):])
        fresh = [i for i in pool if i not in recent]
        target = random.choice(fresh or pool)
        if current in candidates:
            self._shuffle_history.append(current)
            if len(self._shuffle_history) > 50:
                self._shuffle_history = self._shuffle_history[-50:]
        return target

    def step_track(self, delta):
        """Previous/next track within the current playback scope and mode."""
        candidates = self._scope_indexes()
        if not candidates:
            return
        idx = self.playlist.currentIndex()
        mode = self.playlist.playbackMode()
        if mode == QMediaPlaylist.Random and len(candidates) > 1:
            target = None
            if delta < 0 and self._shuffle_history:
                prev = self._shuffle_history.pop()
                if prev in candidates and prev != idx:
                    target = prev
            if target is None:
                target = self._pick_random_index(candidates, idx)
            self._play_playlist_index(target)
            return
        pos = candidates.index(idx) if idx in candidates else -1
        target = candidates[(pos + delta) % len(candidates)] if pos >= 0 else candidates[0]
        self._play_playlist_index(target)

    def on_playlist_index(self, index):
        self._seeking = False
        self.seek_slider.setValue(0)
        self.time_cur.setText("00:00")
        if 0 <= index < len(self.playlist_items):
            item = self.playlist_items[index]
            self.now_title.setText(item["title"])
            singer = item["singer"]
            if singer and singer.strip().isdigit():
                singer = ""
            self.now_singer.setText(singer or "正在播放")
            row = self._index_to_row.get(index)
            if row is not None:
                self.playlist_widget.setCurrentRow(row)
            self._update_playlist_highlight(index)
            self._update_song_display(index)
        elif self.playlist.isEmpty():
            self.now_title.setText("未播放")
            self.now_singer.setText("从右侧播放或导入本地音频")
            self.time_cur.setText("00:00")
            self.time_total.setText(" / 00:00")
            self.seek_slider.setValue(0)
            self.lyrics_lines = []
            if hasattr(self, "song_cover"):
                self.song_cover.set_info("", "")
                self.song_cover.set_cover(None)
            if hasattr(self, "lyrics_view"):
                self.lyrics_view.set_lyrics(["♪ 播放歌曲后显示歌词 ♪"])

    def _update_playlist_highlight(self, active_index):
        """Update PlaylistItemWidget selected state for visual highlight."""
        for i in range(self.playlist_widget.count()):
            w = self.playlist_widget.itemWidget(self.playlist_widget.item(i))
            if isinstance(w, PlaylistItemWidget):
                w.setProperty("selected", w._song_index == active_index)
                w.update()

    @staticmethod
    def _extract_local_media(path):
        """Extract embedded cover art (bytes) and lyrics (text) from a local audio file."""
        cover_bytes = None
        lyric_text = ""
        try:
            from mutagen import File as MutagenFile
            mf = MutagenFile(path)
            if mf is not None and mf.tags is not None:
                tags = mf.tags
                for key in tags.keys():
                    if key.startswith("APIC"):
                        cover_bytes = tags[key].data
                        break
                for key in tags.keys():
                    if key.startswith("USLT"):
                        lyric_text = str(tags[key].text)
                        break
                if not cover_bytes and getattr(mf, "pictures", None):
                    cover_bytes = mf.pictures[0].data
        except Exception:
            pass
        base = os.path.splitext(path)[0]
        if not lyric_text and os.path.isfile(base + ".lrc"):
            try:
                with open(base + ".lrc", "r", encoding="utf-8", errors="ignore") as f:
                    lyric_text = f.read()
            except Exception:
                pass
        if not cover_bytes:
            for cand in (base + ".jpg", base + ".png",
                         os.path.join(os.path.dirname(path), "cover.jpg"),
                         os.path.join(os.path.dirname(path), "folder.jpg")):
                if os.path.isfile(cand):
                    try:
                        with open(cand, "rb") as f:
                            cover_bytes = f.read()
                        break
                    except Exception:
                        pass
        return cover_bytes, lyric_text

    def _update_song_display(self, index):
        """Update the large song cover and lyrics view for the current track."""
        if not (0 <= index < len(self.playlist_items)):
            if not self.playlist_items:
                return
            display_index = 0
        else:
            display_index = index
        item = self.playlist_items[display_index]
        cover_pix = self._cover_pixmap(item)
        if hasattr(self, "song_cover"):
            singer = item.get("singer", "")
            if singer and singer.strip().isdigit():
                singer = ""
            self.song_cover.set_info(item.get("title", ""), singer)
            self.song_cover.set_cover(cover_pix)
        if hasattr(self, "vinyl_cover") and cover_pix:
            self.vinyl_cover.set_cover(cover_pix)
        self._load_lyrics_for_current_song(index)

    def _load_lyrics_for_current_song(self, index=None):
        """Load lyrics for the currently playing song from .lrc file or embedded metadata."""
        self.lyrics_lines = []
        if not hasattr(self, "lyrics_view"):
            return
        idx = self.playlist.currentIndex() if index is None else index
        if idx < 0 or idx >= len(self.playlist_items):
            return
        item = self.playlist_items[idx]
        url = item.get("url", "")
        # Try to find .lrc file next to the audio file
        lrc_path = None
        if url and not url.startswith("http"):
            # Local file
            audio_path = QUrl(url).toLocalFile() if url.startswith("file:") else url
            if os.path.isfile(audio_path):
                lrc_path = os.path.splitext(audio_path)[0] + ".lrc"
        lrc_text = ""
        # 1. 音频同目录的 .lrc 文件
        if lrc_path and os.path.isfile(lrc_path):
            try:
                with open(lrc_path, "r", encoding="utf-8") as f:
                    lrc_text = f.read()
            except Exception:
                pass
        # 2. 播放列表配置中已保存的歌词
        if not lrc_text and item.get("lyric"):
            lrc_text = item["lyric"]
        # 3. 按歌名/歌手缓存的歌词
        if not lrc_text:
            cache_path = self._lyric_cache_path(item.get("title", ""), item.get("singer", ""))
            if os.path.isfile(cache_path):
                try:
                    with open(cache_path, "r", encoding="utf-8") as f:
                        lrc_text = f.read()
                except Exception:
                    pass
        if lrc_text:
            self.lyrics_lines = self._parse_lrc(lrc_text)
        if self.lyrics_lines:
            item["lyric"] = lrc_text
            self.lyrics_view.set_lyrics([t for _, t in self.lyrics_lines],
                                        self._lyric_timings(self.lyrics_lines))
        else:
            self.lyrics_view.set_lyrics(["♪ 正在搜索歌词… ♪"])
            self._auto_search_lyrics(idx)

    @staticmethod
    def _parse_lrc(lrc_text):
        """Parse LRC text into [(seconds, text)] list."""
        import re
        lines = []
        pattern = re.compile(r"\[(\d{2}):(\d{2})(?:\.(\d{2,3}))?\]")
        for raw_line in lrc_text.split("\n"):
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            matches = list(pattern.finditer(raw_line))
            if not matches:
                continue
            text = pattern.sub("", raw_line).strip()
            for m in matches:
                minute = int(m.group(1))
                second = int(m.group(2))
                frac = m.group(3) or "0"
                ms = int(frac.ljust(3, "0")[:3])
                t = minute * 60 + second + ms / 1000.0
                lines.append((t, text))
        lines.sort(key=lambda x: x[0])
        return lines

    def _play_playlist_index(self, index):
        if index is None or not (0 <= index < self.playlist.mediaCount()):
            return
        self._play_scope = None
        row = self._index_to_row.get(index)
        if row is not None:
            self.playlist_widget.setCurrentRow(row)
        if index == self.playlist.currentIndex():
            self.player.play()
        else:
            self.playlist.setCurrentIndex(index)

    def play_playlist_item(self, _item=None):
        index = self._row_to_index.get(self.playlist_widget.currentRow())
        self._play_playlist_index(index)

    def show_playlist_menu(self, pos):
        item = self.playlist_widget.itemAt(pos)
        widget = self.playlist_widget.itemWidget(item) if item is not None else None
        menu = QMenu(self)
        if isinstance(widget, LibraryFolderHeader):
            name = widget.folder_name
            if name == "未分类":
                return
            menu.addAction("重命名歌库夹", lambda: self.rename_library_folder(name))
            menu.addAction("删除歌库夹", lambda: self.delete_library_folder(name))
            menu.exec_(QCursor.pos())
            return
        if not isinstance(widget, PlaylistItemWidget):
            menu.addAction("全选", lambda: self.playlist_widget.selectAll())
            menu.addAction("取消选择", lambda: self.playlist_widget.clearSelection())
            menu.exec_(QCursor.pos())
            return
        index = widget._song_index
        menu.addAction("播放", lambda: self._play_playlist_index(index))
        menu.addAction("更换封面", lambda: self.change_song_cover(index))
        if 0 <= index < len(self.playlist_items):
            entry = self.playlist_items[index]
            folder = entry.get("folder", "")
            if index > 0 and self.playlist_items[index - 1].get("folder", "") == folder:
                menu.addAction("上移", lambda: self._move_playlist_song(index, -1))
            if (index + 1 < len(self.playlist_items)
                    and self.playlist_items[index + 1].get("folder", "") == folder):
                menu.addAction("下移", lambda: self._move_playlist_song(index, 1))
        selected = self._selected_song_indexes()
        targets = selected if index in selected else [index]
        move_sub = menu.addMenu("归入歌库夹")
        for name in list(self.library_folders) + [""]:
            move_sub.addAction(name or "未分类",
                               lambda n=name, t=targets: self._on_drop_songs_to_folder(t, n))
        move_sub.addSeparator()
        move_sub.addAction("新建歌库夹…", self.create_library_folder)
        menu.addSeparator()
        menu.addAction("移除", lambda: self.remove_playlist_item(index))
        menu.addAction("完全删除（同时删除硬盘文件）",
                       lambda: self.delete_playlist_item_forever(index))
        menu.exec_(QCursor.pos())

    def delete_selected_playlist_item(self):
        """永久删除所有已选中的歌曲及其本地文件。"""
        rows = [r for r in self._selected_song_indexes()
                if 0 <= r < len(self.playlist_items)]
        if not rows:
            self.set_status("请先在播放列表中按住左键拖动选择要删除的歌曲")
            return
        titles = [self.playlist_items[r].get("title") or "未知歌曲" for r in rows]
        confirm = (f"确定要永久删除选中的 {len(rows)} 首歌曲吗？\n\n"
                   + "\n".join(titles[:12])
                   + ("\n…" if len(titles) > 12 else "")
                   + "\n\n此操作将直接从硬盘删除对应本地文件，不可恢复！")
        reply = QMessageBox.question(
            self, "完全删除", confirm, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply != QMessageBox.Yes:
            return
        failed = []
        for r in rows:
            entry = self.playlist_items[r]
            url = QUrl(entry.get("url", ""))
            if url.isLocalFile():
                path = url.toLocalFile()
                if not os.path.isfile(path):
                    continue
                try:
                    os.remove(path)
                except OSError as exc:
                    failed.append(f"{entry.get('title') or '未知歌曲'}：{exc}")
        self.playlist_widget.clearSelection()
        for r in reversed(rows):
            self.remove_playlist_item(r)
        self._update_delete_checked_button()
        if failed:
            QMessageBox.warning(self, "部分删除失败", "\n".join(failed))
        self.set_status(f"已完全删除 {len(rows)} 首歌曲")

    def delete_playlist_item_forever(self, index):
        """Remove a playlist entry and permanently delete its local audio file."""
        if not (0 <= index < len(self.playlist_items)):
            return
        entry = self.playlist_items[index]
        url = QUrl(entry.get("url", ""))
        title = entry.get("title") or "未知歌曲"
        if not url.isLocalFile():
            QMessageBox.information(self, "完全删除", "该歌曲是网络音源，没有本地文件，仅从播放列表移除。")
            self.remove_playlist_item(index)
            return
        path = url.toLocalFile()
        if not os.path.isfile(path):
            QMessageBox.information(self, "完全删除", f"本地文件已不存在：\n{path}\n仅从播放列表移除。")
            self.remove_playlist_item(index)
            return
        reply = QMessageBox.question(
            self, "完全删除",
            f"确定要永久删除吗？\n\n{title}\n{path}\n\n此操作将直接从硬盘删除文件，不可恢复！",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply != QMessageBox.Yes:
            return
        try:
            os.remove(path)
        except OSError as exc:
            QMessageBox.warning(self, "完全删除失败", f"无法删除文件：\n{path}\n{exc}")
            return
        self.remove_playlist_item(index)
        self.set_status(f"已完全删除：{title}")

    def remove_playlist_item(self, index):
        """Remove a song by its real playlist index (not its grouped list row)."""
        if not (0 <= index < len(self.playlist_items)):
            return
        current = self.playlist.currentIndex()
        self.playlist.removeMedia(index)
        self.playlist_items.pop(index)
        self.playlist_widget.clearSelection()
        self._update_delete_checked_button()
        self._save_playlist()
        self._schedule_playlist_rebuild()
        if current == index and not self.playlist.isEmpty():
            self.playlist.setCurrentIndex(min(index, self.playlist.mediaCount() - 1))
            self.player.play()

    def clear_playlist(self):
        self.player.stop()
        self.playlist.clear()
        self.playlist_items.clear()
        self.playlist_widget.clearSelection()
        self._update_delete_checked_button()
        self.now_title.setText("未播放")
        self.now_singer.setText("从右侧播放或导入本地音频")
        self._save_playlist()
        self._populate_playlist_widget()

    def import_local_audio(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "导入本地音频", get_download_dir(),
            "音频文件 (*.mp3 *.flac *.m4a *.wav *.ogg *.aac);;所有文件 (*.*)")
        if not files:
            return
        first = None
        for path in files:
            name = os.path.splitext(os.path.basename(path))[0]
            parts = name.split(" - ", 1)
            title, singer = (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else (name, "")
            if singer.isdigit():
                singer = ""
            url = QUrl.fromLocalFile(path).toString()
            if self.add_to_playlist(title, singer, url, play_now=False, rebuild=False,
                                    check_duplicate=True) and first is None:
                first = len(self.playlist_items) - 1
        if first is not None:
            self._populate_playlist_widget()
            self.playlist.setCurrentIndex(first)
            self.player.play()

    # ---------------- Download logic ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def open_settings(self):
        dlg = SettingsDialog(self)
        dlg.exec_()

    def open_download_dir(self):
        path = get_download_dir()
        os.makedirs(path, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def selected_sources(self):
        return [c.property("client") for c in self.chips if c.isChecked()]

    def current_selected_song(self):
        items = self.table.selectedItems()
        if not items:
            self.set_status("请先选中一首歌曲")
            return None
        row = items[0].row()
        return self.records[row] if row < len(self.records) else None

    def checked_songs(self):
        """Return list of (row_index, song) for all checked rows."""
        result = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.Checked:
                if row < len(self.records):
                    result.append((row, self.records[row]))
        return result

    def play_selected(self):
        song = self.current_selected_song()
        if song:
            self.play_song(song, play_now=True)

    def queue_selected(self):
        song = self.current_selected_song()
        if song:
            self.play_song(song, play_now=False)
            self.set_status(f"已加入播放列表：{song.get('song_name') or '未知歌曲'}")

    def search(self):
        if self.search_worker and self.search_worker.isRunning():
            self.search_worker.stop()
        keyword = self.search_input.text().strip()
        if not keyword:
            self.set_status("请输入歌曲名或歌手")
            self.search_input.setFocus()
            return
        sources = self.selected_sources()
        if not sources:
            self.set_status("请至少勾选一个音源")
            return

        quality = CONFIG.get("quality_mode", "mp3_320")
        self.records = []
        self.table.setRowCount(0)
        self.done_sources = 0
        self.total_sources = len(sources)
        self.search_btn.setEnabled(False)
        self.search_btn.setText("搜索中")
        self.stop_btn.setVisible(True)
        self.set_status(f"正在从 {len(sources)} 个音源搜索「{keyword}」...")
        self.search_progress.setVisible(True)
        self.search_progress.setValue(0)

        self.search_worker = SearchWorker(sources, keyword, quality)
        self.search_worker.source_result.connect(self.append_results)
        self.search_worker.source_done.connect(self.on_source_done)
        self.search_worker.finished_all.connect(self.on_search_all_done)
        self.search_worker.stopped.connect(self.on_search_stopped)
        self.search_worker.start()

    def stop_search(self):
        """停止正在进行的搜索，立即恢复搜索界面。"""
        if self.search_worker and self.search_worker.isRunning():
            self.search_worker.stop()
            self._reset_search_controls()
            self.set_status("已停止搜索")

    def _reset_search_controls(self):
        self.search_btn.setEnabled(True)
        self.search_btn.setText("搜索")
        self.stop_btn.setVisible(False)
        self.search_progress.setVisible(False)
        self.search_progress.setValue(0)

    def on_search_stopped(self):
        if self.sender() is self.search_worker:
            self._reset_search_controls()

    def append_results(self, source, songs):
        for song in songs:
            row = len(self.records)
            self.records.append(song)
            self.table.insertRow(row)
            # Column 0: checkbox for selection
            check_item = QTableWidgetItem()
            check_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check_item.setCheckState(Qt.Unchecked)
            check_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 0, check_item)
            # Columns 1-7: song info
            ext = (song.get("ext") or "").lstrip(".").upper()
            raw_singer = song.get("singers") or ""
            display_singer = raw_singer if raw_singer and not raw_singer.strip().isdigit() else ""
            values = [
                song.get("song_name") or "",
                display_singer,
                song.get("album") or "",
                ext,
                song.get("duration") or "",
                song.get("file_size") or "",
                SOURCE_LABEL.get(song.get("source") or source, source),
            ]
            for col, val in enumerate(values):
                item = QTableWidgetItem(str(val))
                if col == 0:
                    font = QFont(item.font())
                    font.setBold(True)
                    item.setFont(font)
                if col == 3 and ext:
                    item.setForeground(QColor("#16A34A" if ext == "MP3" else "#7C3AED"))
                    font = QFont(item.font())
                    font.setBold(True)
                    item.setFont(font)
                if col == 6 and song.get("source") in SOURCE_COLORS:
                    item.setForeground(QColor(SOURCE_COLORS[song.get("source")]))
                self.table.setItem(row, col + 1, item)

    def on_source_done(self, source, count, err):
        self.done_sources += 1
        pct = int(self.done_sources / self.total_sources * 100) if self.total_sources else 0
        self.search_progress.setValue(pct)
        label = SOURCE_LABEL.get(source, source)
        note = f"（{label} 无结果/失败）" if err else ""
        self.set_status(
            f"已完成 {self.done_sources}/{self.total_sources} 个音源 · "
            f"最新：{label} {count} 首{note}"
        )

    def on_search_all_done(self):
        self._reset_search_controls()
        if self.records:
            self.set_status(f"搜索完成 · 共 {len(self.records)} 首 · 双击即可下载")
        else:
            self.set_status("未找到结果，试试换个关键词或切换音质/音源")

    def show_context_menu(self, pos):
        if not self.table.selectedItems():
            return
        menu = QMenu(self)
        menu.addAction("下载这首歌", self.download_selected)
        menu.addAction("播放这首歌", self.play_selected)
        menu.addAction("加入播放列表", self.queue_selected)
        menu.exec_(QCursor.pos())

    def _start_download_ui(self, text):
        self._download_title = text
        self.dl_progress_box.setVisible(True)
        self.dl_progress_label.setText(text)
        self.dl_progress.setValue(0)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.set_status(text)

    def _hide_download_progress(self):
        self.dl_progress_box.setVisible(False)
        self.progress.setVisible(False)
        self.progress.setValue(0)

    def on_download_progress(self, pct, done, total):
        self.dl_progress.setValue(pct)
        self.progress.setValue(pct)
        if total:
            detail = f" · {done / 1048576:.2f} / {total / 1048576:.2f} MB"
        else:
            detail = f" · {done / 1048576:.2f} MB"
        self.dl_progress_label.setText(f"{self._download_title}{detail}")

    def _choose_download_folder(self):
        """Ask which library folder downloaded songs should be filed into.

        Returns the folder name ('' = uncategorized), or None to cancel.
        """
        dlg = QDialog(self)
        dlg.setWindowTitle("选择歌曲夹")
        dlg.setMinimumWidth(320)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(12)
        v.addWidget(QLabel("下载的歌曲归入哪个歌曲夹？", objectName="section"))
        combo = QComboBox(objectName="folder_pick")
        for name in self.library_folders:
            combo.addItem(name, name)
        combo.addItem("＋ 新建歌曲夹…", "__new__")
        last = getattr(self, "_download_folder", "") or ""
        idx = combo.findData(last)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        v.addWidget(combo)
        new_edit = QLineEdit()
        new_edit.setPlaceholderText("输入新歌曲夹名称")
        new_edit.setVisible(combo.currentData() == "__new__")
        v.addWidget(new_edit)
        combo.currentIndexChanged.connect(
            lambda: new_edit.setVisible(combo.currentData() == "__new__"))
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("取消")
        ok = QPushButton("开始下载", objectName="primary")
        cancel.clicked.connect(dlg.reject)
        ok.clicked.connect(dlg.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        v.addLayout(row)
        if dlg.exec_() != QDialog.Accepted:
            return None
        val = combo.currentData()
        if val == "__new__":
            name = new_edit.text().strip()
            if not name or name == "未分类" or name in self.library_folders:
                QMessageBox.information(self, "新建歌曲夹", "名称不能为空或已存在")
                return None
            self.library_folders.append(name)
            self._save_playlist()
            self._schedule_playlist_rebuild()
            return name
        return val or ""

    def _confirm_batch_duplicates(self, checked_list):
        """Ask once about duplicate songs before batch download; return songs to keep."""
        dup_items = []
        for row, song in checked_list:
            name = song.get("song_name") or "未知歌曲"
            singer = song.get("singers") or ""
            matches = self._find_similar_songs(name, singer)
            if matches:
                dup_items.append((row, name, singer, matches[0][0]))
        if not dup_items:
            return checked_list
        lines = [f"• {name}" + (f" - {singer}" if singer else "") + f"（{kind}）"
                 for _r, name, singer, kind in dup_items[:8]]
        if len(dup_items) > 8:
            lines.append(f"…等共 {len(dup_items)} 首")
        box = QMessageBox(self)
        box.setWindowTitle("发现同名/相似歌曲")
        box.setText("以下待下载歌曲与播放列表中已有的歌曲同名或相似：\n" +
                    "\n".join(lines) + "\n\n是否仍要下载这些歌曲？")
        box.setIcon(QMessageBox.Question)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.button(QMessageBox.Yes).setText("仍然下载")
        box.button(QMessageBox.No).setText("跳过重复")
        box.setDefaultButton(QMessageBox.No)
        if box.exec_() == QMessageBox.Yes:
            return checked_list
        skip_rows = {r for r, *_ in dup_items}
        return [(row, song) for row, song in checked_list if row not in skip_rows]

    def download_selected(self):
        # Check if any songs are checked via checkboxes
        checked = self.checked_songs()
        if checked:
            # Batch download all checked songs
            self._batch_download(checked)
            return
        # Fallback to selected row
        song = self.current_selected_song()
        if not song:
            return
        name = song.get("song_name") or "未知歌曲"
        singer = song.get("singers") or ""
        if not self._confirm_duplicate_song(name, singer, for_download=True):
            self.set_status(f"已取消下载：{name}（列表中已有同名或相似歌曲）")
            return
        folder = self._choose_download_folder()
        if folder is None:
            return
        self._download_folder = folder
        self._start_download_ui(f"正在下载：{name} - {singer}")
        self.download_worker = DownloadWorker(song)
        self.download_worker.progress_detail.connect(self.on_download_progress)
        self.download_worker.finished_download.connect(self.on_download_done)
        self.download_worker.failed.connect(self.on_download_failed)
        self.download_worker.start()

    def _batch_download(self, checked_list):
        """Download multiple songs sequentially, skipping duplicates if requested."""
        checked_list = self._confirm_batch_duplicates(checked_list)
        self._batch_skipped = len(self.checked_songs()) - len(checked_list)
        if not checked_list:
            self.set_status(f"已跳过 {self._batch_skipped} 首同名/相似歌曲，未下载")
            return
        folder = self._choose_download_folder()
        if folder is None:
            return
        self._download_folder = folder
        total = len(checked_list)
        self._batch_queue = list(checked_list)
        self._batch_total = total
        self._batch_done = 0
        self._batch_ok = 0
        self._batch_fail = 0
        self._start_next_batch_download()

    def _start_next_batch_download(self):
        if not hasattr(self, "_batch_queue") or not self._batch_queue:
            return
        row, song = self._batch_queue.pop(0)
        name = song.get("song_name") or "未知歌曲"
        singer = song.get("singers") or ""
        self._start_download_ui(f"批量下载 {self._batch_done + 1}/{self._batch_total} · {name} - {singer}")
        self.download_worker = DownloadWorker(song)
        self.download_worker.progress_detail.connect(self.on_download_progress)
        self.download_worker.finished_download.connect(self.on_batch_download_done)
        self.download_worker.failed.connect(self.on_batch_download_failed)
        self.download_worker.start()

    def _finish_batch_download(self):
        self._hide_download_progress()
        msg = f"批量下载完成：{self._batch_ok}/{self._batch_total} 首成功"
        if self._batch_fail:
            msg += f"，{self._batch_fail} 首失败"
        if getattr(self, "_batch_skipped", 0):
            msg += f"，跳过 {self._batch_skipped} 首同名/相似歌曲"
        self.set_status(msg)

    def _add_downloaded_song(self, path):
        """Add a downloaded file with its real singer/album, and write ID3 tags."""
        song = getattr(self.download_worker, "song", None) or {}
        name = song.get("song_name") or ""
        singer = song.get("singers") or ""
        album = song.get("album") or ""
        if singer.strip().isdigit():
            singer = ""
        if not name:
            title = os.path.splitext(os.path.basename(path))[0]
            parts = title.split(" - ", 1)
            name, singer = (parts[0], parts[1]) if len(parts) == 2 else (title, "")
            if singer.isdigit():
                singer = ""
        write_audio_tags(path, title=name, artist=singer, album=album)
        # 重复检测已在下载前完成；若这里仍被拒绝，删除刚下载的文件，不留硬盘垃圾
        if not self.add_to_playlist(name, singer, QUrl.fromLocalFile(path).toString(),
                                    album=album, play_now=False,
                                    folder=getattr(self, "_download_folder", "") or ""):
            try:
                os.remove(path)
            except OSError:
                pass
            return False
        return True

    def on_batch_download_done(self, path):
        self._batch_done += 1
        self._batch_ok += 1
        self._add_downloaded_song(path)
        if self._batch_queue:
            self._start_next_batch_download()
        else:
            self._finish_batch_download()

    def on_batch_download_failed(self, err):
        self._batch_done += 1
        self._batch_fail += 1
        self.set_status(f"批量下载：{self._batch_done}/{self._batch_total} · 失败")
        if self._batch_queue:
            self._start_next_batch_download()
        else:
            self._finish_batch_download()

    def on_download_done(self, path):
        self._hide_download_progress()
        added = self._add_downloaded_song(path)
        self.set_status(f"下载完成：{os.path.basename(path)}" +
                        ("（已加入播放列表）" if added else "（未加入，已删除文件）"))
        if added:
            QMessageBox.information(self, "下载完成", f"已保存到：\n{path}")

    def on_download_failed(self, err):
        self._hide_download_progress()
        self.set_status("下载失败")
        QMessageBox.warning(self, "下载失败", err[:800])


if __name__ == "__main__":
    set_windows_app_id()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    if os.path.isfile(ICON_FILE):
        app.setWindowIcon(QIcon(ICON_FILE))
    w = MusicDLApp()
    w.showFullScreen()
    sys.exit(app.exec_())
