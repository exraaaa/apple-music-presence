# Copyright (C) 2026 exraaaa and contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import io
import json
import locale
import logging
import os
import queue
import re
import sys
import threading
import time
import unicodedata
import webbrowser
import winreg
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import pystray
import requests
import tkinter as tk
import customtkinter as ctk
from PIL import Image
from pypresence import Presence
from pypresence.exceptions import PyPresenceException
from pypresence.types import ActivityType, StatusDisplayType
from tkinter import messagebox
from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
)
from winrt.windows.storage.streams import Buffer, InputStreamOptions

# These projections are used by objects returned from Media.Control. Importing
# them explicitly also makes standalone packagers include their native modules.
import winrt.windows.media  # noqa: F401, E402
import winrt.windows.storage  # noqa: F401, E402
import winrt.windows.storage.streams  # noqa: F401, E402
import winrt.windows.system  # noqa: F401, E402


APP_NAME = "Apple Music Presence"
APP_VERSION = "1.2.0"
APPLE_MUSIC_ICON_URL = "https://music.apple.com/assets/favicon/favicon-180.png"
DISCORD_DEVELOPER_PORTAL = "https://discord.com/developers/applications"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AppleMusicPresence"
LOCAL_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AppleMusicPresence"
CONFIG_PATH = LOCAL_DATA / "config.json"
LOG_PATH = LOCAL_DATA / "AppleMusicPresence.log"


@dataclass(slots=True)
class Settings:
    discord_client_id: str = ""
    run_at_startup: bool = False
    poll_interval_seconds: float = 1.5
    show_album_cover: bool = True
    show_open_button: bool = False
    storefront: str = "auto"


@dataclass(slots=True)
class Track:
    title: str
    artist: str
    album: str
    duration: float
    position: float
    thumbnail_bytes: bytes | None = None

    @property
    def key(self) -> tuple[str, str, str, str]:
        thumbnail_id = hashlib.sha1(self.thumbnail_bytes).hexdigest()[:16] if self.thumbnail_bytes else ""
        return self.title, self.artist, self.album, thumbnail_id


@dataclass(slots=True)
class CatalogMatch:
    artwork_url: str | None = None
    track_url: str | None = None
    album_name: str | None = None
    track_id: int | None = None


def setup_logging() -> None:
    LOCAL_DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=LOG_PATH,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )


def load_settings() -> Settings:
    if not CONFIG_PATH.exists():
        return Settings()
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        allowed = Settings.__dataclass_fields__.keys()
        return Settings(**{key: value for key, value in raw.items() if key in allowed})
    except Exception:
        logging.exception("Could not read settings; using defaults")
        return Settings()


def save_settings(settings: Settings) -> None:
    LOCAL_DATA.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    temporary.replace(CONFIG_PATH)


def startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --background'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pythonw}" "{Path(__file__).resolve()}" --background'


def set_run_at_startup(enabled: bool) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE_NAME)
            except FileNotFoundError:
                pass


def clean_metadata(raw_artist: str, raw_album: str) -> tuple[str, str]:
    artist = (raw_artist or "").strip()
    album = (raw_album or "").strip()
    if album.casefold() == "apple music":
        album = ""

    # Apple Music for Windows currently appends the album to the artist field.
    # Depending on the app version, its separator arrives as an em dash or the
    # Unicode replacement character. Preserve that album before cleaning.
    for separator in (" � ", " — ", " – ", " | ", " • ", " · "):
        if separator in artist:
            first, second = artist.split(separator, 1)
            artist = first.strip()
            if not album and second.strip():
                album = second.strip()
            break
    if album and artist.casefold().endswith(album.casefold()) and artist.casefold() != album.casefold():
        artist = artist[: -len(album)].strip(" -–—|•·,")
    return artist or "Unknown Artist", album


async def read_thumbnail_bytes(thumbnail: Any) -> bytes | None:
    if thumbnail is None:
        return None
    try:
        stream = await thumbnail.open_read_async()
        if stream.size <= 0 or stream.size > 8 * 1024 * 1024:
            return None
        buffer = Buffer(stream.size)
        await stream.read_async(buffer, stream.size, InputStreamOptions.READ_AHEAD)
        return bytes(buffer)
    except Exception:
        logging.exception("Could not read Apple Music thumbnail")
        return None


async def read_apple_music() -> Track | None:
    manager = await MediaManager.request_async()
    target = None
    for session in manager.get_sessions():
        source = (session.source_app_user_model_id or "").casefold()
        if "applemusic" in source or "appleinc.applemusic" in source:
            target = session
            break
    if target is None:
        return None

    playback = target.get_playback_info()
    if playback.playback_status != PlaybackStatus.PLAYING:
        return None

    properties = await target.try_get_media_properties_async()
    title = (properties.title or "").strip()
    if not title:
        return None

    artist, album = clean_metadata(properties.artist or "", properties.album_title or "")
    thumbnail_bytes = await read_thumbnail_bytes(properties.thumbnail)

    timeline = target.get_timeline_properties()
    try:
        duration = max(0.0, (timeline.end_time - timeline.start_time).total_seconds())
        position = max(0.0, (timeline.position - timeline.start_time).total_seconds())
    except Exception:
        duration = 0.0
        position = 0.0

    return Track(
        title=title,
        artist=artist,
        album=album,
        duration=duration,
        position=min(position, duration) if duration > 0 else position,
        thumbnail_bytes=thumbnail_bytes,
    )


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode()
    value = re.sub(r"\([^)]*\)|\[[^]]*]", " ", value.casefold())
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def similarity(wanted: str, candidate: str) -> float:
    first, second = normalize(wanted), normalize(candidate)
    if not first or not second:
        return 0.0
    sequence = SequenceMatcher(None, first, second).ratio()
    first_words, second_words = set(first.split()), set(second.split())
    overlap = len(first_words & second_words) / max(1, len(first_words | second_words))
    return max(sequence, overlap)


def system_storefront() -> str:
    language = ""
    try:
        buffer = ctypes.create_unicode_buffer(85)
        if ctypes.windll.kernel32.GetUserDefaultLocaleName(buffer, len(buffer)):
            language = buffer.value
    except Exception:
        pass
    if not language:
        language = locale.getlocale()[0] or ""
    match = re.search(r"[_-]([A-Za-z]{2})$", language)
    return match.group(1).upper() if match else "US"


class CatalogResolver:
    def __init__(self) -> None:
        self._cache: dict[tuple[str, str, str, str], CatalogMatch] = {}
        self._http = requests.Session()
        self._http.headers["User-Agent"] = f"AppleMusicPresence/{APP_VERSION}"

    @staticmethod
    def _visual_hash(image_bytes: bytes) -> tuple[int, int]:
        with Image.open(io.BytesIO(image_bytes)) as source:
            grayscale = source.convert("L")
            difference_image = grayscale.resize((9, 8), Image.Resampling.LANCZOS)
            difference_pixels = list(difference_image.getdata())
            difference_hash = 0
            for y in range(8):
                for x in range(8):
                    if difference_pixels[y * 9 + x] > difference_pixels[y * 9 + x + 1]:
                        difference_hash |= 1 << (y * 8 + x)

            average_image = grayscale.resize((8, 8), Image.Resampling.LANCZOS)
            average_pixels = list(average_image.getdata())
            average = sum(average_pixels) / len(average_pixels)
            average_hash = sum(1 << index for index, pixel in enumerate(average_pixels) if pixel >= average)
            return difference_hash, average_hash

    def _artwork_distance(self, expected: tuple[int, int], artwork_url: str) -> int | None:
        try:
            response = self._http.get(artwork_url, timeout=6)
            response.raise_for_status()
            actual = self._visual_hash(response.content)
            return (expected[0] ^ actual[0]).bit_count() + (expected[1] ^ actual[1]).bit_count()
        except Exception:
            return None

    @staticmethod
    def _to_match(candidate: dict[str, Any]) -> CatalogMatch:
        artwork = candidate.get("artworkUrl100")
        if artwork:
            artwork = re.sub(r"\d+x\d+bb", "600x600bb", artwork)
        return CatalogMatch(
            artwork_url=artwork,
            track_url=candidate.get("trackViewUrl"),
            album_name=(candidate.get("collectionName") or "").strip() or None,
            track_id=candidate.get("trackId"),
        )

    def resolve(self, track: Track, storefront: str) -> CatalogMatch:
        if track.key in self._cache:
            return self._cache[track.key]

        country = system_storefront() if storefront.casefold() == "auto" else storefront.upper()
        match = CatalogMatch()
        try:
            response = self._http.get(
                "https://itunes.apple.com/search",
                params={
                    "term": f"{track.artist} {track.title}",
                    "entity": "song",
                    "country": country,
                    "limit": 30,
                },
                timeout=7,
            )
            response.raise_for_status()
            candidates = response.json().get("results", [])
            ranked: list[tuple[float, float, float, dict[str, Any]]] = []
            for candidate in candidates:
                title_score = similarity(track.title, candidate.get("trackName", ""))
                artist_score = similarity(track.artist, candidate.get("artistName", ""))
                album_score = similarity(track.album, candidate.get("collectionName", "")) if track.album else 0.5
                score = title_score * 0.55 + artist_score * 0.35 + album_score * 0.10
                if title_score >= 0.52 and artist_score >= 0.40:
                    ranked.append((score, title_score, artist_score, candidate))
            ranked.sort(key=lambda item: item[0], reverse=True)

            selected: dict[str, Any] | None = None
            selected_distance: int | None = None
            visual_checks = 0
            if track.thumbnail_bytes and ranked:
                expected_hash = self._visual_hash(track.thumbnail_bytes)
                visually_ranked: list[tuple[int, float, dict[str, Any]]] = []
                for metadata_score, _, _, candidate in ranked[:8]:
                    artwork_url = candidate.get("artworkUrl100")
                    if not artwork_url:
                        continue
                    distance = self._artwork_distance(expected_hash, artwork_url)
                    if distance is None:
                        continue
                    visual_checks += 1
                    if distance <= 30:
                        visually_ranked.append((distance, -metadata_score, candidate))
                if visually_ranked:
                    visually_ranked.sort(key=lambda item: (item[0], item[1]))
                    selected_distance, _, selected = visually_ranked[0]

            # If Windows did not supply artwork (or every visual request failed),
            # accept metadata only at a deliberately strict confidence level.
            if selected is None and ranked and (not track.thumbnail_bytes or visual_checks == 0):
                score, title_score, artist_score, candidate = ranked[0]
                if score >= 0.78 and title_score >= 0.82 and artist_score >= 0.72:
                    selected = candidate

            if selected is not None:
                match = self._to_match(selected)
                logging.info(
                    "Resolved Apple catalog track ID %s for %s (art distance=%s)",
                    match.track_id,
                    track.title,
                    selected_distance,
                )
            elif track.thumbnail_bytes and visual_checks:
                logging.warning("No artwork-verified Apple catalog match for %s; omitting cover", track.title)
        except Exception:
            logging.exception("Apple catalog lookup failed for %s", track.title)

        self._cache[track.key] = match
        return match


class PresenceWorker(threading.Thread):
    def __init__(self, settings: Settings, events: queue.SimpleQueue[tuple[str, str]]) -> None:
        super().__init__(name="AppleMusicPresenceWorker", daemon=True)
        self.settings = settings
        self.events = events
        self.stop_event = threading.Event()
        self.catalog = CatalogResolver()
        self.rpc: Presence | None = None
        self.connected = False
        self.last_track_key: tuple[str, str, str, str] | None = None
        self.last_position = 0.0
        self.last_sample_time = 0.0

    def emit(self, kind: str, message: str) -> None:
        self.events.put((kind, message))

    def connect(self) -> bool:
        if self.connected:
            return True
        try:
            self.rpc = Presence(self.settings.discord_client_id)
            self.rpc.connect()
            self.connected = True
            logging.info("Connected to Discord")
            return True
        except Exception as exc:
            self.connected = False
            self.rpc = None
            logging.info("Discord connection unavailable: %s", exc)
            self.emit("status", "Discord is not running — waiting…")
            return False

    def disconnect(self) -> None:
        if self.rpc is not None:
            try:
                if self.connected:
                    self.rpc.clear()
                self.rpc.close()
            except Exception:
                pass
        self.rpc = None
        self.connected = False

    def should_refresh(self, track: Track) -> bool:
        now = time.monotonic()
        if track.key != self.last_track_key:
            return True
        expected = self.last_position + max(0.0, now - self.last_sample_time)
        return abs(track.position - expected) > 4.0

    def publish(self, track: Track) -> None:
        if not self.connect() or self.rpc is None:
            return

        catalog = self.catalog.resolve(track, self.settings.storefront)
        now = time.time()
        start = int(now - track.position)
        end = int(start + track.duration) if track.duration > 1 else None
        artwork = catalog.artwork_url if self.settings.show_album_cover else None
        large_image = artwork or APPLE_MUSIC_ICON_URL
        album_name = catalog.album_name or track.album or "Album unavailable"

        activity: dict[str, Any] = {
            "activity_type": ActivityType.LISTENING,
            "status_display_type": StatusDisplayType.NAME,
            "name": "Apple Music",
            "details": track.title[:128],
            "state": track.artist[:128],
            "start": start,
            "large_image": large_image,
            "large_text": album_name[:128],
            "small_image": APPLE_MUSIC_ICON_URL if artwork else None,
            "small_text": "Apple Music",
        }
        if end is not None:
            activity["end"] = end
        if catalog.track_url:
            activity["large_url"] = catalog.track_url
            activity["details_url"] = catalog.track_url
            if self.settings.show_open_button:
                activity["buttons"] = [{"label": "Open in Apple Music", "url": catalog.track_url}]

        try:
            self.rpc.update(**activity)
            self.last_track_key = track.key
            self.last_position = track.position
            self.last_sample_time = time.monotonic()
            self.emit("track", f"{track.title} — {track.artist}")
            logging.info("Published %s — %s", track.title, track.artist)
        except (PyPresenceException, OSError, BrokenPipeError) as exc:
            logging.info("Discord presence update failed: %s", exc)
            self.disconnect()
            self.emit("status", "Discord connection lost — reconnecting…")

    def clear(self) -> None:
        if self.connected and self.rpc is not None and self.last_track_key is not None:
            try:
                self.rpc.clear()
            except Exception:
                self.disconnect()
        self.last_track_key = None
        self.last_position = 0.0
        self.last_sample_time = 0.0

    def run(self) -> None:
        self.emit("status", "Waiting for Apple Music…")
        while not self.stop_event.is_set():
            try:
                track = asyncio.run(read_apple_music())
                if track is None:
                    self.clear()
                    self.emit("status", "Play something in Apple Music")
                elif self.should_refresh(track):
                    self.publish(track)
            except Exception:
                logging.exception("Playback polling failed")
                self.emit("status", "Could not read Apple Music — retrying…")
            self.stop_event.wait(max(0.75, float(self.settings.poll_interval_seconds)))
        self.disconnect()

    def stop(self) -> None:
        self.stop_event.set()


def make_tray_icon() -> Image.Image:
    icon_path = Path(ctk.__file__).resolve().parent / "assets" / "icons" / "CustomTkinter_icon_Windows.ico"
    with Image.open(icon_path) as source:
        return source.convert("RGBA").copy()


class PresenceApp:
    BG = "#17181d"
    PANEL = "#23242b"
    PANEL_ALT = "#1d1e24"
    TEXT = "#f5f5f7"
    MUTED = "#a8a9b0"
    RED = "#fa2d55"

    def __init__(self, background: bool = False) -> None:
        self.settings = load_settings()
        self.events: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self.worker: PresenceWorker | None = None
        self.status_text = "Not configured"
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        self.root = ctk.CTk(fg_color=self.BG)
        self.root.title(APP_NAME)
        self.root.update_idletasks()
        width = min(760, max(660, self.root.winfo_screenwidth() - 120))
        height = min(640, max(560, self.root.winfo_screenheight() - 120))
        left = max(20, (self.root.winfo_screenwidth() - width) // 2)
        top = max(20, (self.root.winfo_screenheight() - height) // 2)
        self.root.geometry(f"{width}x{height}+{left}+{top}")
        self.root.minsize(620, 540)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        self.window_icon = ImageTkAdapter.photo(make_tray_icon(), self.root)
        self.root.iconphoto(True, self.window_icon)

        self.client_id_var = tk.StringVar(value=self.settings.discord_client_id)
        self.startup_var = tk.BooleanVar(value=self.settings.run_at_startup)
        self.cover_var = tk.BooleanVar(value=self.settings.show_album_cover)
        self.button_var = tk.BooleanVar(value=self.settings.show_open_button)
        self.status_var = tk.StringVar(value=self.status_text)
        self.build_window()
        self.tray = self.build_tray()
        self.tray.run_detached()
        self.root.after(200, self.drain_events)

        if self.valid_client_id(self.settings.discord_client_id):
            self.start_worker()
            if background:
                self.root.withdraw()
        else:
            self.root.deiconify()

    @staticmethod
    def valid_client_id(value: str) -> bool:
        return value.isdigit() and 15 <= len(value) <= 22

    def build_window(self) -> None:
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        page = ctk.CTkFrame(self.root, fg_color="transparent")
        page.grid(row=0, column=0, sticky="nsew", padx=26, pady=(22, 0))
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(page, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 16))
        header.grid_columnconfigure(1, weight=1)
        icon = ctk.CTkImage(light_image=make_tray_icon(), dark_image=make_tray_icon(), size=(42, 42))
        self.header_icon = icon
        ctk.CTkLabel(header, text="", image=icon, width=42).grid(row=0, column=0, rowspan=2, padx=(0, 13))
        ctk.CTkLabel(
            header,
            text="Apple Music Presence",
            text_color=self.TEXT,
            font=ctk.CTkFont(family="Segoe UI", size=23, weight="bold"),
            anchor="w",
        ).grid(row=0, column=1, sticky="ew")
        ctk.CTkLabel(
            header,
            text="Album artwork, track details and live progress on Discord.",
            text_color=self.MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            anchor="w",
        ).grid(row=1, column=1, sticky="ew")

        body = ctk.CTkScrollableFrame(
            page,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color="#343640",
            scrollbar_button_hover_color="#454854",
        )
        body.grid(row=1, column=0, sticky="nsew")
        body.grid_columnconfigure(0, weight=1)

        now_card = ctk.CTkFrame(body, fg_color=self.PANEL_ALT, corner_radius=14, border_width=1, border_color="#2e3039")
        now_card.grid(row=0, column=0, sticky="ew", pady=(0, 13))
        now_card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            now_card,
            text="●",
            text_color=self.RED,
            font=ctk.CTkFont(size=14),
            width=20,
        ).grid(row=0, column=0, padx=(16, 5), pady=14)
        ctk.CTkLabel(
            now_card,
            textvariable=self.status_var,
            text_color=self.TEXT,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            anchor="w",
        ).grid(row=0, column=1, sticky="ew", padx=(0, 16), pady=14)

        card = ctk.CTkFrame(body, fg_color=self.PANEL, corner_radius=16, border_width=1, border_color="#30313a")
        card.grid(row=1, column=0, sticky="ew", pady=(0, 13))
        card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            card,
            text="DISCORD CONNECTION",
            text_color=self.MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 4))
        ctk.CTkLabel(
            card,
            text="Application ID",
            text_color=self.TEXT,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=20, pady=(4, 7))
        entry = ctk.CTkEntry(
            card,
            textvariable=self.client_id_var,
            fg_color="#15161b",
            border_color="#383a44",
            border_width=1,
            text_color=self.TEXT,
            placeholder_text="Paste the numeric Application ID",
            font=ctk.CTkFont(family="Consolas", size=13),
            height=42,
        )
        entry.grid(row=2, column=0, sticky="ew", padx=20)
        ctk.CTkLabel(
            card,
            text="Create a Discord application named Apple Music, then paste its Application ID here.",
            text_color=self.MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            anchor="w",
            justify="left",
        ).grid(row=3, column=0, sticky="ew", padx=20, pady=(9, 3))
        portal = ctk.CTkButton(
            card,
            text="Open Discord Developer Portal  ↗",
            command=lambda: webbrowser.open(DISCORD_DEVELOPER_PORTAL),
            fg_color="transparent",
            hover_color="#30323b",
            text_color="#70b7ff",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            anchor="w",
            height=30,
        )
        portal.grid(row=4, column=0, sticky="w", padx=13, pady=(0, 13))

        options = ctk.CTkFrame(body, fg_color=self.PANEL, corner_radius=16, border_width=1, border_color="#30313a")
        options.grid(row=2, column=0, sticky="ew", pady=(0, 18))
        options.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            options,
            text="PREFERENCES",
            text_color=self.MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=20, pady=(17, 7))
        for row, (text, variable) in enumerate((
            ("Show album cover and Apple Music badge", self.cover_var),
            ("Run automatically when I sign in", self.startup_var),
            ("Show an Open in Apple Music button", self.button_var),
        ), start=1):
            switch = ctk.CTkSwitch(
                options,
                text=text,
                variable=variable,
                fg_color=self.RED,
                progress_color=self.RED,
                button_color="#ffffff",
                button_hover_color="#ffffff",
                text_color=self.TEXT,
                font=ctk.CTkFont(family="Segoe UI", size=12),
            )
            switch.grid(row=row, column=0, sticky="w", padx=20, pady=(7, 10 if row < 3 else 18))

        footer = ctk.CTkFrame(self.root, fg_color="#1b1c22", corner_radius=0, border_width=1, border_color="#2b2d35")
        footer.grid(row=1, column=0, sticky="ew")
        footer.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            footer,
            text="Settings apply immediately after saving",
            text_color=self.MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=(26, 12), pady=16)
        ctk.CTkButton(
            footer,
            text="Hide",
            command=self.hide_window,
            fg_color="#2a2c34",
            hover_color="#353842",
            text_color=self.TEXT,
            width=86,
            height=38,
            corner_radius=10,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        ).grid(row=0, column=1, padx=(0, 9), pady=12)
        ctk.CTkButton(
            footer,
            text="Save & Start",
            command=self.save_and_start,
            fg_color=self.RED,
            hover_color="#d91e47",
            text_color="white",
            width=132,
            height=38,
            corner_radius=10,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        ).grid(row=0, column=2, padx=(0, 26), pady=12)

    def build_tray(self) -> pystray.Icon:
        return pystray.Icon(
            RUN_VALUE_NAME,
            make_tray_icon(),
            APP_NAME,
            menu=pystray.Menu(
                pystray.MenuItem(lambda _: self.status_text, None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Settings", lambda *_: self.root.after(0, self.show_window), default=True),
                pystray.MenuItem("Exit", lambda *_: self.root.after(0, self.exit_app)),
            ),
        )

    def set_status(self, message: str) -> None:
        if message == self.status_text:
            return
        self.status_text = message
        self.status_var.set(message)
        try:
            self.tray.update_menu()
        except Exception:
            pass

    def drain_events(self) -> None:
        try:
            while True:
                kind, message = self.events.get_nowait()
                self.set_status(message)
                if kind == "track":
                    self.tray.title = f"{APP_NAME}\n{message}"
        except queue.Empty:
            pass
        self.root.after(250, self.drain_events)

    def save_and_start(self) -> None:
        client_id = self.client_id_var.get().strip()
        if not self.valid_client_id(client_id):
            messagebox.showerror(APP_NAME, "Paste the numeric Application ID from the Discord Developer Portal.")
            return

        settings = Settings(
            discord_client_id=client_id,
            run_at_startup=self.startup_var.get(),
            poll_interval_seconds=self.settings.poll_interval_seconds,
            show_album_cover=self.cover_var.get(),
            show_open_button=self.button_var.get(),
            storefront=self.settings.storefront,
        )
        try:
            save_settings(settings)
            set_run_at_startup(settings.run_at_startup)
        except Exception as exc:
            logging.exception("Could not save settings")
            messagebox.showerror(APP_NAME, f"Could not save settings:\n{exc}")
            return

        self.settings = settings
        self.start_worker()
        self.hide_window()
        self.tray.notify("Apple Music Presence is running.", APP_NAME)

    def start_worker(self) -> None:
        if self.worker is not None:
            self.worker.stop()
            self.worker.join(timeout=3)
        self.worker = PresenceWorker(self.settings, self.events)
        self.worker.start()

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide_window(self) -> None:
        if not self.valid_client_id(self.client_id_var.get().strip()):
            messagebox.showinfo(APP_NAME, "Add your Discord Application ID before hiding the app.")
            return
        self.root.withdraw()

    def exit_app(self) -> None:
        if self.worker is not None:
            self.worker.stop()
            self.worker.join(timeout=3)
        try:
            self.tray.stop()
        finally:
            self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


class ImageTkAdapter:
    @staticmethod
    def photo(image: Image.Image, master: tk.Misc) -> Any:
        from PIL import ImageTk

        return ImageTk.PhotoImage(image, master=master)


def main() -> None:
    setup_logging()
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AppleMusicPresence.Desktop")
    except Exception:
        pass
    background = "--background" in sys.argv
    logging.info("Starting %s %s", APP_NAME, APP_VERSION)
    app = PresenceApp(background=background)
    app.run()


if __name__ == "__main__":
    main()
