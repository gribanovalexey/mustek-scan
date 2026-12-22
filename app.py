"""СвойСкан — простая программа для Mustek ScanExpress A3 USB.

Бесплатная альтернатива VueScan для этой модели: свой интерфейс и свой
драйвер протокола поверх штатного usbscan.sys.
"""

from __future__ import annotations

import queue
import os
import sys
import time
import threading
import traceback
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

import mustek_scanner as ms
from scanner_engine import (ScanCancelled, ScanEngine, preset_output_size,
                            preset_request, preset_rotated)


APP_NAME = "СвойСкан"
APP_SUBTITLE = "Mustek ScanExpress A3 USB"
FONT = "Segoe UI"

BG = "#eef2f7"
CARD = "#ffffff"
INK = "#14243a"
MUTED = "#62748a"
BORDER = "#d6dfea"
ACCENT = "#1769e0"
ACCENT_ACTIVE = "#0f56bd"
CANVAS_BG = "#e5ebf3"

MODES = ["Цветной", "Оттенки серого"]
DPIS = ["300 dpi", "150 dpi", "75 dpi", "50 dpi"]
PRESETS = [
    ("A4 — 210 × 297 мм", "A4"),
    ("A3 — 297 × 420 мм", "A3"),
    ("Вся область — 297 × 433 мм", "full"),
]

CUSTOM_RECIPE = "Свои настройки"
SCAN_PRESETS_FILE = "scan-presets.json"
DEFAULT_SCAN_RECIPES = [
    {"id": "doc-a4-300-color", "name": "Документ A4 — 300 dpi, цветной",
     "mode": MODES[0], "format": "A4 — 210 × 297 мм", "dpi": "300 dpi"},
    {"id": "doc-a4-300-gray", "name": "Документ A4 — 300 dpi, серый",
     "mode": MODES[1], "format": "A4 — 210 × 297 мм", "dpi": "300 dpi"},
    {"id": "text-a4-150-gray", "name": "Текст A4 — 150 dpi, серый",
     "mode": MODES[1], "format": "A4 — 210 × 297 мм", "dpi": "150 dpi"},
    {"id": "photo-a3-300-color", "name": "Фото A3 — 300 dpi, цветной",
     "mode": MODES[0], "format": "A3 — 297 × 420 мм", "dpi": "300 dpi"},
    {"id": "draft-a4-75-gray", "name": "Черновик A4 — 75 dpi, серый",
     "mode": MODES[1], "format": "A4 — 210 × 297 мм", "dpi": "75 dpi"},
    {"id": "full-300-color", "name": "Вся область — 300 dpi, цветной",
     "mode": MODES[0], "format": "Вся область — 297 × 433 мм", "dpi": "300 dpi"},
]


def _app_data_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    return base / "СвойСкан"


def _write_error_log(detail: str) -> None:
    try:
        target = _app_data_dir() / "last-error.log"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(detail, encoding="utf-8")
    except Exception:
        pass


class ScanApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.engine: ScanEngine | None = None
        self.scanning = False
        self.closing_after_scan = False
        self.cancel_event: threading.Event | None = None
        self.current_image: Image.Image | None = None
        self.current_dpi = 300
        self.current_color = True
        self._scan_started_at = None
        self._scan_timer_job = None
        self._last_scan_elapsed = None
        self._preview_photo = None
        self._resize_job = None
        self._filesize_hint = ""
        self.crop_mode = False
        self.crop_box = None          # [x0, y0, x1, y1] в пикселях изображения
        self._crop_drag = None
        self._preview_geom = None     # (left, top, width, height) показа изображения
        self._display_is_preview = False
        self.preview_sig = None
        self._job_kind = "scan"
        self._worker_thread = None
        self._shutting_down = False
        self._parking = False
        self.recipes: list[dict] = []

        self._configure_root()
        self._build_styles()
        self._build_menu()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._poll_events)
        self._start_device_check()

    # ---------- внешний вид ----------
    def _configure_root(self):
        self.root.title(f"{APP_NAME} — {APP_SUBTITLE}")
        self.root.geometry("1260x800")
        self.root.minsize(1060, 700)
        self.root.configure(bg=BG)

        try:
            self.root.iconbitmap(default=str(Path(__file__).with_name("icon.ico")))
        except Exception:
            pass

        self.root.bind("<Control-s>", lambda _e: self.save_image())
        self.root.bind("<F5>", lambda _e: self.start_scan())
        self.root.bind("<F6>", lambda _e: self.start_preview())
        self.root.bind("<Return>", self._on_return_key)
        self.root.bind("<Escape>", self._on_escape_key)

    def _build_styles(self):
        self.style = ttk.Style(self.root)
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass

        self.style.configure("App.TFrame", background=BG)
        self.style.configure("Card.TFrame", background=CARD)
        self.style.configure("Card.TLabel", background=CARD, foreground=INK,
                             font=(FONT, 10))
        self.style.configure("CardMuted.TLabel", background=CARD,
                             foreground=MUTED, font=(FONT, 9))
        self.style.configure("CardTitle.TLabel", background=CARD, foreground=INK,
                             font=(FONT, 15, "bold"))
        self.style.configure("Field.TLabel", background=CARD, foreground=INK,
                             font=(FONT, 10, "bold"))
        self.style.configure("Card.TCheckbutton", background=CARD,
                             foreground=INK, font=(FONT, 10))
        self.style.map("Card.TCheckbutton",
                       background=[("active", CARD)],
                       foreground=[("active", INK)])
        self.style.configure("TCombobox", font=(FONT, 10), padding=5)
        self.style.configure("Accent.TButton", font=(FONT, 11, "bold"),
                             background=ACCENT, foreground="white",
                             borderwidth=0, focusthickness=0, padding=(16, 12))
        self.style.map("Accent.TButton",
                       background=[("active", ACCENT_ACTIVE),
                                   ("disabled", "#a8c6f5")],
                       foreground=[("disabled", "#f4f8ff")])
        self.style.configure("Secondary.TButton", font=(FONT, 10),
                             background="#e7edf6", foreground=INK,
                             borderwidth=0, padding=(12, 7))
        self.style.map("Secondary.TButton",
                       background=[("active", "#d6e2f2"),
                                   ("disabled", "#f1f4f9")],
                       foreground=[("disabled", "#a4b2c2")])
        self.style.configure("Quiet.TButton", font=(FONT, 9),
                             background="#e7edf6", foreground=INK,
                             borderwidth=0, padding=(9, 5))
        self.style.map("Quiet.TButton",
                       background=[("active", "#d6e2f2"),
                                   ("disabled", "#f1f4f9")],
                       foreground=[("disabled", "#a4b2c2")])
        self.style.configure("CropApply.TButton", font=(FONT, 10, "bold"),
                             background=ACCENT, foreground="white",
                             borderwidth=0, padding=(12, 7))
        self.style.map("CropApply.TButton",
                       background=[("active", ACCENT_ACTIVE)],
                       foreground=[("disabled", "#f4f8ff")])
        # Стили, общие с редактором предустановок (он вызывается и из
        # TwainScanDialog, и из основного приложения).
        self.style.configure("TwainAccent.TButton", font=(FONT, 11, "bold"),
                             background=ACCENT, foreground="white",
                             borderwidth=0, padding=(14, 10))
        self.style.map("TwainAccent.TButton",
                       background=[("active", ACCENT_ACTIVE),
                                   ("disabled", "#a8c6f5")],
                       foreground=[("disabled", "#f4f8ff")])
        self.style.configure("TwainQuiet.TButton", font=(FONT, 9),
                             background="#e7edf6", foreground=INK,
                             borderwidth=0, padding=(10, 7))
        self.style.map("TwainQuiet.TButton",
                       background=[("active", "#d6e2f2"),
                                   ("disabled", "#f1f4f9")],
                       foreground=[("disabled", "#a4b2c2")])
        self.style.configure("TwainLink.TButton", font=(FONT, 9),
                             background=CARD, foreground=ACCENT,
                             borderwidth=0, padding=(2, 0))
        self.style.map("TwainLink.TButton",
                       background=[("active", "#eef4ff"),
                                   ("disabled", CARD)],
                       foreground=[("active", ACCENT_ACTIVE),
                                   ("disabled", "#a4b2c2")])
        self.style.configure("Thin.Horizontal.TProgressbar",
                             troughcolor="#dce6f2", background=ACCENT,
                             borderwidth=0, lightcolor=ACCENT,
                             darkcolor=ACCENT)

    def _build_menu(self):
        self.menubar = tk.Menu(self.root, font=(FONT, 10))
        self.filemenu = tk.Menu(self.menubar, tearoff=0, font=(FONT, 10))
        self.filemenu.add_command(label="Сохранить изображение…", accelerator="Ctrl+S",
                                  command=self.save_image, state="disabled")
        self.filemenu.add_separator()
        self.filemenu.add_command(label="Выход", command=self._on_close)
        self.menubar.add_cascade(label="Файл", menu=self.filemenu)

        self.helpmenu = tk.Menu(self.menubar, tearoff=0, font=(FONT, 10))
        self.helpmenu.add_command(label="О программе", command=self._show_about)
        self.menubar.add_cascade(label="Справка", menu=self.helpmenu)
        self.root.configure(menu=self.menubar)

    def _build_ui(self):
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(1, weight=1)

        # Шапка
        header = tk.Frame(self.root, bg="#0d2843", height=96)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(1, weight=1)
        left_head = tk.Frame(header, bg="#0d2843")
        left_head.grid(row=0, column=0, sticky="w", padx=26, pady=(8, 2))
        tk.Label(left_head, text=APP_NAME, bg="#0d2843", fg="white",
                 font=(FONT, 23, "bold")).pack(anchor="w")
        tk.Label(left_head, text=f"Программа для сканера {APP_SUBTITLE}",
                 bg="#0d2843", fg="#a9c2dd", font=(FONT, 10)).pack(anchor="w")
        self.device_status = tk.Label(header, text="●  Проверяю сканер…",
                                      bg="#0d2843", fg="#b7cce3",
                                      font=(FONT, 10))
        self.device_status.grid(row=0, column=1, sticky="e", padx=26)

        main = ttk.Frame(self.root, style="App.TFrame", padding=(22, 18, 22, 16))
        main.grid(row=1, column=0, sticky="nsew")
        main.grid_columnconfigure(0, weight=0)
        main.grid_columnconfigure(1, weight=1)
        main.grid_rowconfigure(0, weight=1)

        # Левая карточка параметров
        left = tk.Frame(main, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1, width=330)
        left.grid(row=0, column=0, sticky="nsw", padx=(0, 18))
        left.grid_columnconfigure(0, weight=1)
        inner = tk.Frame(left, bg=CARD)
        inner.grid(row=0, column=0, sticky="nsew", padx=18, pady=14)
        inner.grid_columnconfigure(0, weight=1)

        self.mode_var = tk.StringVar(value=MODES[0])
        self.dpi_var = tk.StringVar(value=DPIS[0])
        self.preset_var = tk.StringVar(value=PRESETS[0][0])
        self.calib_var = tk.BooleanVar(value=True)
        self.recipe_var = tk.StringVar(value="")
        self.recipes = _load_scan_recipes()
        self._apply_recipe_fields(self._initial_recipe())

        row = 0
        recipe_head = tk.Frame(inner, bg=CARD)
        recipe_head.grid(row=row, column=0, sticky="ew")
        tk.Label(recipe_head, text="Режимы сканирования", bg=CARD, fg=INK,
                 font=(FONT, 13, "bold")).pack(side="left")
        row += 1
        self.edit_recipe_btn = ttk.Button(
            inner, text="Изменить…", command=self.edit_recipe,
            style="TwainLink.TButton")
        self.edit_recipe_btn.grid(row=row, column=0, sticky="e", pady=(0, 2))
        row += 1
        self.recipe_radios_frame = tk.Frame(inner, bg=CARD)
        self.recipe_radios_frame.grid(row=row, column=0, sticky="ew",
                                      pady=(1, 2))
        row += 1

        # Поля ниже скрыты из интерфейса (режим выбирается радиокнопками), но
        # используются логикой предустановок, редактором и сохранением.
        self.mode_cb = ttk.Combobox(inner, textvariable=self.mode_var,
                                    values=MODES, state="readonly",
                                    font=(FONT, 10))
        self.dpi_cb = ttk.Combobox(inner, textvariable=self.dpi_var,
                                   values=DPIS, state="readonly",
                                   font=(FONT, 10))
        self.preset_cb = ttk.Combobox(inner, textvariable=self.preset_var,
                                      values=[p[0] for p in PRESETS],
                                      state="readonly", font=(FONT, 10))
        self.calib_chk = ttk.Checkbutton(
            inner, text="Калибровка по белому и чёрному",
            variable=self.calib_var, style="Card.TCheckbutton")

        self.a4_hint = tk.Label(
            inner,
            text="A4 сканируется боком (297 × 210): лист положите верхом "
                 "к левому краю — скан быстрее, результат повернётся "
                 "в портрет автоматически.",
            bg=CARD, fg=MUTED, font=(FONT, 8), justify="left",
            wraplength=270)
        self.a4_hint.grid(row=row, column=0, sticky="w", pady=(0, 8))
        row += 1
        self._rebuild_recipe_radios()
        self._update_a4_hint()

        self.preview_btn = ttk.Button(inner, text="Предпросмотр  (F6)",
                                      command=self.start_preview,
                                      style="Secondary.TButton")
        self.preview_btn.grid(row=row, column=0, sticky="ew")
        row += 1
        self.scan_btn = ttk.Button(inner, text="Сканировать  (F5)",
                                   command=self.start_scan, style="Accent.TButton")
        self.scan_btn.grid(row=row, column=0, sticky="ew", pady=(7, 0))
        row += 1
        self.cancel_btn = ttk.Button(inner, text="Отмена",
                                     command=self.cancel_scan,
                                     style="Secondary.TButton", state="disabled")
        self.cancel_btn.grid(row=row, column=0, sticky="ew", pady=(7, 0))
        row += 1
        self.progress = ttk.Progressbar(inner, mode="indeterminate",
                                        style="Thin.Horizontal.TProgressbar")
        self.progress.grid(row=row, column=0, sticky="ew", pady=(12, 6))
        row += 1
        self.elapsed_var = tk.StringVar(value="Время сканирования: —")
        self.elapsed_label = tk.Label(inner, textvariable=self.elapsed_var,
                                      bg=CARD, fg=MUTED, font=(FONT, 9, "bold"),
                                      anchor="w")
        # Время показывается прямо на кнопке действия; отдельная строка скрыта.
        self.status_var = tk.StringVar(value="Готов к работе")
        self.status_label = tk.Label(inner, textvariable=self.status_var, bg=CARD,
                                     fg=MUTED, font=(FONT, 9), justify="left",
                                     wraplength=285, anchor="w")
        self.status_label.grid(row=row, column=0, sticky="ew")

        # Правая карточка результата
        right = tk.Frame(main, bg=CARD, highlightbackground=BORDER,
                         highlightthickness=1)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        toolbar = tk.Frame(right, bg=CARD)
        toolbar.grid(row=0, column=0, sticky="ew", padx=20, pady=(14, 10))
        toolbar.grid_columnconfigure(0, weight=1)
        self.right_title = tk.Label(toolbar, text="Результат", bg=CARD, fg=INK,
                                    font=(FONT, 16, "bold"))
        self.right_title.grid(row=0, column=0, sticky="w")

        btns = tk.Frame(toolbar, bg=CARD)
        btns.grid(row=0, column=1, sticky="e")
        self.normal_toolbar = tk.Frame(btns, bg=CARD)
        self.normal_toolbar.pack(side="left")
        self.crop_btn = ttk.Button(self.normal_toolbar, text="Рамка подрезки",
                                   command=self.enter_crop_mode,
                                   style="Quiet.TButton", state="disabled")
        self.crop_btn.pack(side="left", padx=(0, 6))
        self.rotate_left_btn = ttk.Button(self.normal_toolbar, text="↺  Влево",
                                          command=lambda: self.rotate_image(-90),
                                          style="Quiet.TButton", state="disabled")
        self.rotate_left_btn.pack(side="left", padx=(0, 6))
        self.rotate_right_btn = ttk.Button(self.normal_toolbar, text="↻  Вправо",
                                           command=lambda: self.rotate_image(90),
                                           style="Quiet.TButton", state="disabled")
        self.rotate_right_btn.pack(side="left", padx=(0, 10))
        self.save_btn = ttk.Button(self.normal_toolbar, text="Сохранить…",
                                   command=self.save_image,
                                   style="Secondary.TButton", state="disabled")
        self.save_btn.pack(side="left")
        self.crop_toolbar = tk.Frame(btns, bg=CARD)
        self.crop_apply_btn = ttk.Button(self.crop_toolbar, text="Применить обрезку",
                                         command=self.apply_crop,
                                         style="CropApply.TButton")
        self.crop_apply_btn.pack(side="left", padx=(0, 6))
        self.crop_cancel_btn = ttk.Button(self.crop_toolbar, text="Отмена",
                                          command=self.cancel_crop_mode,
                                          style="Quiet.TButton")
        self.crop_cancel_btn.pack(side="left")

        self.preview = tk.Canvas(right, bg=CANVAS_BG, highlightthickness=0)
        self.preview.grid(row=1, column=0, sticky="nsew", padx=20)
        self.preview.bind("<Configure>", self._on_preview_resize)
        self.preview.bind("<ButtonPress-1>", self._on_crop_press)
        self.preview.bind("<B1-Motion>", self._on_crop_drag_motion)
        self.preview.bind("<ButtonRelease-1>", self._on_crop_release)
        self.preview.bind("<Motion>", self._on_crop_hover)
        self.preview.bind("<Leave>", self._on_crop_leave)

        footer = tk.Frame(right, bg=CARD)
        footer.grid(row=2, column=0, sticky="ew", padx=20, pady=(9, 12))
        footer.grid_columnconfigure(0, weight=1)
        self.result_info_var = tk.StringVar(value="Предпросмотр ещё не выполнялся")
        tk.Label(footer, textvariable=self.result_info_var, bg=CARD, fg=MUTED,
                 font=(FONT, 9)).grid(row=0, column=0, sticky="w")
        self.footer_hint_var = tk.StringVar(
            value="F6 — предпросмотр  ·  F5 — сканировать")
        tk.Label(footer, textvariable=self.footer_hint_var, bg=CARD, fg="#93a3b5",
                 font=(FONT, 9)).grid(row=0, column=1, sticky="e")

        self._draw_placeholder()

    def _draw_placeholder(self):
        self.preview.delete("all")
        w = max(self.preview.winfo_width(), 500)
        h = max(self.preview.winfo_height(), 380)
        self.preview.create_text(w // 2, h // 2 - 34,
                                 text="Здесь появится скан",
                                 fill="#60768f", font=(FONT, 18, "bold"),
                                 width=max(240, w - 80), justify="center")
        self.preview.create_text(
            w // 2, h // 2 + 26,
            text="«Предпросмотр» — быстро (50 dpi)  ·  "
                 "«Сканировать» — готовый документ",
            fill="#8598ad", font=(FONT, 10),
            width=max(240, w - 100), justify="center")

    def _on_preview_resize(self, _event=None):
        if self._resize_job is not None:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(120, self._render_preview)

    def _render_preview(self):
        self._resize_job = None
        if self.current_image is None:
            self._preview_geom = None
            self._draw_placeholder()
            return
        self.preview.delete("all")
        w = max(self.preview.winfo_width(), 10)
        h = max(self.preview.winfo_height(), 10)
        margin = 22
        img = self.current_image
        ratio = min((w - 2 * margin) / img.width, (h - 2 * margin) / img.height)
        if ratio <= 0:
            return
        nw = max(1, int(img.width * ratio))
        nh = max(1, int(img.height * ratio))
        left = w // 2 - nw // 2
        top = h // 2 - nh // 2
        self._preview_geom = (left, top, nw, nh)
        thumb = img.resize((nw, nh), Image.Resampling.LANCZOS)
        self._preview_photo = ImageTk.PhotoImage(thumb)
        self.preview.create_rectangle(left - 1, top - 1,
                                      left + nw + 1, top + nh + 1,
                                      outline="#b4c2d3")
        self.preview.create_image(w // 2, h // 2, image=self._preview_photo,
                                  anchor="center")
        if self.crop_mode and self.crop_box is not None:
            self._draw_crop_overlay()

    # ---------- рамка подрезки ----------
    def _refresh_result_info(self):
        if self.current_image is None:
            return
        w, h = self.current_image.size
        depth = "цветной" if self.current_color else "оттенки серого"
        self.result_info_var.set(f"{w} × {h} px  ·  {self.current_dpi} dpi  ·  {depth}")

    def _crop_handle_points(self, x0, y0, x1, y1):
        """Точки маркеров в координатах холста (8 штук, если хватает места)."""
        pts = {
            "nw": (x0, y0), "ne": (x1, y0),
            "se": (x1, y1), "sw": (x0, y1),
        }
        if x1 - x0 >= 38:
            pts["n"] = ((x0 + x1) / 2, y0)
            pts["s"] = ((x0 + x1) / 2, y1)
        if y1 - y0 >= 38:
            pts["w"] = (x0, (y0 + y1) / 2)
            pts["e"] = (x1, (y0 + y1) / 2)
        return pts

    def _draw_crop_overlay(self):
        if not self.crop_mode or self.crop_box is None or self._preview_geom is None:
            return
        if self.current_image is None:
            return
        left, top, nw, nh = self._preview_geom
        img = self.current_image
        x0 = left + self.crop_box[0] * nw / img.width
        y0 = top + self.crop_box[1] * nh / img.height
        x1 = left + self.crop_box[2] * nw / img.width
        y1 = top + self.crop_box[3] * nh / img.height
        right = left + nw
        bottom = top + nh
        self.preview.delete("crop")
        dim = dict(fill="#0c2038", stipple="gray25", outline="", tags="crop")
        # Затемнение всего, что вне рамки.
        if y0 > top:
            self.preview.create_rectangle(left, top, right, y0, **dim)
        if y1 < bottom:
            self.preview.create_rectangle(left, y1, right, bottom, **dim)
        if x0 > left and y1 > y0:
            self.preview.create_rectangle(left, max(top, y0), x0, min(bottom, y1), **dim)
        if x1 < right and y1 > y0:
            self.preview.create_rectangle(x1, max(top, y0), right, min(bottom, y1), **dim)
        # Линии третей для удобного выравнивания.
        for i in (1, 2):
            gx = x0 + (x1 - x0) * i / 3
            gy = y0 + (y1 - y0) * i / 3
            self.preview.create_line(gx, y0, gx, y1, fill="#ffffff",
                                     dash=(4, 4), tags="crop")
            self.preview.create_line(x0, gy, x1, gy, fill="#ffffff",
                                     dash=(4, 4), tags="crop")
        self.preview.create_rectangle(x0 - 1, y0 - 1, x1 + 1, y1 + 1,
                                      outline="#ffffff", width=3, tags="crop")
        self.preview.create_rectangle(x0, y0, x1, y1, outline=ACCENT,
                                      width=2, tags="crop")
        for hx, hy in self._crop_handle_points(x0, y0, x1, y1).values():
            self.preview.create_rectangle(hx - 4, hy - 4, hx + 4, hy + 4,
                                          fill="#ffffff", outline=ACCENT,
                                          width=2, tags="crop")

    def _update_crop_info(self):
        if self.crop_box is None or self.current_image is None:
            return
        x0, y0, x1, y1 = self.crop_box
        cw = max(1, int(round(x1 - x0)))
        ch = max(1, int(round(y1 - y0)))
        w, h = self.current_image.size
        if self._display_is_preview:
            _dpi, _color, preset, _calib = self._current_settings()
            out_w, out_h = preset_output_size(preset)
            mm_w = cw / w * out_w
            mm_h = ch / h * out_h
            self.result_info_var.set(
                f"Рамка: {cw} × {ch} px  ·  ≈ {mm_w:.0f} × {mm_h:.0f} мм  ·  "
                f"{self.current_dpi} dpi")
        else:
            self.result_info_var.set(f"Рамка: {cw} × {ch} px из {w} × {h}")

    def _preview_info_text(self):
        if self.current_image is None:
            return "Предпросмотр ещё не выполнялся"
        img = self.current_image
        _dpi, _color, preset, _calib = self._current_settings()
        out_w, out_h = preset_output_size(preset)
        return (f"Предпросмотр: {img.width} × {img.height} px  ·  "
                f"{self.current_dpi} dpi  ·  ≈ {out_w:.0f} × {out_h:.0f} мм")

    def enter_crop_mode(self):
        if self.current_image is None or self.scanning:
            return
        self.crop_mode = True
        self.crop_box = [0.0, 0.0, float(self.current_image.width),
                         float(self.current_image.height)]
        self._crop_drag = None
        self.normal_toolbar.pack_forget()
        self.crop_toolbar.pack(side="left")
        if self._display_is_preview:
            self.crop_apply_btn.configure(text="Сканировать область")
            self.crop_cancel_btn.configure(text="Убрать рамку")
            self.footer_hint_var.set(
                "Enter — скан области  ·  Esc — убрать рамку")
            self.status_var.set(
                "Рамка: тяните за угол или сторону; скан пойдёт только по ней.")
        else:
            self.crop_apply_btn.configure(text="Применить обрезку")
            self.crop_cancel_btn.configure(text="Отмена")
            self.footer_hint_var.set("Enter — применить  ·  Esc — отмена")
            self.status_var.set("Рамка подрезки: потяните за угол или сторону, "
                                "чтобы выбрать область.")
        self.status_label.configure(fg=MUTED)
        self._render_preview()
        self._update_crop_info()
        self._set_crop_cursor("crosshair")

    def _exit_crop_mode(self):
        self.crop_mode = False
        self.crop_box = None
        self._crop_drag = None
        self.crop_toolbar.pack_forget()
        self.normal_toolbar.pack(side="left")
        if self._display_is_preview:
            self.footer_hint_var.set(
                "F5 — сканировать всю область  ·  F6 — предпросмотр")
        else:
            self.footer_hint_var.set("Ctrl+S — сохранить")
        self._set_crop_cursor("")

    def cancel_crop_mode(self):
        if not self.crop_mode:
            return
        if self._display_is_preview:
            self._exit_crop_mode()
            self._render_preview()
            self.result_info_var.set(self._preview_info_text())
            self._update_controls()
            self._set_status(
                "Рамка убрана — скан пойдёт по всей области. "
                "«Рамка подрезки» вернёт её.")
            return
        self._exit_crop_mode()
        self._render_preview()
        self._refresh_result_info()
        self.status_var.set("Рамка подрезки отменена.")
        self.status_label.configure(fg=MUTED)

    def apply_crop(self):
        if not self.crop_mode or self.current_image is None or self.crop_box is None:
            return
        if self._display_is_preview:
            # Рамка на предпросмотре задаёт область финального скана.
            self.start_scan()
            return
        img = self.current_image
        w, h = img.size
        x0, y0, x1, y1 = self.crop_box
        left = max(0, min(w - 1, int(round(x0))))
        top = max(0, min(h - 1, int(round(y0))))
        right = max(left + 1, min(w, int(round(x1))))
        bottom = max(top + 1, min(h, int(round(y1))))
        self.current_image = img.crop((left, top, right, bottom))
        self._exit_crop_mode()
        self._refresh_result_info()
        w, h = self.current_image.size
        self.status_var.set(f"Обрезка применена: {w} × {h} px.")
        self.status_label.configure(fg="#1a7f37")
        self._render_preview()

    def _set_crop_cursor(self, cursor):
        try:
            self.preview.configure(cursor=cursor)
        except tk.TclError:
            pass

    def _canvas_to_image(self, cx, cy):
        if self.current_image is None or self._preview_geom is None:
            return None
        left, top, nw, nh = self._preview_geom
        img = self.current_image
        ix = (cx - left) * img.width / max(1, nw)
        iy = (cy - top) * img.height / max(1, nh)
        ix = min(max(ix, 0.0), float(img.width))
        iy = min(max(iy, 0.0), float(img.height))
        return ix, iy

    def _crop_hit_test(self, cx, cy):
        if (not self.crop_mode or self.crop_box is None
                or self.current_image is None or self._preview_geom is None):
            return None
        left, top, nw, nh = self._preview_geom
        img = self.current_image
        x0 = left + self.crop_box[0] * nw / img.width
        y0 = top + self.crop_box[1] * nh / img.height
        x1 = left + self.crop_box[2] * nw / img.width
        y1 = top + self.crop_box[3] * nh / img.height
        best = None
        best_dist = 1e9
        for name, (hx, hy) in self._crop_handle_points(x0, y0, x1, y1).items():
            dist = max(abs(cx - hx), abs(cy - hy))
            if dist <= 11 and dist < best_dist:
                best = name
                best_dist = dist
        if best is not None:
            return best
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            return "move"
        if left <= cx <= left + nw and top <= cy <= top + nh:
            return "new"
        return None

    def _on_crop_press(self, event):
        if not self.crop_mode or self.current_image is None or self.scanning:
            return
        hit = self._crop_hit_test(event.x, event.y)
        if hit is None:
            return
        start = self._canvas_to_image(event.x, event.y)
        if start is None:
            return
        old_box = list(self.crop_box)
        self._crop_drag = {"mode": hit, "start_img": start, "old_box": old_box}
        if hit == "new":
            self.crop_box = [start[0], start[1], start[0], start[1]]
            self._draw_crop_overlay()
            self._update_crop_info()
        self._set_crop_cursor("fleur" if hit == "move" else "crosshair")

    def _on_crop_drag_motion(self, event):
        drag = self._crop_drag
        if (not self.crop_mode or drag is None
                or self.current_image is None or self.crop_box is None
                or self.scanning):
            return
        point = self._canvas_to_image(event.x, event.y)
        if point is None:
            return
        ix, iy = point
        wx, wy = float(self.current_image.width), float(self.current_image.height)
        mode = drag["mode"]
        bx0, by0, bx1, by1 = drag["old_box"]
        min_size = 16.0
        if mode == "move":
            sx, sy = drag["start_img"]
            bw, bh = bx1 - bx0, by1 - by0
            nx0 = min(max(bx0 + (ix - sx), 0.0), wx - bw)
            ny0 = min(max(by0 + (iy - sy), 0.0), wy - bh)
            self.crop_box = [nx0, ny0, nx0 + bw, ny0 + bh]
        elif mode == "new":
            sx, sy = drag["start_img"]
            x0, x1 = min(sx, ix), max(sx, ix)
            y0, y1 = min(sy, iy), max(sy, iy)
            if x1 - x0 >= min_size and y1 - y0 >= min_size:
                self.crop_box = [x0, y0, x1, y1]
        else:
            x0, y0, x1, y1 = bx0, by0, bx1, by1
            if "w" in mode:
                x0 = min(max(ix, 0.0), bx1 - min_size)
            if "e" in mode:
                x1 = max(min(ix, wx), bx0 + min_size)
            if "n" in mode:
                y0 = min(max(iy, 0.0), by1 - min_size)
            if "s" in mode:
                y1 = max(min(iy, wy), by0 + min_size)
            self.crop_box = [x0, y0, x1, y1]
        self._draw_crop_overlay()
        self._update_crop_info()

    def _on_crop_release(self, _event):
        drag = self._crop_drag
        self._crop_drag = None
        if (drag is not None and self.crop_mode and self.crop_box is not None):
            x0, y0, x1, y1 = self.crop_box
            if x1 - x0 < 16 or y1 - y0 < 16:
                self.crop_box = list(drag["old_box"])
                self._draw_crop_overlay()
                self._update_crop_info()
        if self.crop_mode:
            self._set_crop_cursor("crosshair")

    def _on_crop_hover(self, event):
        if (not self.crop_mode or self._crop_drag is not None
                or self.scanning):
            return
        hit = self._crop_hit_test(event.x, event.y)
        cursor_name = {
            "move": "fleur",
            "nw": "size_nw_se", "se": "size_nw_se",
            "ne": "size_ne_sw", "sw": "size_ne_sw",
            "n": "size_ns", "s": "size_ns",
            "e": "size_we", "w": "size_we",
            "new": "crosshair",
        }.get(hit, "crosshair")
        try:
            self.preview.configure(cursor=cursor_name)
        except tk.TclError:
            self._set_crop_cursor("sizing" if hit not in (None, "new") else "crosshair")

    def _on_crop_leave(self, _event):
        if self.crop_mode and self._crop_drag is None:
            self._set_crop_cursor("crosshair")

    def _on_return_key(self, _event=None):
        if self.crop_mode and not self.scanning:
            self.apply_crop()
            return "break"

    def _on_escape_key(self, _event=None):
        if self.crop_mode and not self.scanning:
            self.cancel_crop_mode()
            return "break"

    # ---------- проверка устройства ----------
    def _start_device_check(self):
        def work():
            dev = ms.UsbScanDevice()
            try:
                dev.open()
                desc = dev.get_device_descriptor()
                ok = (desc["vendor"], desc["product"]) == (ms.MODEL["usb_vid"], ms.MODEL["usb_pid"])
                if ok:
                    try:
                        dev.get_version()
                    except Exception:
                        pass
                self.events.put(("device", ok, desc))
            except Exception as exc:
                self.events.put(("device", False, str(exc)))
            finally:
                try:
                    dev.close()
                except Exception:
                    pass

        threading.Thread(target=work, daemon=True).start()

    # ---------- предустановки режимов ----------
    def _initial_recipe(self):
        saved = _load_main_settings()
        rid = str(saved.get("recipe_id") or "")
        recipe = next((r for r in self.recipes if r["id"] == rid), None)
        if recipe is not None:
            return recipe
        want_mode = MODES[0] if saved.get("color", True) else MODES[1]
        want_dpi = f"{saved.get('dpi', 300)} dpi"
        want_fmt = next((title for title, code in PRESETS
                         if code == saved.get("preset")), PRESETS[0][0])
        return next((r for r in self.recipes
                     if r["mode"] == want_mode and r["dpi"] == want_dpi
                     and r["format"] == want_fmt), self.recipes[0])

    def _apply_recipe_fields(self, recipe):
        if not recipe:
            return
        self.recipe_var.set(recipe["name"])
        self.mode_var.set(recipe["mode"])
        self.dpi_var.set(recipe["dpi"])
        self.preset_var.set(recipe["format"])

    def _matching_recipe(self):
        for recipe in self.recipes:
            if (recipe["mode"] == self.mode_var.get()
                    and recipe["dpi"] == self.dpi_var.get()
                    and recipe["format"] == self.preset_var.get()):
                return recipe["name"]
        return CUSTOM_RECIPE

    def _update_recipe_button(self):
        matched = next((r for r in self.recipes
                        if r["name"] == self.recipe_var.get()), None)
        self.edit_recipe_btn.configure(
            text="Создать…" if matched is None else "Изменить…")

    def _rebuild_recipe_radios(self):
        frame = getattr(self, "recipe_radios_frame", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        names = [r["name"] for r in self.recipes] + [CUSTOM_RECIPE]
        current = self.recipe_var.get()
        if current and current not in names:
            names.append(current)
        self.recipe_radios = {}
        for name in names:
            rb = tk.Radiobutton(
                frame, text=name, variable=self.recipe_var, value=name,
                command=self._on_recipe_changed, bg=CARD, fg=INK,
                activebackground="#eef4ff", activeforeground=INK,
                selectcolor="#dcebff", highlightthickness=0, bd=0,
                anchor="w", justify="left", wraplength=270,
                font=(FONT, 10), padx=2, pady=1)
            rb.pack(anchor="w", fill="x")
            self.recipe_radios[name] = rb
        self._update_a4_hint()

    def _update_a4_hint(self):
        label = getattr(self, "a4_hint", None)
        if label is None:
            return
        if self.preset_var.get() == PRESETS[0][0]:
            label.grid()
        else:
            label.grid_remove()

    def _refresh_recipe_choices(self, select=None):
        if select is not None:
            self.recipe_var.set(select)
        self._rebuild_recipe_radios()
        self._update_recipe_button()
        self._update_a4_hint()

    def _on_recipe_changed(self, _event=None):
        if self.scanning:
            return
        chosen = next((r for r in self.recipes
                       if r["name"] == self.recipe_var.get()), None)
        if chosen is None:
            self._update_recipe_button()
            self._update_a4_hint()
            return
        self._apply_recipe_fields(chosen)
        self._update_recipe_button()
        self._update_a4_hint()
        self._on_settings_changed()
        self._save_main_selection()

    def _on_settings_changed(self, _event=None):
        if self.scanning:
            return
        if (self._display_is_preview
                and self.preview_sig != self._settings_sig()):
            self._clear_preview()
            self._set_status("Режим изменён — сделайте предпросмотр заново "
                             "или нажмите «Сканировать».")

    def _save_main_selection(self):
        rid = next((r["id"] for r in self.recipes
                    if r["name"] == self.recipe_var.get()), "")
        dpi, color, preset, calib = self._current_settings()
        _save_main_settings(rid, dpi=dpi, color=color, preset=preset,
                            calibration=calib)

    def edit_recipe(self):
        """Редактор предустановки (тот же, что в окне PaperPort)."""
        if self.scanning:
            return
        existing = next((r for r in self.recipes
                         if r["name"] == self.recipe_var.get()), None)
        dpi, color, _preset, _calib = self._current_settings()
        if existing is not None:
            initial = dict(existing)
        else:
            initial = {
                "name": "",
                "mode": MODES[0] if color else MODES[1],
                "format": self.preset_var.get(),
                "dpi": self.dpi_var.get(),
            }
        host = type("_RecipeEditorHost", (), {})()
        host.root = self.root
        host.recipes = list(self.recipes)
        result = TwainScanDialog._open_recipe_editor(host, existing, initial)
        self.recipes = list(host.recipes)
        if result is None:
            return
        action, recipe = result
        if action == "saved":
            self._refresh_recipe_choices(select=recipe["name"])
            self._apply_recipe_fields(recipe)
        else:
            current = next((r for r in self.recipes
                            if r["name"] == self.recipe_var.get()),
                           self.recipes[0])
            self._refresh_recipe_choices(select=current["name"])
            self._apply_recipe_fields(current)
        self._update_recipe_button()
        self._update_a4_hint()
        self._on_settings_changed()
        self._save_main_selection()

    # ---------- управление сканированием ----------
    def _current_settings(self):
        color = self.mode_var.get() == MODES[0]
        try:
            dpi = int(self.dpi_var.get().split()[0])
        except Exception:
            dpi = 300
        preset = next((code for title, code in PRESETS
                       if title == self.preset_var.get()), "A4")
        return dpi, color, preset, bool(self.calib_var.get())

    def _settings_sig(self):
        dpi, color, preset, calib = self._current_settings()
        return (dpi, color, preset, calib)

    def _selected_settings(self):
        dpi, color, preset, _calib = self._current_settings()
        return preset_request(preset, dpi=dpi, color=color)

    def _reset_action_button_texts(self):
        self.preview_btn.configure(text="Предпросмотр  (F6)")
        self.scan_btn.configure(text="Сканировать  (F5)")

    def _tick_scan_timer(self):
        self._scan_timer_job = None
        if (not self.scanning or self._scan_started_at is None
                or self._shutting_down):
            return
        elapsed = time.monotonic() - self._scan_started_at
        prefix = "Предпросмотр" if self._job_kind == "preview" else "Сканирование"
        self.elapsed_var.set(f"{prefix}: {_format_duration(elapsed)}")
        btn = self.preview_btn if self._job_kind == "preview" else self.scan_btn
        try:
            btn.configure(text=f"{prefix}: {_format_duration(elapsed)}")
        except tk.TclError:
            pass
        if self.root.winfo_exists():
            self._scan_timer_job = self.root.after(250, self._tick_scan_timer)

    def _stop_scan_timer(self, success=False):
        if self._scan_timer_job is not None:
            try:
                self.root.after_cancel(self._scan_timer_job)
            except Exception:
                pass
            self._scan_timer_job = None
        if self._scan_started_at is None:
            return 0.0
        elapsed = time.monotonic() - self._scan_started_at
        self._scan_started_at = None
        self._last_scan_elapsed = elapsed
        prefix = "Предпросмотр" if self._job_kind == "preview" else "Сканирование"
        self.elapsed_var.set(f"{prefix}: {_format_duration(elapsed)}")
        btn = self.preview_btn if self._job_kind == "preview" else self.scan_btn
        try:
            btn.configure(text=f"{prefix}: {_format_duration(elapsed)}")
        except tk.TclError:
            pass
        try:
            self.elapsed_label.configure(fg="#1a7f37" if success else MUTED)
        except tk.TclError:
            pass
        return elapsed

    def _close_engine_main(self, fast: bool = False):
        engine = self.engine
        self.engine = None
        if engine is not None:
            try:
                engine.close(fast=fast)
            except Exception:
                pass

    def _update_controls(self):
        busy = self.scanning
        for rb in getattr(self, "recipe_radios", {}).values():
            rb.configure(state="disabled" if busy else "normal")
        for cb in (self.mode_cb, self.dpi_cb, self.preset_cb):
            cb.configure(state="disabled" if busy else "readonly")
        self.edit_recipe_btn.configure(state="disabled" if busy else "normal")
        self.calib_chk.configure(state="disabled" if busy else "normal")
        self.preview_btn.configure(state="disabled" if busy else "normal")
        self.scan_btn.configure(state="disabled" if busy else "normal")
        self.cancel_btn.configure(state="normal" if busy else "disabled")
        self.cancel_btn.configure(text="Остановить" if busy else "Отмена")
        for btn in (self.crop_apply_btn, self.crop_cancel_btn):
            btn.configure(state="disabled" if busy else "normal")
        has_img = self.current_image is not None
        has_result = has_img and not self._display_is_preview
        self.crop_btn.configure(state="normal" if (has_img and not busy) else "disabled")
        can_result = has_result and not busy and not self.crop_mode
        for btn in (self.rotate_left_btn, self.rotate_right_btn, self.save_btn):
            btn.configure(state="normal" if can_result else "disabled")
        self.filemenu.entryconfigure(
            "Сохранить изображение…",
            state="normal" if can_result else "disabled")

    def _clear_preview(self):
        if self.crop_mode and self._display_is_preview:
            self._exit_crop_mode()
        self.current_image = None
        self._display_is_preview = False
        self.preview_sig = None
        self._preview_geom = None
        self._render_preview()
        self.result_info_var.set("Предпросмотр ещё не выполнялся")
        self.right_title.configure(text="Результат")
        self.footer_hint_var.set("F6 — предпросмотр  ·  F5 — сканировать")
        self._update_controls()

    def _set_status(self, text, fg=MUTED):
        self.status_var.set(text)
        self.status_label.configure(fg=fg)

    # ---------- запуск предпросмотра / скана ----------
    def start_preview(self):
        if self.scanning:
            return
        if self.crop_mode:
            self._exit_crop_mode()
        dpi, color, preset, calibration = self._current_settings()
        # Быстрый предпросмотр: 50 dpi и без калибровки.
        self._start_job("preview", min(dpi, 50), color, preset, calibration)

    def start_scan(self):
        if self.scanning:
            return
        if self.crop_mode and not self._display_is_preview:
            self.cancel_crop_mode()
        dpi, color, preset, calibration = self._current_settings()
        self._start_job("scan", dpi, color, preset, calibration)

    def _start_job(self, kind, scan_dpi, color, preset, calibration):
        self.scanning = True
        self.cancel_event = threading.Event()
        self._job_kind = kind
        self._job_started_at = time.monotonic()
        self._last_scan_elapsed = None
        if self._scan_timer_job is not None:
            try:
                self.root.after_cancel(self._scan_timer_job)
            except Exception:
                pass
            self._scan_timer_job = None
        prefix = "Предпросмотр" if kind == "preview" else "Сканирование"
        self._reset_action_button_texts()
        self.elapsed_var.set(f"{prefix}: 00:00")
        if kind == "preview":
            self.preview_btn.configure(text="Предпросмотр: 00:00")
        else:
            self.scan_btn.configure(text="Сканирование: 00:00")
        try:
            self.elapsed_label.configure(fg=ACCENT)
        except tk.TclError:
            pass
        self._scan_timer_job = self.root.after(250, self._tick_scan_timer)
        self._update_controls()
        self.progress.start(14)
        self._set_status("Подготовка сканера…")

        request = preset_request(preset, dpi=scan_dpi, color=color)
        rotate = preset_rotated(preset)
        # Если перед нами предпросмотр и пользователь задал рамку — финальный
        # скан идёт сразу только по этой области (как в окне PaperPort).
        if (kind == "scan" and self._display_is_preview
                and self.crop_box is not None and self.current_image is not None
                and self.preview_sig == self._settings_sig()):
            pw, ph = self.current_image.size
            bx0, by0, bx1, by1 = self.crop_box
            full = (bx0 <= 0.5 and by0 <= 0.5
                    and bx1 >= pw - 0.5 and by1 >= ph - 0.5)
            if not full:
                if rotate:
                    # Предпросмотр повёрнут по часовой из альбомного A4
                    # 297 × 210: x_предпросмотра ↔ y_сканера.
                    xs_mm = (by1 - by0) / ph * request.xs
                    ys_mm = (bx1 - bx0) / pw * request.ys
                    x0_mm = request.x0 + by0 / ph * request.xs
                    y0_mm = request.y0 + (pw - bx1) / pw * request.ys
                else:
                    xs_mm = (bx1 - bx0) / pw * request.xs
                    ys_mm = (by1 - by0) / ph * request.ys
                    x0_mm = request.x0 + bx0 / pw * request.xs
                    y0_mm = request.y0 + by0 / ph * request.ys
                if xs_mm >= 1.0 and ys_mm >= 1.0:
                    request = ms.ScanRequest(
                        x0=x0_mm, y0=y0_mm, xs=xs_mm, ys=ys_mm,
                        xdpi=scan_dpi, ydpi=scan_dpi, depth=8, color=color,
                        mbs=False, mds=True, mas=False, lamp=True,
                        backtrack=False)
        info_w, info_h = ((request.ys, request.xs) if rotate
                          else (request.xs, request.ys))

        do_calibration = bool(calibration) and kind == "scan"
        prev_worker = self._worker_thread
        if prev_worker is not None and not prev_worker.is_alive():
            prev_worker = None
        worker = threading.Thread(
            target=self._worker,
            args=(kind, request, do_calibration, rotate,
                  info_w, info_h, prev_worker), daemon=True)
        self._worker_thread = worker
        worker.start()

    def _worker(self, kind, request, do_calibration, rotate,
                info_w, info_h, wait_worker=None):
        def report(text):
            self.events.put(("status", text))

        try:
            if wait_worker is not None:
                # Предыдущий результат уже показан, но каретка ещё паркуется.
                wait_worker.join(timeout=70)
            if self.engine is None:
                self.engine = ScanEngine(log=report)
            if not self.engine.opened:
                self.events.put(("status", "Открываю сканер…"))
                self.engine.open()
            image = self.engine.scan(
                request, do_calibration=do_calibration, progress=report,
                should_cancel=self.cancel_event.is_set,
                # Показываем результат сразу, не дожидаясь возврата каретки.
                finish_device=False)
            if rotate:
                image = np.ascontiguousarray(np.rot90(image, k=-1))
            self.events.put(("result", kind, image, int(request.xdpi),
                             bool(request.color), float(info_w), float(info_h)))
            try:
                if self.engine is not None:
                    self.engine.park_after_scan()
            except Exception as exc:
                self.events.put(("status", f"Парковка каретки: {exc}"))
            finally:
                self.events.put(("parked", kind))
        except ScanCancelled:
            self._close_engine_main(fast=True)
            self.events.put(("cancelled", kind))
        except Exception as exc:
            detail = traceback.format_exc()
            _write_error_log(detail)
            self._close_engine_main(fast=True)
            self.events.put(("error", kind, str(exc), detail))

    def cancel_scan(self):
        if self.scanning and self.cancel_event is not None:
            self.cancel_event.set()
            self.cancel_btn.configure(state="disabled")
            self._set_status("Останавливаю сканер…")

    def _on_preview_result(self, image, dpi, color, xs, ys):
        self.scanning = False
        self._parking = True
        self._display_is_preview = True
        self.current_image = Image.fromarray(image)
        self.current_dpi = int(dpi)
        self.current_color = bool(color)
        self.preview_sig = self._settings_sig()
        self._preview_geom = None
        elapsed = self._stop_scan_timer(success=True)
        self.progress.stop()
        self.right_title.configure(text="Предпросмотр")
        self._update_controls()
        # Рамка обрезки показывается сразу после предпросмотра.
        self.enter_crop_mode()
        self._set_status(
            f"Предпросмотр готов за {_format_duration(elapsed)}. "
            "Рамка показана — измените её и нажмите «Сканировать» (F5).")

    def _on_image(self, image, dpi, color, xs, ys):
        self.scanning = False
        self._parking = True
        self._display_is_preview = False
        self.preview_sig = None
        self.current_image = Image.fromarray(image)
        self.current_dpi = int(dpi)
        self.current_color = bool(color)
        elapsed = self._stop_scan_timer(success=True)
        self.progress.stop()
        if self.crop_mode:
            self._exit_crop_mode()
        self.right_title.configure(text="Результат")
        self._update_controls()
        self._refresh_result_info()
        self._set_status(
            f"Готово за {_format_duration(elapsed)}. "
            "Можно повернуть, обрезать или сохранить.",
            fg="#1a7f37")
        self._render_preview()

    def _poll_events(self):
        try:
            while True:
                msg = self.events.get_nowait()
                kind = msg[0]
                if kind == "device":
                    ok = msg[1]
                    if ok:
                        self.device_status.configure(text="●  Сканер подключён", fg="#8fe6a6")
                    else:
                        self.device_status.configure(text="●  Сканер не найден", fg="#ffb1aa")
                elif kind == "status":
                    if self.scanning:
                        self.status_var.set(msg[1])
                elif kind == "result":
                    job = msg[1]
                    if job == "preview":
                        self._on_preview_result(*msg[2:])
                    else:
                        self._on_image(*msg[2:])
                elif kind == "parked":
                    self._parking = False
                    if self.closing_after_scan and not self.scanning:
                        self._shutdown()
                        return
                elif kind == "cancelled":
                    job = msg[1]
                    self.scanning = False
                    self._parking = False
                    self.progress.stop()
                    prefix = "Предпросмотр" if job == "preview" else "Сканирование"
                    elapsed = self._stop_scan_timer(success=False)
                    self._update_controls()
                    if self.closing_after_scan:
                        self._shutdown()
                        return
                    verb = ("Предпросмотр отменён" if job == "preview"
                            else "Сканирование отменено")
                    self._set_status(
                        f"{verb} ({_format_duration(elapsed)}).")
                elif kind == "error":
                    job = msg[1]
                    self.scanning = False
                    self._parking = False
                    self.progress.stop()
                    self._stop_scan_timer(success=False)
                    self._update_controls()
                    if self.closing_after_scan:
                        self._shutdown()
                        return
                    self._set_status("Ошибка сканирования.", "#b42318")
                    messagebox.showerror(
                        "Не удалось выполнить сканирование",
                        f"{msg[2]}\n\nПодробности записаны в last-error.log.",
                        parent=self.root)
        except queue.Empty:
            pass
        if not self._shutting_down and self.root.winfo_exists():
            self.root.after(80, self._poll_events)

    # ---------- результат ----------
    def rotate_image(self, degrees):
        if (self.current_image is None or self.scanning
                or self._display_is_preview):
            return
        if self.crop_mode:
            self._exit_crop_mode()
        if degrees == 90:
            self.current_image = self.current_image.transpose(Image.Transpose.ROTATE_270)
        else:
            self.current_image = self.current_image.transpose(Image.Transpose.ROTATE_90)
        self._refresh_result_info()
        self._render_preview()

    def save_image(self):
        if self.current_image is None:
            return
        if self._display_is_preview:
            self._set_status(
                "Это предпросмотр. Нажмите «Сканировать» (F5), чтобы "
                "получить готовый документ.")
            return
        if self.scanning:
            return
        if self.crop_mode:
            self.status_var.set("Сначала примените или отмените рамку подрезки.")
            self.status_label.configure(fg=MUTED)
            return
        pictures = Path.home() / "Pictures"
        initialdir = pictures if pictures.exists() else Path.home()
        initialfile = "scan-" + datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + ".png"
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Сохранить изображение",
            initialdir=str(initialdir), initialfile=initialfile,
            defaultextension=".png",
            filetypes=[("PNG", "*.png"), ("JPEG", "*.jpg;*.jpeg"),
                       ("PDF", "*.pdf"), ("TIFF", "*.tif;*.tiff")],
        )
        if not path:
            return
        try:
            ext = Path(path).suffix.lower()
            img = self.current_image
            dpi = self.current_dpi
            if ext in (".jpg", ".jpeg"):
                if img.mode != "RGB":
                    img = img.convert("RGB")
                img.save(path, quality=95, dpi=(dpi, dpi), optimize=True)
            elif ext == ".pdf":
                img.save(path, "PDF", resolution=float(dpi))
            elif ext in (".tif", ".tiff"):
                img.save(path, dpi=(dpi, dpi), compression="tiff_lzw")
            else:
                img.save(path, dpi=(dpi, dpi))
            self.status_var.set(f"Сохранено: {Path(path).name}")
            self.status_label.configure(fg="#1a7f37")
        except Exception as exc:
            messagebox.showerror("Ошибка сохранения",
                                 f"Не удалось сохранить файл:\n{exc}", parent=self.root)

    def _show_about(self):
        messagebox.showinfo(
            "О программе",
            "СвойСкан — своя бесплатная программа для планшетного\n"
            "сканера Mustek ScanExpress A3 USB (055F:0210).\n\n"
            "Протокол сканера основан на свободном бэкенде SANE gt68xx\n"
            "(GPL-2.0-or-later). Свой интерфейс и движок — Python + Tkinter.\n\n"
            "Работает через штатный драйвер Windows usbscan.sys.",
            parent=self.root)

    # ---------- закрытие ----------
    def _on_close(self):
        if self.scanning:
            if messagebox.askyesno(
                    "Идёт сканирование",
                    "Сканирование ещё выполняется. Остановить его и закрыть программу?",
                    parent=self.root):
                self.closing_after_scan = True
                if self.cancel_event is not None:
                    self.cancel_event.set()
                self.cancel_btn.configure(state="disabled")
                self._set_status("Останавливаю сканер и закрываю…")
            return
        if (self._parking and self._worker_thread is not None
                and self._worker_thread.is_alive()):
            # Результат уже показан, но каретка ещё паркуется в фоне.
            self.closing_after_scan = True
            self.preview_btn.configure(state="disabled")
            self.scan_btn.configure(state="disabled")
            self.cancel_btn.configure(state="disabled")
            self._set_status("Завершаю парковку каретки…")
            return
        self._shutdown()

    def _shutdown(self):
        if self._shutting_down:
            return
        self._shutting_down = True
        self._close_engine_main(fast=True)
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> int:
        try:
            self.root.mainloop()
        finally:
            worker = self._worker_thread
            if worker is not None and worker.is_alive():
                # Даём фоновой парковке завершиться после закрытия окна.
                worker.join(timeout=90)
            self._close_engine_main(fast=True)
        return 0


def main():
    if "--self-test" in sys.argv:
        return self_test()
    if "--twain-scan" in sys.argv:
        return twain_scan_cli(sys.argv)
    smoke = "--smoke-gui" in sys.argv
    root = tk.Tk()
    app = ScanApp(root)
    if smoke:
        root.after(2500, app._shutdown)
    return app.run()


TWAIN_SETTINGS_FILE = "twain-settings.json"
MAIN_SETTINGS_FILE = "main-settings.json"


def _load_main_settings() -> dict:
    import json
    try:
        path = _app_data_dir() / MAIN_SETTINGS_FILE
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_main_settings(recipe_id: str = "", dpi: int = 300,
                        color: bool = True, preset: str = "A4",
                        calibration: bool = True) -> None:
    import json
    try:
        path = _app_data_dir() / MAIN_SETTINGS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "recipe_id": str(recipe_id or ""),
            "dpi": int(dpi),
            "color": bool(color),
            "preset": str(preset),
            "calibration": bool(calibration),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _load_twain_settings() -> dict:
    import json
    try:
        path = _app_data_dir() / TWAIN_SETTINGS_FILE
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_twain_settings(dpi: int, color: bool, preset: str,
                         calibration: bool, recipe_id: str = "") -> None:
    import json
    try:
        path = _app_data_dir() / TWAIN_SETTINGS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "dpi": int(dpi),
            "color": bool(color),
            "preset": str(preset),
            "calibration": bool(calibration),
            "recipe_id": str(recipe_id or ""),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _default_scan_recipes() -> list[dict]:
    return [dict(recipe) for recipe in DEFAULT_SCAN_RECIPES]


def _sanitize_recipe(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name", "")).strip()
    mode = raw.get("mode")
    fmt = raw.get("format")
    dpi = raw.get("dpi")
    if not name or mode not in MODES or dpi not in DPIS:
        return None
    if fmt not in {title for title, _code in PRESETS}:
        return None
    recipe_id = str(raw.get("id") or "").strip() or f"custom-{uuid.uuid4().hex[:8]}"
    return {"id": recipe_id[:64], "name": name[:80],
            "mode": mode, "format": fmt, "dpi": dpi}


def _load_scan_recipes() -> list[dict]:
    """Загрузить пользовательский список предустановок (или встроенный)."""
    import json
    defaults = _default_scan_recipes()
    try:
        path = _app_data_dir() / SCAN_PRESETS_FILE
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return defaults
    items = data.get("presets") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return defaults
    result, seen = [], set()
    for item in items:
        recipe = _sanitize_recipe(item)
        if recipe is None or recipe["id"] in seen:
            continue
        seen.add(recipe["id"])
        result.append(recipe)
    return result or defaults


def _save_scan_recipes(recipes: list[dict]) -> bool:
    import json
    try:
        path = _app_data_dir() / SCAN_PRESETS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(
            {"version": 1, "presets": recipes},
            ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


class TwainScanDialog:
    """Окно параметров и предпросмотра для сканирования из PaperPort."""

    def __init__(self, root: tk.Tk, out_path, dpi: int = 300,
                 color: bool = True, preset: str = "A4",
                 calibration: bool = True, recipe_id: str | None = None):
        self.root = root
        self.out = Path(out_path)
        self.log_path = Path(str(self.out) + ".log")
        self._log_lines: list[str] = []
        self.events: queue.Queue = queue.Queue()
        self.engine = None
        self.busy = False
        self.cancel_event = None
        self.ready_path = Path(str(self.out) + ".ready")
        self._worker_thread = None
        self._worker_done = threading.Event()
        self.result_code = 5          # 0 — скан готов, 5 — отмена пользователем
        self.preview_sig = None
        self.preview_photo = None
        self.preview_image = None
        self.preview_used_dpi = 75
        self._preview_geom = None      # (left, top, width, height) на холсте
        self.crop_mode = False
        self.crop_box = None           # [x0, y0, x1, y1] в пикселях предпросмотра
        self._crop_drag = None
        self._close_when_stopped = False
        self._shutting_down = False
        self._job_kind = ""
        self._job_dpi = 300
        self._job_label = ""
        self._job_crop = None
        self._job_started_at = None
        self._timer_job = None
        self._last_elapsed = None
        self.recipes = _load_scan_recipes()
        self._saved_recipe_id = recipe_id or ""

        self._dpi_choices = list(DPIS)
        dpi_label = f"{int(dpi)} dpi"
        if dpi_label not in self._dpi_choices:
            self._dpi_choices.insert(0, dpi_label)
        self._preset_map = {title: code for title, code in PRESETS}
        preset_title = next((title for title, code in PRESETS if code == preset),
                            PRESETS[0][0])

        self.mode_var = tk.StringVar(value=MODES[0] if color else MODES[1])
        self.dpi_var = tk.StringVar(value=dpi_label)
        self.preset_var = tk.StringVar(value=preset_title)
        self.calib_var = tk.BooleanVar(value=bool(calibration))
        self.recipe_var = tk.StringVar(value=self._initial_recipe_name())
        self.status_var = tk.StringVar(value="Выберите параметры и нажмите «Сканировать».")
        self.preview_info_var = tk.StringVar(value="Предпросмотр ещё не выполнялся")
        self.elapsed_var = tk.StringVar(value="Время сканирования: —")

        self._configure_root()
        self._build_styles()
        self._build_ui()
        self._draw_preview_placeholder(
            "Здесь появится предпросмотр",
            "Выберите режим и формат, затем нажмите «Предпросмотр»")
        self.root.protocol("WM_DELETE_WINDOW", self.on_cancel)
        self.root.bind("<Escape>", self._on_escape)
        self.root.after(80, self._poll)

    # ---------- внешний вид ----------
    def _configure_root(self):
        self.root.title("СвойСкан — сканирование из PaperPort")
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        try:
            self.root.iconbitmap(default=str(Path(__file__).with_name("icon.ico")))
        except Exception:
            pass
        width, height = 960, 790
        try:
            sx = self.root.winfo_screenwidth()
            sy = self.root.winfo_screenheight()
            self.root.geometry(f"{width}x{height}+{max(0, (sx - width) // 2)}+{max(0, (sy - height) // 2)}")
            self.root.attributes("-topmost", True)
        except Exception:
            self.root.geometry(f"{width}x{height}")

    def _build_styles(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TwainSeconary.TButton", font=(FONT, 10),
                        background="#e7edf6", foreground=INK,
                        borderwidth=0, padding=(12, 8))
        style.map("TwainSeconary.TButton",
                  background=[("active", "#d6e2f2"), ("disabled", "#f1f4f9")],
                  foreground=[("disabled", "#a4b2c2")])
        style.configure("TwainAccent.TButton", font=(FONT, 11, "bold"),
                        background=ACCENT, foreground="white",
                        borderwidth=0, padding=(14, 10))
        style.map("TwainAccent.TButton",
                  background=[("active", ACCENT_ACTIVE), ("disabled", "#a8c6f5")],
                  foreground=[("disabled", "#f4f8ff")])
        style.configure("TwainQuiet.TButton", font=(FONT, 9),
                        background="#e7edf6", foreground=INK,
                        borderwidth=0, padding=(10, 7))
        style.map("TwainQuiet.TButton",
                  background=[("active", "#d6e2f2"), ("disabled", "#f1f4f9")],
                  foreground=[("disabled", "#a4b2c2")])
        style.configure("Twain.Horizontal.TProgressbar",
                        troughcolor="#dce6f2", background=ACCENT,
                        borderwidth=0, lightcolor=ACCENT, darkcolor=ACCENT)
        style.configure("Twain.TCheckbutton", background=CARD, foreground=INK,
                        font=(FONT, 10))
        style.map("Twain.TCheckbutton",
                  background=[("active", CARD)],
                  foreground=[("active", INK)])
        style.configure("TwainLink.TButton", font=(FONT, 9),
                        background=CARD, foreground=ACCENT,
                        borderwidth=0, padding=(2, 0))
        style.map("TwainLink.TButton",
                  background=[("active", "#eef4ff"), ("disabled", CARD)],
                  foreground=[("active", ACCENT_ACTIVE), ("disabled", "#a4b2c2")])

    def _build_ui(self):
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(1, weight=1)

        header = tk.Frame(self.root, bg="#0d2843", height=84)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        tk.Label(header, text=APP_NAME, bg="#0d2843", fg="white",
                 font=(FONT, 20, "bold")).pack(anchor="w", padx=22,
                                                pady=(8, 0))
        tk.Label(header, text="Сканирование из PaperPort — параметры и предпросмотр",
                 bg="#0d2843", fg="#a9c2dd", font=(FONT, 10)).pack(
            anchor="w", padx=24)

        main = tk.Frame(self.root, bg=BG)
        main.grid(row=1, column=0, sticky="nsew", padx=16, pady=14)
        main.grid_columnconfigure(0, weight=0)
        main.grid_columnconfigure(1, weight=1)
        main.grid_rowconfigure(0, weight=1)

        left = tk.Frame(main, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1, width=330)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        left.grid_propagate(False)
        inner = tk.Frame(left, bg=CARD)
        inner.grid(row=0, column=0, sticky="nsew", padx=18, pady=8)
        inner.grid_columnconfigure(0, weight=1)

        row = 0
        recipe_head = tk.Frame(inner, bg=CARD)
        recipe_head.grid(row=row, column=0, sticky="ew")
        tk.Label(recipe_head, text="Режимы сканирования", bg=CARD, fg=INK,
                 font=(FONT, 13, "bold")).pack(side="left")
        row += 1
        self.edit_recipe_btn = ttk.Button(
            inner, text="Изменить…", command=self.edit_recipe,
            style="TwainLink.TButton")
        self.edit_recipe_btn.grid(row=row, column=0, sticky="e",
                                  pady=(0, 2))
        row += 1
        self.recipe_radios_frame = tk.Frame(inner, bg=CARD)
        self.recipe_radios_frame.grid(row=row, column=0, sticky="ew",
                                      pady=(1, 2))
        row += 1

        # Поля ниже скрыты из интерфейса: режим выбирается радиокнопками.
        # Они остаются для логики предустановок, редактора и автотестов.
        self.recipe_cb = ttk.Combobox(
            inner, textvariable=self.recipe_var,
            values=[r["name"] for r in self.recipes] + [CUSTOM_RECIPE],
            state="readonly", font=(FONT, 10))
        self.recipe_cb.bind("<<ComboboxSelected>>", self._on_recipe_changed)
        self.mode_cb = ttk.Combobox(inner, textvariable=self.mode_var,
                                    values=MODES, state="readonly",
                                    font=(FONT, 10))
        self.preset_cb = ttk.Combobox(inner, textvariable=self.preset_var,
                                      values=[title for title, _code in PRESETS],
                                      state="readonly", font=(FONT, 10))
        self.dpi_cb = ttk.Combobox(inner, textvariable=self.dpi_var,
                                   values=self._dpi_choices, state="readonly",
                                   font=(FONT, 10))
        self.calib_chk = ttk.Checkbutton(
            inner, text="Калибровка по белому/чёрному",
            variable=self.calib_var, command=self._on_calibration_changed,
            style="Twain.TCheckbutton")
        self._rebuild_recipe_radios()

        self.a4_hint = tk.Label(
            inner,
            text="A4 сканируется боком (297 × 210 мм): положите лист верхом "
                 "к левому краю стекла — результат автоматически повернётся "
                 "в портрет.",
            bg=CARD, fg=MUTED, font=(FONT, 8), wraplength=286,
            justify="left")
        self.a4_hint.grid(row=row, column=0, sticky="w", pady=(0, 7))
        row += 1
        self._update_a4_hint()

        self.preview_btn = ttk.Button(inner, text="Предпросмотр",
                                      command=self.start_preview,
                                      style="TwainSeconary.TButton")
        self.preview_btn.grid(row=row, column=0, sticky="ew")
        row += 1
        self.scan_btn = ttk.Button(inner, text="Сканировать в PaperPort",
                                   command=self.start_scan,
                                   style="TwainAccent.TButton")
        self.scan_btn.grid(row=row, column=0, sticky="ew", pady=(7, 0))
        row += 1
        self.cancel_btn = ttk.Button(inner, text="Отмена", command=self.on_cancel,
                                     style="TwainQuiet.TButton")
        self.cancel_btn.grid(row=row, column=0, sticky="ew", pady=(6, 0))
        row += 1

        self.status_label = tk.Label(inner, textvariable=self.status_var,
                                     bg=CARD, fg=MUTED, font=(FONT, 9),
                                     justify="left", wraplength=286, anchor="w")
        self.status_label.grid(row=row, column=0, sticky="ew", pady=(7, 4))
        row += 1
        self.progress_bar = ttk.Progressbar(inner, mode="indeterminate",
                                            style="Twain.Horizontal.TProgressbar")
        self.progress_bar.grid(row=row, column=0, sticky="ew")
        row += 1
        self.elapsed_label = tk.Label(
            inner, textvariable=self.elapsed_var, bg=CARD, fg=MUTED,
            font=(FONT, 9, "bold"), anchor="w")
        # Время показываем прямо на кнопке действия; отдельная строка скрыта.

        right = tk.Frame(main, bg=CARD, highlightbackground=BORDER,
                         highlightthickness=1)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)
        title_row = tk.Frame(right, bg=CARD)
        title_row.grid(row=0, column=0, sticky="ew", padx=18, pady=(10, 6))
        tk.Label(title_row, text="Предпросмотр", bg=CARD, fg=INK,
                 font=(FONT, 15, "bold")).pack(side="left")
        self.crop_btn = ttk.Button(title_row, text="Рамка обрезки",
                                    command=self.toggle_crop_mode,
                                    style="TwainQuiet.TButton", state="disabled")
        self.crop_btn.pack(side="right")
        self.preview_canvas = tk.Canvas(right, bg=CANVAS_BG,
                                        highlightthickness=0)
        self.preview_canvas.grid(row=1, column=0, sticky="nsew", padx=18)
        self.preview_canvas.bind("<Configure>", self._on_preview_configure)
        self.preview_canvas.bind("<ButtonPress-1>", self._on_crop_press)
        self.preview_canvas.bind("<B1-Motion>", self._on_crop_drag_motion)
        self.preview_canvas.bind("<ButtonRelease-1>", self._on_crop_release)
        self.preview_canvas.bind("<Motion>", self._on_crop_hover)
        self.preview_canvas.bind("<Leave>", self._on_crop_leave)
        tk.Label(right, textvariable=self.preview_info_var, bg=CARD,
                 fg=MUTED, font=(FONT, 9), anchor="w").grid(
            row=2, column=0, sticky="ew", padx=18, pady=(8, 4))
        tk.Label(right,
                 text="Предпросмотр — быстрое сканирование в пониженном разрешении "
                      "(50 dpi, без калибровки). После предпросмотра рамка обрезки "
                      "показывается сразу — её можно изменить; она применяется к финальному скану. "
                      "Формат итогового документа "
                      "в PaperPort (PDF, JPEG и т.п.) задаётся профилем PaperPort.",
                 bg=CARD, fg="#8294a8", font=(FONT, 8), justify="left",
                 wraplength=560, anchor="w").grid(
            row=3, column=0, sticky="ew", padx=18, pady=(0, 10))
        self._update_recipe_button()

    # ---------- предустановки ----------
    def _initial_recipe_name(self):
        current = (self.mode_var.get(), self.preset_var.get(), self.dpi_var.get())
        if self._saved_recipe_id:
            for recipe in self.recipes:
                if (recipe["id"] == self._saved_recipe_id
                        and (recipe["mode"], recipe["format"],
                             recipe["dpi"]) == current):
                    return recipe["name"]
        return self._matching_recipe()

    def _matching_recipe(self):
        current = (self.mode_var.get(), self.preset_var.get(), self.dpi_var.get())
        for recipe in self.recipes:
            if (recipe["mode"], recipe["format"], recipe["dpi"]) == current:
                return recipe["name"]
        return CUSTOM_RECIPE

    def _sync_recipe_from_fields(self):
        match = self._matching_recipe()
        if self.recipe_var.get() != match:
            self.recipe_var.set(match)
            self._update_recipe_button()
        self._update_a4_hint()

    def _rebuild_recipe_radios(self):
        frame = getattr(self, "recipe_radios_frame", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        names = [r["name"] for r in self.recipes] + [CUSTOM_RECIPE]
        current = self.recipe_var.get()
        if current and current not in names:
            names.append(current)
        self.recipe_radios = {}
        for name in names:
            rb = tk.Radiobutton(
                frame, text=name, variable=self.recipe_var, value=name,
                command=self._on_recipe_changed, bg=CARD, fg=INK,
                activebackground="#eef4ff", activeforeground=INK,
                selectcolor="#dcebff", highlightthickness=0, bd=0,
                anchor="w", justify="left", wraplength=245,
                font=(FONT, 10), padx=2, pady=1)
            rb.pack(anchor="w", fill="x")
            self.recipe_radios[name] = rb
        self._update_a4_hint()

    def _update_a4_hint(self):
        label = getattr(self, "a4_hint", None)
        if label is None:
            return
        if self.preset_var.get() == PRESETS[0][0]:
            label.grid()
        else:
            label.grid_remove()

    def _update_recipe_button(self):
        if not hasattr(self, "edit_recipe_btn"):
            return
        self.edit_recipe_btn.configure(
            text="Создать…" if self.recipe_var.get() == CUSTOM_RECIPE
            else "Изменить…")

    def _refresh_recipe_choices(self, select=None):
        self.recipe_cb.configure(
            values=[r["name"] for r in self.recipes] + [CUSTOM_RECIPE])
        if select is not None:
            self.recipe_var.set(select)
        self._rebuild_recipe_radios()
        self._update_recipe_button()

    def _on_recipe_changed(self, _event=None):
        if self.busy:
            return
        chosen = next((r for r in self.recipes
                       if r["name"] == self.recipe_var.get()), None)
        if chosen is None:
            self._update_recipe_button()
            self._update_a4_hint()
            return
        self.mode_var.set(chosen["mode"])
        self.preset_var.set(chosen["format"])
        self.dpi_var.set(chosen["dpi"])
        self._update_recipe_button()
        self._update_a4_hint()
        self._on_settings_changed()
        self._save_settings()

    def _on_field_changed(self, _event=None):
        if self.busy:
            return
        self._sync_recipe_from_fields()
        self._update_a4_hint()
        self._on_settings_changed()
        self._save_settings()

    def _on_calibration_changed(self, _event=None):
        if self.busy:
            return
        self._on_settings_changed()
        self._save_settings()

    def edit_recipe(self):
        """Открыть редактор выбранной предустановки (или создать новую)."""
        if self.busy:
            return
        existing = next((r for r in self.recipes
                         if r["name"] == self.recipe_var.get()), None)
        if existing is not None:
            initial = dict(existing)
        else:
            _dpi, color, _preset, _calib = self._current_settings()
            initial = {
                "name": "",
                "mode": MODES[0] if color else MODES[1],
                "format": self.preset_var.get(),
                "dpi": self.dpi_var.get(),
            }
        result = self._open_recipe_editor(existing, initial)
        if result is None:
            return
        action, recipe = result
        if action == "saved":
            self._refresh_recipe_choices(select=recipe["name"])
            self.mode_var.set(recipe["mode"])
            self.preset_var.set(recipe["format"])
            self.dpi_var.set(recipe["dpi"])
            self._update_recipe_button()
            self._update_a4_hint()
            self._on_settings_changed()
            self._save_settings()
        else:  # deleted / reset
            self._refresh_recipe_choices()
            self._sync_recipe_from_fields()
            self._on_settings_changed()
            self._save_settings()

    def _open_recipe_editor(self, existing, initial):
        """Модальное окно редактирования одной предустановки.

        Возвращает (action, recipe) либо None при отмене; список
        ``self.recipes`` и файл настроек обновляются при сохранении.
        """
        win = tk.Toplevel(self.root)
        win.title("Предустановка — СвойСкан")
        win.configure(bg=BG)
        win.resizable(False, False)
        win.transient(self.root)
        try:
            win.iconbitmap(default=str(Path(__file__).with_name("icon.ico")))
        except Exception:
            pass
        result: dict = {"value": None}

        name_var = tk.StringVar(value=initial.get("name", ""))
        mode_var = tk.StringVar(value=initial.get("mode", MODES[0]))
        format_var = tk.StringVar(value=initial.get("format", PRESETS[0][0]))
        dpi_var = tk.StringVar(value=initial.get("dpi", DPIS[0]))

        card = tk.Frame(win, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1)
        card.pack(fill="both", expand=True, padx=14, pady=14)
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="both", expand=True, padx=20, pady=16)
        tk.Label(body,
                 text="Редактировать предустановку" if existing
                 else "Новая предустановка",
                 bg=CARD, fg=INK, font=(FONT, 15, "bold")).pack(anchor="w")
        tk.Label(body, text="Название и параметры сохранятся в списке предустановок.",
                 bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w", pady=(2, 12))

        form = tk.Frame(body, bg=CARD)
        form.pack(fill="x")
        form.grid_columnconfigure(0, weight=1)
        form_row = 0
        tk.Label(form, text="Название", bg=CARD, fg=INK,
                 font=(FONT, 10, "bold")).grid(row=form_row, column=0, sticky="w")
        form_row += 1
        name_entry = ttk.Entry(form, textvariable=name_var, font=(FONT, 10))
        name_entry.grid(row=form_row, column=0, sticky="ew", pady=(2, 8))
        form_row += 1

        def add_editor_combo(caption, variable, values):
            nonlocal form_row
            tk.Label(form, text=caption, bg=CARD, fg=INK,
                     font=(FONT, 10, "bold")).grid(row=form_row, column=0,
                                                    sticky="w")
            form_row += 1
            cb = ttk.Combobox(form, textvariable=variable, values=values,
                              state="readonly", font=(FONT, 10))
            cb.grid(row=form_row, column=0, sticky="ew", pady=(2, 8))
            form_row += 1
            return cb

        add_editor_combo("Режим", mode_var, MODES)
        add_editor_combo("Формат сканирования", format_var,
                         [title for title, _code in PRESETS])
        add_editor_combo("Разрешение", dpi_var, DPIS)
        tk.Label(body,
                 text="Калибровка по белому/чёрному выполняется отдельно\n"
                      "и в предустановку не входит.",
                 bg=CARD, fg=MUTED, font=(FONT, 8), justify="left").pack(
            anchor="w", pady=(2, 0))

        btn_row = tk.Frame(body, bg=CARD)
        btn_row.pack(fill="x", side="bottom", pady=(14, 0))
        left_btns = tk.Frame(btn_row, bg=CARD)
        left_btns.pack(side="left")
        right_btns = tk.Frame(btn_row, bg=CARD)
        right_btns.pack(side="right")

        def show_error(title, text):
            messagebox.showwarning(title, text, parent=win)

        def do_save():
            name = name_var.get().strip()
            if not name:
                show_error("Не указано название",
                           "Введите название предустановки.")
                name_entry.focus_set()
                return
            if len(name) > 80:
                show_error("Слишком длинное название",
                           "Название должно быть не длиннее 80 символов.")
                return
            duplicate = next((
                r for r in self.recipes
                if r["name"].casefold() == name.casefold()
                and (existing is None or r["id"] != existing["id"])), None)
            if duplicate is not None:
                show_error("Имя уже занято",
                           f"Предустановка «{duplicate['name']}» уже есть.\n"
                           "Укажите другое название.")
                name_entry.focus_set()
                return
            data = {"name": name, "mode": mode_var.get(),
                    "format": format_var.get(), "dpi": dpi_var.get()}
            if existing is None:
                recipe = dict(data, id="custom-" + uuid.uuid4().hex[:8])
                new_recipes = self.recipes + [recipe]
            else:
                recipe = dict(existing, **data)
                new_recipes = [recipe if r["id"] == existing["id"] else r
                               for r in self.recipes]
            if not _save_scan_recipes(new_recipes):
                messagebox.showerror(
                    "Не удалось сохранить",
                    "Проверьте доступ к папке настроек:\n"
                    f"{_app_data_dir()}", parent=win)
                return
            self.recipes = new_recipes
            result["value"] = ("saved", recipe)
            win.destroy()

        def do_delete():
            if existing is None:
                return
            if len(self.recipes) <= 1:
                show_error("Нельзя удалить",
                           "Должна остаться хотя бы одна предустановка.")
                return
            if not messagebox.askyesno(
                    "Удалить предустановку?",
                    f"Удалить «{existing['name']}» из списка?", parent=win):
                return
            new_recipes = [r for r in self.recipes if r["id"] != existing["id"]]
            if not _save_scan_recipes(new_recipes):
                messagebox.showerror(
                    "Не удалось сохранить",
                    f"Проверьте доступ к папке настроек:\n{_app_data_dir()}",
                    parent=win)
                return
            self.recipes = new_recipes
            result["value"] = ("deleted", None)
            win.destroy()

        def do_reset():
            if not messagebox.askyesno(
                    "Сбросить предустановки?",
                    "Вернуть стандартный список? Все изменения и добавленные\n"
                    "вами предустановки будут удалены.", parent=win):
                return
            new_recipes = _default_scan_recipes()
            if not _save_scan_recipes(new_recipes):
                messagebox.showerror(
                    "Не удалось сохранить",
                    f"Проверьте доступ к папке настроек:\n{_app_data_dir()}",
                    parent=win)
                return
            self.recipes = new_recipes
            result["value"] = ("reset", None)
            win.destroy()

        if existing is not None:
            ttk.Button(left_btns, text="Удалить", command=do_delete,
                       style="TwainQuiet.TButton").pack(side="left", padx=(0, 6))
        ttk.Button(left_btns, text="Сбросить все…", command=do_reset,
                   style="TwainQuiet.TButton").pack(side="left")
        ttk.Button(right_btns, text="Сохранить" if existing else "Создать",
                   command=do_save, style="TwainAccent.TButton").pack(side="right")
        ttk.Button(right_btns, text="Отмена", command=win.destroy,
                   style="TwainQuiet.TButton").pack(side="right", padx=(0, 6))

        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.bind("<Escape>", lambda _e: win.destroy())
        win.update_idletasks()
        width, height = 540, 540
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - width) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.grab_set()
        name_entry.focus_set()
        win.wait_window()
        return result["value"]

    # ---------- предпросмотр ----------
    def _settings_sig(self):
        return (self.mode_var.get(), self.dpi_var.get(),
                self.preset_var.get(), bool(self.calib_var.get()))

    def _current_settings(self):
        dpi_text = self.dpi_var.get().split()[0]
        try:
            dpi = int(dpi_text)
        except ValueError:
            dpi = 300
        color = self.mode_var.get() == MODES[0]
        preset = self._preset_map.get(self.preset_var.get(), "A4")
        return dpi, color, preset, bool(self.calib_var.get())

    def _draw_preview_placeholder(self, title, subtitle):
        self._placeholder_texts = (title, subtitle)
        self.preview_canvas.delete("all")
        w = max(self.preview_canvas.winfo_width(), 400)
        h = max(self.preview_canvas.winfo_height(), 300)
        self.preview_canvas.create_text(w // 2, h // 2 - 12, text=title,
                                        fill="#60768f", font=(FONT, 15, "bold"),
                                        width=max(200, w - 60),
                                        justify="center")
        self.preview_canvas.create_text(w // 2, h // 2 + 20, text=subtitle,
                                        fill="#8598ad", font=(FONT, 9),
                                        width=max(200, w - 60),
                                        justify="center")

    def _on_preview_configure(self, _event=None):
        if self.preview_image is None:
            title, subtitle = getattr(self, "_placeholder_texts",
                                      ("Здесь появится предпросмотр",
                                       "Выберите параметры и нажмите «Предпросмотр»"))
            self._draw_preview_placeholder(title, subtitle)
        elif self._preview_geom is not None:
            self._render_preview()

    def _preview_info_text(self):
        if self.preview_image is None:
            return "Предпросмотр ещё не выполнялся"
        img = self.preview_image
        depth = "цветной" if self.mode_var.get() == MODES[0] else "оттенки серого"
        return (f"Предпросмотр: {img.width} × {img.height} px  ·  "
                f"{self.preview_used_dpi} dpi  ·  {depth}")

    def _reset_crop(self):
        self.crop_mode = False
        self.crop_box = None
        self._crop_drag = None
        if hasattr(self, "crop_btn"):
            try:
                self.crop_btn.configure(text="Рамка обрезки", state="disabled")
            except tk.TclError:
                pass

    def _clear_preview(self):
        self.preview_sig = None
        self.preview_photo = None
        self.preview_image = None
        self._preview_geom = None
        self._reset_crop()
        if not self.busy and hasattr(self, "preview_btn"):
            try:
                self.preview_btn.configure(text="Предпросмотр")
            except tk.TclError:
                pass
        self._draw_preview_placeholder(
            "Здесь появится предпросмотр",
            "Выберите режим и формат, затем нажмите «Предпросмотр»")
        self.preview_info_var.set("Предпросмотр ещё не выполнялся")

    def _render_preview(self):
        img = self.preview_image
        if img is None:
            return
        disp = img.convert("RGB") if img.mode != "RGB" else img
        self.root.update_idletasks()
        cw = max(self.preview_canvas.winfo_width(), 100)
        ch = max(self.preview_canvas.winfo_height(), 100)
        margin = 12
        ratio = min((cw - 2 * margin) / disp.width,
                    (ch - 2 * margin) / disp.height)
        if ratio <= 0:
            return
        nw = max(1, int(disp.width * ratio))
        nh = max(1, int(disp.height * ratio))
        left = cw // 2 - nw // 2
        top = ch // 2 - nh // 2
        self._preview_geom = (left, top, nw, nh)
        thumb = disp.resize((nw, nh), Image.Resampling.LANCZOS)
        self.preview_photo = ImageTk.PhotoImage(thumb)
        self.preview_canvas.delete("all")
        self.preview_canvas.create_rectangle(left - 1, top - 1,
                                              left + nw + 1, top + nh + 1,
                                              outline="#b4c2d3")
        self.preview_canvas.create_image(cw // 2, ch // 2,
                                         image=self.preview_photo,
                                         anchor="center")
        if self.crop_mode and self.crop_box is not None:
            self._draw_crop_overlay()

    def _show_preview(self, image, used_dpi):
        img = Image.fromarray(image)
        self.preview_image = img
        self.preview_used_dpi = used_dpi
        self._preview_geom = None
        self.crop_mode = False
        self.crop_box = None
        self._crop_drag = None
        self._render_preview()
        self.preview_sig = self._settings_sig()
        self.preview_info_var.set(self._preview_info_text())
        try:
            self.crop_btn.configure(text="Рамка обрезки", state="normal")
        except tk.TclError:
            pass
        # Рамка обрезки показывается сразу после предпросмотра: пользователю
        # не нужно нажимать отдельную кнопку, чтобы увидеть и подвинуть её.
        self.enter_crop_mode()

    def _on_settings_changed(self, _event=None):
        if self.busy:
            return
        if self.preview_sig is not None and self.preview_sig != self._settings_sig():
            self._clear_preview()
            self._set_status("Настройки изменены — сделайте предпросмотр "
                             "заново или нажмите «Сканировать».")

    # ---------- рамка обрезки на предпросмотре ----------
    def _crop_handle_points(self, x0, y0, x1, y1):
        pts = {
            "nw": (x0, y0), "ne": (x1, y0),
            "se": (x1, y1), "sw": (x0, y1),
        }
        if x1 - x0 >= 38:
            pts["n"] = ((x0 + x1) / 2, y0)
            pts["s"] = ((x0 + x1) / 2, y1)
        if y1 - y0 >= 38:
            pts["w"] = (x0, (y0 + y1) / 2)
            pts["e"] = (x1, (y0 + y1) / 2)
        return pts

    def _draw_crop_overlay(self):
        if (not self.crop_mode or self.crop_box is None
                or self.preview_image is None or self._preview_geom is None):
            return
        left, top, nw, nh = self._preview_geom
        img = self.preview_image
        x0 = left + self.crop_box[0] * nw / img.width
        y0 = top + self.crop_box[1] * nh / img.height
        x1 = left + self.crop_box[2] * nw / img.width
        y1 = top + self.crop_box[3] * nh / img.height
        right = left + nw
        bottom = top + nh
        cv = self.preview_canvas
        cv.delete("crop")
        dim = dict(fill="#0c2038", stipple="gray25", outline="", tags="crop")
        if y0 > top:
            cv.create_rectangle(left, top, right, y0, **dim)
        if y1 < bottom:
            cv.create_rectangle(left, y1, right, bottom, **dim)
        if x0 > left and y1 > y0:
            cv.create_rectangle(left, max(top, y0), x0, min(bottom, y1), **dim)
        if x1 < right and y1 > y0:
            cv.create_rectangle(x1, max(top, y0), right, min(bottom, y1), **dim)
        for i in (1, 2):
            gx = x0 + (x1 - x0) * i / 3
            gy = y0 + (y1 - y0) * i / 3
            cv.create_line(gx, y0, gx, y1, fill="#ffffff",
                           dash=(4, 4), tags="crop")
            cv.create_line(x0, gy, x1, gy, fill="#ffffff",
                           dash=(4, 4), tags="crop")
        cv.create_rectangle(x0 - 1, y0 - 1, x1 + 1, y1 + 1,
                            outline="#ffffff", width=3, tags="crop")
        cv.create_rectangle(x0, y0, x1, y1, outline=ACCENT,
                            width=2, tags="crop")
        for hx, hy in self._crop_handle_points(x0, y0, x1, y1).values():
            cv.create_rectangle(hx - 4, hy - 4, hx + 4, hy + 4,
                                fill="#ffffff", outline=ACCENT,
                                width=2, tags="crop")

    def _update_crop_info(self):
        if self.crop_box is None or self.preview_image is None:
            return
        x0, y0, x1, y1 = self.crop_box
        cw = max(1, int(round(x1 - x0)))
        ch = max(1, int(round(y1 - y0)))
        w, h = self.preview_image.size
        _dpi, _color, preset, _calib = self._current_settings()
        out_w, out_h = preset_output_size(preset)
        mm_w = cw / w * out_w
        mm_h = ch / h * out_h
        depth = "цветной" if self.mode_var.get() == MODES[0] else "оттенки серого"
        self.preview_info_var.set(
            f"Рамка: {cw} × {ch} px из {w} × {h}  ·  "
            f"≈ {mm_w:.0f} × {mm_h:.0f} мм  ·  {self.preview_used_dpi} dpi  ·  "
            f"{depth}")

    def enter_crop_mode(self):
        if self.preview_image is None or self.busy:
            return
        if self.preview_sig is None or self.preview_sig != self._settings_sig():
            return
        self.crop_mode = True
        self.crop_box = [0.0, 0.0, float(self.preview_image.width),
                         float(self.preview_image.height)]
        self._crop_drag = None
        self.crop_btn.configure(text="Убрать рамку")
        self._render_preview()
        self._update_crop_info()
        self._set_status("Рамка: тяните за угол/сторону или перетащите её. "
                         "Обрезка применится при сканировании.")
        self._set_crop_cursor("crosshair")

    def exit_crop_mode(self):
        if not self.crop_mode:
            return
        self.crop_mode = False
        self.crop_box = None
        self._crop_drag = None
        self.crop_btn.configure(text="Рамка обрезки")
        self._render_preview()
        self.preview_info_var.set(self._preview_info_text())
        self._set_status("Рамка убрана — будет передан весь предпросмотр.")
        self._set_crop_cursor("")

    def toggle_crop_mode(self):
        if self.crop_mode:
            self.exit_crop_mode()
        else:
            self.enter_crop_mode()

    def _set_crop_cursor(self, cursor):
        try:
            self.preview_canvas.configure(cursor=cursor)
        except tk.TclError:
            pass

    def _canvas_to_image(self, cx, cy):
        if self.preview_image is None or self._preview_geom is None:
            return None
        left, top, nw, nh = self._preview_geom
        img = self.preview_image
        ix = (cx - left) * img.width / max(1, nw)
        iy = (cy - top) * img.height / max(1, nh)
        return (min(max(ix, 0.0), float(img.width)),
                min(max(iy, 0.0), float(img.height)))

    def _crop_hit_test(self, cx, cy):
        if (not self.crop_mode or self.crop_box is None
                or self.preview_image is None or self._preview_geom is None):
            return None
        left, top, nw, nh = self._preview_geom
        img = self.preview_image
        x0 = left + self.crop_box[0] * nw / img.width
        y0 = top + self.crop_box[1] * nh / img.height
        x1 = left + self.crop_box[2] * nw / img.width
        y1 = top + self.crop_box[3] * nh / img.height
        best = None
        best_dist = 1e9
        for name, (hx, hy) in self._crop_handle_points(x0, y0, x1, y1).items():
            dist = max(abs(cx - hx), abs(cy - hy))
            if dist <= 11 and dist < best_dist:
                best = name
                best_dist = dist
        if best is not None:
            return best
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            return "move"
        if left <= cx <= left + nw and top <= cy <= top + nh:
            return "new"
        return None

    def _on_crop_press(self, event):
        if (not self.crop_mode or self.busy or self.preview_image is None
                or self.crop_box is None):
            return
        hit = self._crop_hit_test(event.x, event.y)
        if hit is None:
            return
        start = self._canvas_to_image(event.x, event.y)
        if start is None:
            return
        old_box = list(self.crop_box)
        self._crop_drag = {"mode": hit, "start_img": start, "old_box": old_box}
        if hit == "new":
            self.crop_box = [start[0], start[1], start[0], start[1]]
            self._draw_crop_overlay()
            self._update_crop_info()
        self._set_crop_cursor("fleur" if hit == "move" else "crosshair")

    def _on_crop_drag_motion(self, event):
        drag = self._crop_drag
        if (not self.crop_mode or drag is None or self.busy
                or self.preview_image is None or self.crop_box is None):
            return
        point = self._canvas_to_image(event.x, event.y)
        if point is None:
            return
        ix, iy = point
        wx, wy = float(self.preview_image.width), float(self.preview_image.height)
        mode = drag["mode"]
        bx0, by0, bx1, by1 = drag["old_box"]
        min_size = 16.0
        if mode == "move":
            sx, sy = drag["start_img"]
            bw, bh = bx1 - bx0, by1 - by0
            nx0 = min(max(bx0 + (ix - sx), 0.0), wx - bw)
            ny0 = min(max(by0 + (iy - sy), 0.0), wy - bh)
            self.crop_box = [nx0, ny0, nx0 + bw, ny0 + bh]
        elif mode == "new":
            sx, sy = drag["start_img"]
            x0, x1 = min(sx, ix), max(sx, ix)
            y0, y1 = min(sy, iy), max(sy, iy)
            if x1 - x0 >= min_size and y1 - y0 >= min_size:
                self.crop_box = [x0, y0, x1, y1]
        else:
            x0, y0, x1, y1 = bx0, by0, bx1, by1
            if "w" in mode:
                x0 = min(max(ix, 0.0), bx1 - min_size)
            if "e" in mode:
                x1 = max(min(ix, wx), bx0 + min_size)
            if "n" in mode:
                y0 = min(max(iy, 0.0), by1 - min_size)
            if "s" in mode:
                y1 = max(min(iy, wy), by0 + min_size)
            self.crop_box = [x0, y0, x1, y1]
        self._draw_crop_overlay()
        self._update_crop_info()

    def _on_crop_release(self, _event):
        drag = self._crop_drag
        self._crop_drag = None
        if drag is not None and self.crop_mode and self.crop_box is not None:
            x0, y0, x1, y1 = self.crop_box
            if x1 - x0 < 16 or y1 - y0 < 16:
                self.crop_box = list(drag["old_box"])
                self._draw_crop_overlay()
                self._update_crop_info()
        if self.crop_mode:
            self._set_crop_cursor("crosshair")

    def _on_crop_hover(self, event):
        if not self.crop_mode or self._crop_drag is not None or self.busy:
            return
        hit = self._crop_hit_test(event.x, event.y)
        cursor_name = {
            "move": "fleur",
            "nw": "size_nw_se", "se": "size_nw_se",
            "ne": "size_ne_sw", "sw": "size_ne_sw",
            "n": "size_ns", "s": "size_ns",
            "e": "size_we", "w": "size_we",
            "new": "crosshair",
        }.get(hit, "crosshair")
        try:
            self.preview_canvas.configure(cursor=cursor_name)
        except tk.TclError:
            self._set_crop_cursor("sizing" if hit not in (None, "new") else "crosshair")

    def _on_crop_leave(self, _event):
        if self.crop_mode and self._crop_drag is None:
            self._set_crop_cursor("crosshair")

    # ---------- служебные обновления интерфейса ----------
    def _set_status(self, text, fg=MUTED):
        self.status_var.set(text)
        self.status_label.configure(fg=fg)

    def _set_busy_ui(self, busy: bool):
        state = "disabled" if busy else "readonly"
        for cb in (self.recipe_cb, self.mode_cb, self.preset_cb, self.dpi_cb):
            cb.configure(state=state)
        for rb in getattr(self, "recipe_radios", {}).values():
            rb.configure(state="disabled" if busy else "normal")
        self.edit_recipe_btn.configure(state="disabled" if busy else "normal")
        self.calib_chk.configure(state="disabled" if busy else "normal")
        self.preview_btn.configure(state="disabled" if busy else "normal")
        self.scan_btn.configure(state="disabled" if busy else "normal")
        self.crop_btn.configure(
            state="normal" if (not busy and self.preview_sig is not None)
            else "disabled")
        self.cancel_btn.configure(state="normal")
        self.cancel_btn.configure(text="Остановить" if busy else "Отмена")

    def _log(self, text: str) -> None:
        self._log_lines.append(f"{datetime.now().isoformat(timespec='seconds')} {text}")
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("\n".join(self._log_lines) + "\n",
                                     encoding="utf-8")
        except Exception:
            pass

    def _save_settings(self):
        dpi, color, preset, calibration = self._current_settings()
        recipe = next((r for r in self.recipes
                       if r["name"] == self.recipe_var.get()), None)
        _save_twain_settings(dpi, color, preset, calibration,
                             recipe["id"] if recipe else "")

    def _close_engine(self, fast: bool = False):
        engine = self.engine
        self.engine = None
        if engine is not None:
            try:
                engine.close(fast=fast)
            except Exception:
                pass
            self._log("engine closed")

    def _shutdown(self):
        if self._shutting_down:
            return
        self._shutting_down = True
        # После отмены/закрытия окна не ждём длительную парковку каретки:
        # PaperPort не должен оставаться в состоянии «сканирование идёт».
        self._close_engine(fast=True)
        try:
            self.root.destroy()
        except Exception:
            pass

    # ---------- запуск предпросмотра / скана ----------
    def _tick_elapsed(self):
        self._timer_job = None
        if not self.busy or self._job_started_at is None or self._shutting_down:
            return
        elapsed = time.monotonic() - self._job_started_at
        prefix = "Предпросмотр" if self._job_kind == "preview" else "Сканирование"
        self.elapsed_var.set(f"{prefix}: {_format_duration(elapsed)}")
        btn = self.preview_btn if self._job_kind == "preview" else self.scan_btn
        try:
            btn.configure(text=f"{prefix}: {_format_duration(elapsed)}")
        except tk.TclError:
            pass
        self._timer_job = self.root.after(250, self._tick_elapsed)

    def _stop_timer(self, prefix, success=False):
        if self._timer_job is not None:
            try:
                self.root.after_cancel(self._timer_job)
            except Exception:
                pass
            self._timer_job = None
        if self._job_started_at is None:
            return 0.0
        elapsed = time.monotonic() - self._job_started_at
        self._last_elapsed = elapsed
        self.elapsed_var.set(f"{prefix}: {_format_duration(elapsed)}")
        btn = self.preview_btn if prefix == "Предпросмотр" else self.scan_btn
        try:
            btn.configure(text=f"{prefix}: {_format_duration(elapsed)}")
        except tk.TclError:
            pass
        try:
            self.elapsed_label.configure(fg="#1a7f37" if success else MUTED)
        except tk.TclError:
            pass
        return elapsed

    def start_preview(self):
        if self.busy:
            return
        dpi, color, preset, calibration = self._current_settings()
        # Быстрый предпросмотр: 50 dpi и без калибровки; калибровка
        # выполняется только для финального скана.
        self._start_job("preview", min(dpi, 50), color, preset, calibration)

    def start_scan(self):
        if self.busy:
            return
        dpi, color, preset, calibration = self._current_settings()
        self._start_job("scan", dpi, color, preset, calibration)

    def _start_job(self, kind, scan_dpi, color, preset, calibration):
        self.busy = True
        self._close_when_stopped = False
        self.cancel_event = threading.Event()
        try:
            self.ready_path.unlink()
        except OSError:
            pass
        self._worker_done.clear()
        self._job_kind = kind
        self._job_dpi = scan_dpi
        self._job_label = self.preset_var.get()
        self._job_started_at = time.monotonic()
        self._last_elapsed = None
        if self._timer_job is not None:
            try:
                self.root.after_cancel(self._timer_job)
            except Exception:
                pass
            self._timer_job = None
        prefix = "Предпросмотр" if kind == "preview" else "Сканирование"
        self.preview_btn.configure(text="Предпросмотр")
        self.scan_btn.configure(text="Сканировать в PaperPort")
        self.elapsed_var.set(f"{prefix}: 00:00")
        if kind == "preview":
            self.preview_btn.configure(text="Предпросмотр: 00:00")
        else:
            self.scan_btn.configure(text="Сканирование: 00:00")
        self.elapsed_label.configure(fg=ACCENT)
        self._timer_job = self.root.after(250, self._tick_elapsed)

        do_calibration = bool(calibration) and kind == "scan"
        crop = None
        if (kind == "scan" and self.crop_mode and self.crop_box is not None
                and self.preview_image is not None
                and self.preview_sig == self._settings_sig()):
            pw, ph = self.preview_image.size
            x0, y0, x1, y1 = self.crop_box
            if x0 > 0.5 or y0 > 0.5 or x1 < pw - 0.5 or y1 < ph - 0.5:
                crop = {"box": (float(x0), float(y0), float(x1), float(y1)),
                        "preview_size": (pw, ph)}
        self._job_crop = crop
        request = preset_request(preset, dpi=scan_dpi, color=color)
        rotate_output = preset_rotated(preset)
        post_crop = None
        region_note = ""
        if crop is not None:
            bx0, by0, bx1, by1 = crop["box"]
            pw, ph = crop["preview_size"]
            # Финальный скан сразу только по области рамки (а не весь формат
            # с последующей обрезкой) — это заметно быстрее.
            if rotate_output:
                # Предпросмотр повёрнут в портрет (по часовой стрелке из
                # альбомного скана A4 297 × 210). Возвращаем рамку в
                # координаты сканера: x_предпросмотра ↔ y_сканера.
                xs_mm = (by1 - by0) / ph * request.xs
                ys_mm = (bx1 - bx0) / pw * request.ys
                x0_mm = request.x0 + by0 / ph * request.xs
                y0_mm = request.y0 + (pw - bx1) / pw * request.ys
            else:
                xs_mm = (bx1 - bx0) / pw * request.xs
                ys_mm = (by1 - by0) / ph * request.ys
                x0_mm = request.x0 + bx0 / pw * request.xs
                y0_mm = request.y0 + by0 / ph * request.ys
            if xs_mm >= 1.0 and ys_mm >= 1.0:
                request = ms.ScanRequest(
                    x0=x0_mm, y0=y0_mm, xs=xs_mm, ys=ys_mm,
                    xdpi=scan_dpi, ydpi=scan_dpi, depth=8, color=color,
                    mbs=False, mds=True, mas=False, lamp=True,
                    backtrack=False)
                region_note = (f" region=({x0_mm:.1f},{y0_mm:.1f})mm "
                               f"{xs_mm:.1f}x{ys_mm:.1f}mm")
            else:
                post_crop = crop
        self._set_busy_ui(True)
        self._set_status("Подготовка сканера…")
        self.progress_bar.start(14)
        self._save_settings()
        crop_log = ""
        if crop is not None:
            bx0, by0, bx1, by1 = crop["box"]
            crop_log = (f" crop=({bx0:.0f},{by0:.0f})-({bx1:.0f},{by1:.0f})"
                        f" preview={crop['preview_size']}{region_note}")
        self._log(f"start {kind}: out={self.out} dpi={scan_dpi} color={color} "
                  f"preset={preset} calibration={do_calibration} "
                  f"rotate={int(rotate_output)}{crop_log}")
        prev_worker = self._worker_thread
        if prev_worker is not None and not prev_worker.is_alive():
            prev_worker = None
        self._worker_thread = threading.Thread(
            target=self._worker,
            args=(kind, request, do_calibration, post_crop, prev_worker,
                  rotate_output),
            daemon=True)
        self._worker_thread.start()

    def _worker(self, kind, request, do_calibration, crop=None, wait_worker=None,
                rotate=False):
        started = time.monotonic()

        def report(text):
            self._log(text)
            self.events.put(("status", text))

        try:
            if wait_worker is not None:
                # Предыдущий предпросмотр уже показан, но ещё паркует
                # каретку в фоне. Новый скан начинаем только после этого.
                wait_worker.join(timeout=70)
                if wait_worker.is_alive():
                    self._log("previous preview parking still running")
            if self.engine is None:
                self.engine = ScanEngine(log=self._log)
            if not self.engine.opened:
                self.engine.open()
            image = self.engine.scan(
                request, do_calibration=do_calibration, progress=report,
                should_cancel=self.cancel_event.is_set,
                # Не ждём парковку каретки до отдачи результата:
                # предпросмотр показывается сразу, BMP для PaperPort
                # сохраняется сразу, а парковка/закрытие идут фоном.
                finish_device=False)
            if rotate:
                # A4 на стекле лежал боком (297 × 210) — возвращаем портрет
                # 210 × 297.  Поворот по часовой стрелке.
                image = np.ascontiguousarray(np.rot90(image, k=-1))
            if kind == "scan":
                pil = Image.fromarray(image)
                if crop is not None:
                    pw, ph = crop["preview_size"]
                    bx0, by0, bx1, by1 = crop["box"]
                    fw, fh = pil.size
                    left = min(max(int(round(bx0 * fw / pw)), 0), fw - 1)
                    top = min(max(int(round(by0 * fh / ph)), 0), fh - 1)
                    right = min(max(int(round(bx1 * fw / pw)), left + 1), fw)
                    bottom = min(max(int(round(by1 * fh / ph)), top + 1), fh)
                    if (left, top, right, bottom) != (0, 0, fw, fh):
                        pil = pil.crop((left, top, right, bottom))
                        self._log(
                            f"crop applied: ({left},{top})-({right},{bottom}) -> "
                            f"{pil.width}x{pil.height}")
                if request.color and pil.mode != "RGB":
                    pil = pil.convert("RGB")
                self.out.parent.mkdir(parents=True, exist_ok=True)
                # DPI задаёт PaperPort размер страницы (210×297 мм для A4).
                pil.save(self.out, format="BMP",
                         dpi=(request.xdpi, request.xdpi))
                self._log(f"done: {pil.width}x{pil.height} {pil.mode} "
                          f"bytes={self.out.stat().st_size} "
                          f"elapsed={time.monotonic() - started:.1f}s")
                # Сигнал TWAIN-источнику: BMP полностью записан, можно
                # начинать передачу в PaperPort, не дожидаясь парковки.
                ready_tmp = Path(str(self.ready_path) + ".tmp")
                ready_tmp.write_text("ok\n", encoding="ascii")
                os.replace(ready_tmp, self.ready_path)
                self._log("bmp ready for TWAIN transfer")
            else:
                self._log(f"preview captured: {image.shape} "
                          f"elapsed={time.monotonic() - started:.1f}s")
            self.events.put(("result", kind, image, request.xdpi))
            if kind == "preview":
                # Сначала событие result — UI сразу показывает предпросмотр.
                # Каретку возвращаем домой уже после этого, в этом же фоновом
                # потоке; движок остаётся открытым для финального скана.
                self._log("preview shown; parking carriage…")
                try:
                    if self.engine is not None:
                        self.engine.park_after_scan()
                except Exception as exc:
                    self._log(f"park after preview: {exc}")
                finally:
                    self._log("preview parking finished")
                    self.events.put(("parked", "preview"))
        except ScanCancelled:
            self._log(f"cancelled by user after {time.monotonic() - started:.1f}s")
            # Закрываем движок в фоновом потоке, чтобы окно и PaperPort не
            # ждали остановку/парковку каретки в UI-потоке.
            self._close_engine(fast=True)
            self.events.put(("cancelled", kind))
        except Exception as exc:
            detail = traceback.format_exc()
            self._log(f"ERROR: {exc}")
            self._log(detail)
            _write_error_log(detail)
            self.events.put(("error", kind, str(exc), detail))
            if kind != "scan":
                self._close_engine()
        finally:
            if kind == "scan":
                self._close_engine()
            self._worker_done.set()

    def _poll(self):
        if self._shutting_down:
            return
        try:
            while True:
                msg = self.events.get_nowait()
                kind = msg[0]
                if kind == "status":
                    self._set_status(msg[1])
                elif kind == "result":
                    job, image, used_dpi = msg[1], msg[2], msg[3]
                    self.progress_bar.stop()
                    if job == "preview":
                        elapsed = self._stop_timer("Предпросмотр", success=True)
                        self.busy = False
                        self._show_preview(image, used_dpi)
                        self._set_busy_ui(False)
                        self._set_status(
                            f"Предпросмотр готов за {_format_duration(elapsed)}. "
                            "Рамка обрезки показана — её можно изменить "
                            "и нажать «Сканировать».")
                    else:
                        elapsed = self._stop_timer("Сканирование", success=True)
                        self._set_status(
                            f"Готово за {_format_duration(elapsed)}. "
                            "Передаю изображение в PaperPort…", "#1a7f37")
                        self.cancel_btn.configure(state="disabled")
                        self.root.after(250, self._finish_success)
                        return
                elif kind == "parked":
                    if self._close_when_stopped and not self.busy:
                        self.result_code = 5
                        self._shutdown()
                        return
                elif kind == "cancelled":
                    job = msg[1]
                    self.busy = False
                    self.progress_bar.stop()
                    elapsed = self._stop_timer(
                        "Предпросмотр" if job == "preview" else "Сканирование",
                        success=False)
                    self._log(f"cancelled after {elapsed:.1f}s")
                    if self._close_when_stopped:
                        self.result_code = 5
                        self._shutdown()
                        return
                    self._set_busy_ui(False)
                    self._set_status(
                        f"Действие отменено ({_format_duration(elapsed)}).")
                elif kind == "error":
                    job = msg[1]
                    self.busy = False
                    self.progress_bar.stop()
                    self._stop_timer(
                        "Предпросмотр" if job == "preview" else "Сканирование",
                        success=False)
                    self._set_busy_ui(False)
                    self._set_status("Ошибка сканирования.", "#b42318")
                    messagebox.showerror(
                        "Не удалось выполнить сканирование",
                        f"{msg[2]}\n\nПодробности записаны в last-error.log.",
                        parent=self.root)
        except queue.Empty:
            pass
        if not self._shutting_down:
            self.root.after(80, self._poll)

    def _finish_success(self):
        self.result_code = 0
        self._shutdown()

    def on_cancel(self):
        if self._shutting_down:
            return
        if self.busy:
            self._close_when_stopped = True
            if self.cancel_event is not None:
                self.cancel_event.set()
            self.cancel_btn.configure(state="disabled")
            self._set_status("Останавливаю сканирование…")
            return
        worker = self._worker_thread
        if worker is not None and worker.is_alive():
            # Предпросмотр уже показан, но каретка ещё паркуется в фоне.
            # Закроемся, когда фоновый поток вернёт её домой.
            self._close_when_stopped = True
            self.cancel_btn.configure(state="disabled")
            self._set_status("Останавливаю сканирование…")
            return
        self.result_code = 5
        self._shutdown()

    def _on_escape(self, _event=None):
        if self.crop_mode and not self.busy:
            self.exit_crop_mode()
            return "break"
        self.on_cancel()
        return "break"

    def run(self) -> int:
        try:
            self.root.mainloop()
        finally:
            self._close_engine()
            worker = self._worker_thread
            if worker is not None and worker.is_alive():
                # Окно уже закрыто, BMP уже передан (или ошибка/отмена
                # обработаны). Даём фоновой парковке каретки завершиться;
                # TWAIN-источник в это время уже отдаёт BMP в PaperPort.
                worker.join(timeout=90)
                if worker.is_alive():
                    self._log("shutdown: scanner cleanup still running")
                self._close_engine()
        return int(self.result_code)


_SCANNER_MUTEX = None


def _acquire_scanner_mutex(timeout_ms: int = 180000) -> None:
    """Не даём новому helper открыть сканер, пока предыдущий паркует каретку.

    TWAIN DS может выгружаться PaperPort между сканами, поэтому его
    статический хэндл helper-процесса не переживает перезагрузку DS.
    Именованный мьютекс ОС живёт, пока жив процесс-владелец, и корректно
    освобождается при его завершении (в том числе при os._exit).
    """
    global _SCANNER_MUTEX
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL,
                                     wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        handle = k32.CreateMutexW(None, False, "Local\\SvoiScan-TWAIN-Scanner")
        if not handle:
            return
        wr = k32.WaitForSingleObject(handle, int(timeout_ms))
        if wr in (0x00000000, 0x00000080):   # WAIT_OBJECT_0 / WAIT_ABANDONED
            _SCANNER_MUTEX = handle
        else:
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass
    except Exception:
        # Блокировка — вспомогательная: без неё скан всё равно должен работать.
        pass


def twain_scan_cli(argv) -> int:
    """Скан по запросу TWAIN-источника PaperPort.

    Вызывается из svoiscan.ds как:
        СвойСкан.exe --twain-scan "C:\\...\\out.bmp" --dpi 300 --color 1
    В открытом окне можно выбрать режим, формат (область), разрешение и
    калибровку, сделать предпросмотр и запустить финальный скан. Выбор
    запоминается в %LOCALAPPDATA%\\СвойСкан\\twain-settings.json.
    Результат — 24-битный (цвет) или 8-битный (серый) BMP без сжатия.
    """
    args = list(argv)
    out_path = None
    dpi = 300
    color = True
    preset = "A4"
    i = args.index("--twain-scan")
    if i + 1 < len(args) and not args[i + 1].startswith("--"):
        out_path = args[i + 1]
    for j, arg in enumerate(args):
        if arg == "--dpi" and j + 1 < len(args):
            try:
                dpi = int(args[j + 1])
            except ValueError:
                pass
        elif arg == "--color" and j + 1 < len(args):
            color = args[j + 1].strip().lower() not in ("0", "false", "no", "off")
        elif arg == "--preset" and j + 1 < len(args):
            preset = args[j + 1]
    if not out_path:
        return 2

    initial_dpi, initial_color = dpi, color
    initial_preset, initial_calibration = preset, True
    saved = _load_twain_settings()
    try:
        saved_dpi = int(saved.get("dpi", 0))
        if 50 <= saved_dpi <= 600:
            initial_dpi = saved_dpi
    except Exception:
        pass
    if isinstance(saved.get("color"), bool):
        initial_color = saved["color"]
    if isinstance(saved.get("calibration"), bool):
        initial_calibration = saved["calibration"]
    if saved.get("preset") in {code for _title, code in PRESETS}:
        initial_preset = saved["preset"]
    initial_recipe_id = saved.get("recipe_id") if isinstance(
        saved.get("recipe_id"), str) else None

    # Предыдущий helper после ранней выдачи BMP ещё паркует каретку. Новый
    # helper подождёт его здесь, прежде чем открывать диалог и сканер.
    _acquire_scanner_mutex()
    try:
        root = tk.Tk()
    except Exception:
        # No Tk display (should not happen in an interactive PaperPort
        # session): make one silent attempt with the profile defaults.
        return _twain_scan_without_dialog(out_path, initial_dpi, initial_color,
                                          initial_preset, initial_calibration)
    dialog = TwainScanDialog(root, out_path, dpi=initial_dpi,
                             color=initial_color, preset=initial_preset,
                             calibration=initial_calibration,
                             recipe_id=initial_recipe_id)
    return dialog.run()


def _twain_scan_without_dialog(out_path, dpi, color, preset, calibration) -> int:
    from PIL import Image
    out = Path(out_path)
    log_path = Path(str(out) + ".log")
    lines = []

    def log_line(text):
        lines.append(f"{datetime.now().isoformat(timespec='seconds')} {text}")
        try:
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass

    engine = ScanEngine(log=log_line)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        engine.open()
        image = engine.scan(preset_request(preset, dpi=dpi, color=color),
                            do_calibration=calibration, progress=log_line)
        pil = Image.fromarray(image)
        if color and pil.mode != "RGB":
            pil = pil.convert("RGB")
        pil.save(out, format="BMP", dpi=(dpi, dpi))
        return 0
    except Exception as exc:
        detail = traceback.format_exc()
        log_line(f"ERROR: {exc}\n{detail}")
        _write_error_log(detail)
        return 1
    finally:
        try:
            engine.close()
        except Exception:
            pass

def self_test() -> int:
    """Проверка целостности сборки: модули, numpy/Pillow, прошивка и расчёт."""
    import numpy  # noqa: F401
    import PIL  # noqa: F401
    import scanner_engine  # noqa: F401

    fw = Path(__file__).with_name("firmware") / "A32fw.usb"
    if not fw.exists() or fw.stat().st_size != 8192:
        return 2
    req = ms.ScanRequest(0, 0, 210, 297, 300, 300, 8, True)
    params = ms.compute_setup_scan(req, "scan")
    if params.pixel_xs != 2480 or params.pixel_ys != 3508:
        return 3
    if not params.line_mode and params.scan_bpl <= 0:
        return 4
    return 0


if __name__ == "__main__":
    _rc = main()
    if "--twain-scan" in sys.argv:
        # TWAIN DS ждёт завершения helper-процесса и только потом сообщает
        # PaperPort об окончании скана. Не тратим время на штатную финализацию
        # интерпретатора/Tk: после закрытия окна процесс должен завершиться
        # как можно быстрее, чтобы PaperPort не оставался «в сканировании».
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(int(_rc))
    sys.exit(_rc)
