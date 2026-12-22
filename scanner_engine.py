"""Высокоуровневый движок сканирования Mustek ScanExpress A3 USB.

Порт основных шагов SANE gt68xx: калибровка по белому/чёрному, захват
изображения, гамма и компенсация разноса цветовых линеек.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Callable

import numpy as np

import mustek_scanner as ms


class ScanCancelled(Exception):
    pass


def _check_cancel(should_cancel) -> None:
    if should_cancel is not None and should_cancel():
        raise ScanCancelled()


class ScanEngine:
    def __init__(self, device_name: str = r"\\.\Usbscan0", log=print):
        self.device = ms.UsbScanDevice(device_name)
        self.log = log
        self.opened = False
        self.lamp_is_on = False
        self.lamp_on_at = 0.0
        self.afe = list(ms.MODEL["afe_default"])
        self.exposure = list(ms.MODEL["exposure_default"])
        self.calibration = None
        self.firmware_uploaded_this_run = False

    # ---- жизненный цикл ----
    def open(self) -> None:
        if self.opened:
            return
        self.device.open()
        self.opened = True
        try:
            desc = self.device.get_device_descriptor()
            if (desc["vendor"], desc["product"]) != (ms.MODEL["usb_vid"], ms.MODEL["usb_pid"]):
                raise ms.ScannerError(
                    "Подключён другой сканер: "
                    f"{desc['vendor']:04X}:{desc['product']:04X}")
            if not self.device.check_firmware_loaded():
                fw_path = __import__("pathlib").Path(__file__).with_name("firmware") / "A32fw.usb"
                self.device.download_firmware(fw_path.read_bytes())
                self.firmware_uploaded_this_run = True
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and not self.device.check_firmware_loaded():
                    time.sleep(0.2)
                if not self.device.check_firmware_loaded():
                    raise ms.ScannerError("Прошивка загружена, но сканер не ответил")
            self.device.get_id()
            if not self.device.get_power_status():
                raise ms.ScannerError("Сканер не готов (нет питания?)")
            self.device.lamp_control(True, False)
            self.lamp_is_on = True
            self.lamp_on_at = time.monotonic()
            self.device.stop_scan()
            self.device.wait_for_positioning()
            self.device.carriage_home()
            self.device.wait_for_positioning()
        except Exception:
            self.device.close()
            self.opened = False
            raise

    def close(self, fast: bool = False) -> None:
        if not self.opened:
            return
        try:
            try:
                self.device.stop_scan()
                self.device.wait_for_positioning(timeout=3 if fast else 30)
                self.device.carriage_home()
                self.device.wait_for_positioning(timeout=3 if fast else 30)
            except Exception:
                pass
            if self.lamp_is_on:
                try:
                    self.device.lamp_control(False, False)
                except Exception:
                    pass
                self.lamp_is_on = False
        finally:
            self.device.close()
            self.opened = False

    def wait_for_lamp(self, seconds: float = 10.0, should_cancel=None) -> None:
        """Короткий прогрев лампы после включения (CIS + лампа)."""
        if not self.lamp_is_on:
            self.device.lamp_control(True, False)
            self.lamp_is_on = True
            self.lamp_on_at = time.monotonic()
        left = seconds - (time.monotonic() - self.lamp_on_at)
        if left > 0:
            self.log(f"Прогрев лампы: {left:.0f} с…")
            # Сон короткими шагами: отмена должна срабатывать сразу, а не
            # ждать конца прогрева.
            deadline = time.monotonic() + left
            while True:
                _check_cancel(should_cancel)
                remain = deadline - time.monotonic()
                if remain <= 0:
                    break
                time.sleep(min(0.1, remain))

    # ---- низкоуровневые шаги сканирования ----
    def _start_scan_extended(self, request: ms.ScanRequest, action: str,
                             progress: Callable[[str], None] | None = None,
                             should_cancel=None) -> ms.ScanParameters:
        self.device.wait_for_positioning()
        params = self.device.setup_scan(request, action)
        self.device.set_exposure(self.exposure)
        self.device.set_afe(self.afe)
        self.device.wait_for_positioning()
        self.device.start_scan()
        ready = False
        for _ in range(600):
            _check_cancel(should_cancel)
            if self.device.is_data_ready():
                ready = True
                break
            time.sleep(0.05)
        if not ready:
            raise ms.ScannerError("Сканер не сообщил о готовности данных")
        return params

    @staticmethod
    def _gamma_table() -> np.ndarray:
        gamma = ms.MODEL["gamma"]
        i = np.arange(256, dtype=np.float64)
        t = np.floor(255.0 * np.power((i + 1.0) / 256.0, 1.0 / gamma) + 0.5)
        return np.clip(t, 0, 255).astype(np.uint8)

    def _read_gray_lines(self, count: int, scan_bpl: int, pixel_xs: int,
                         should_cancel=None) -> list[bytes]:
        out = []
        for _ in range(count):
            _check_cancel(should_cancel)
            out.append(self.device.read_exact(scan_bpl)[:pixel_xs])
        return out

    def _read_color_lines(self, count: int, scan_bpl: int, pixel_xs: int,
                          should_cancel=None) -> list[bytes]:
        # scan_bpl = scan_xs*3 (для 8-битного цветного pixel-mode), берём pixel_xs*3.
        out = []
        for _ in range(count):
            _check_cancel(should_cancel)
            out.append(self.device.read_exact(scan_bpl)[:pixel_xs * 3])
        return out

    @staticmethod
    def _gray_to_16(raw_lines: list[bytes]) -> np.ndarray:
        arr = np.frombuffer(b"".join(raw_lines), dtype=np.uint8)
        return (arr.astype(np.uint32) * 257).reshape(len(raw_lines), -1)

    @staticmethod
    def _color_to_16(raw_lines: list[bytes], pixel_xs: int) -> np.ndarray:
        a = np.frombuffer(b"".join(raw_lines), dtype=np.uint8).reshape(len(raw_lines), pixel_xs, 3)
        return a.astype(np.uint32) * 257

    # ---- калибровка ----
    def _calibrate(self, request: ms.ScanRequest, progress=None,
                   should_cancel=None) -> None:
        if request.depth != 8:
            raise ms.ScannerError("Поддерживается только 8 бит на канал")
        self.calibration = None
        # SANE при выключенной «грубой» авто-калибровке сначала снимает
        # белую полосу (mbs=True), затем при выключенной лампе — тёмный кадр.
        req_white = replace(request, mbs=True, mds=True, mas=False, lamp=True,
                            backtrack=False, backtrack_lines=0)
        if progress:
            progress("Калибровка: белая полоса…")
        params = self._start_scan_extended(req_white, "calibrate", progress,
                                           should_cancel)
        if request.color:
            raw = self._read_color_lines(params.pixel_ys, params.scan_bpl, params.pixel_xs,
                                         should_cancel)
            white = self._color_to_16(raw, params.pixel_xs).sum(axis=0, dtype=np.float64)
        else:
            raw = self._read_gray_lines(params.pixel_ys, params.scan_bpl, params.pixel_xs,
                                        should_cancel)
            white = self._gray_to_16(raw).sum(axis=0, dtype=np.float64)
        self.device.stop_scan()
        white /= max(params.pixel_ys, 1)
        if progress:
            progress("Калибровка: тёмный кадр…")

        req_black = replace(request, mbs=False, mds=False, mas=False, lamp=False,
                            backtrack=False, backtrack_lines=0)
        self.device.lamp_control(False, False)
        self.lamp_is_on = False
        time.sleep(0.3)
        params2 = self._start_scan_extended(req_black, "calibrate", progress,
                                            should_cancel)
        if request.color:
            raw = self._read_color_lines(params2.pixel_ys, params2.scan_bpl, params2.pixel_xs,
                                         should_cancel)
            black = self._color_to_16(raw, params2.pixel_xs).sum(axis=0, dtype=np.float64)
        else:
            raw = self._read_gray_lines(params2.pixel_ys, params2.scan_bpl, params2.pixel_xs,
                                        should_cancel)
            black = self._gray_to_16(raw).sum(axis=0, dtype=np.float64)
        self.device.stop_scan()
        black /= max(params2.pixel_ys, 1)

        self.device.lamp_control(True, False)
        self.lamp_is_on = True
        self.lamp_on_at = time.monotonic()
        if progress:
            progress("Калибровка завершена")

        white_i = white.astype(np.uint32)
        black_i = black.astype(np.uint32)
        diff = np.where(white_i > black_i, white_i - black_i, 1).astype(np.uint32)
        diff = np.minimum(diff, 65535)
        self.calibration = {"white": white_i, "black": black_i, "diff": diff}

    def _process_channel(self, values16: np.ndarray, calib: dict) -> np.ndarray:
        """Калибровка одной строки/канала, как gt68xx_calibrator_process_line."""
        src = values16.astype(np.uint32)
        black = calib["black"]
        diff = calib["diff"]
        over = src > black
        val = np.zeros_like(src, dtype=np.uint32)
        black_b = np.broadcast_to(black, src.shape)
        diff_b = np.broadcast_to(diff, src.shape)
        val[over] = (((src[over].astype(np.uint64) - black_b[over]) * 65535)
                     // diff_b[over]).astype(np.uint32)
        np.clip(val, 0, 65535, out=val)
        val[~over] = 0
        return val

    # ---- основное сканирование ----
    def scan(self, request: ms.ScanRequest, do_calibration: bool = True,
             progress: Callable[[str], None] | None = None,
             should_cancel: Callable[[], bool] | None = None,
             finish_device: bool = True) -> np.ndarray:
        try:
            return self._scan_inner(request, do_calibration, progress, should_cancel,
                                    finish_device=finish_device)
        except ScanCancelled:
            self._cleanup_after_error(fast=True)
            raise
        except Exception:
            self._cleanup_after_error()
            raise

    def _cleanup_after_error(self, fast: bool = False) -> None:
        if not self.opened:
            return
        try:
            self.device.stop_scan()
            self.device.wait_for_positioning(timeout=3 if fast else 15)
            self.device.carriage_home()
            self.device.wait_for_positioning(timeout=3 if fast else 15)
        except Exception:
            pass

    def _scan_inner(self, request: ms.ScanRequest, do_calibration: bool = True,
                    progress: Callable[[str], None] | None = None,
                    should_cancel=None,
                    finish_device: bool = True) -> np.ndarray:
        """Вернуть изображение uint8: (H, W) для серого или (H, W, 3) для цвета."""
        if not self.opened:
            self.open()
        if request.depth != 8:
            raise ms.ScannerError("Поддерживается только 8 бит на канал")
        if request.use_ta:
            raise ms.ScannerError("Прозрачный адаптер не поддерживается")

        self.wait_for_lamp(10.0, should_cancel)
        _check_cancel(should_cancel)
        if progress:
            progress("Подготовка сканера…")

        # Остановить возможный старый скан и поставить каретку в начало.
        self.device.stop_scan()
        self.device.wait_for_positioning()
        self.device.carriage_home()
        self.device.wait_for_positioning()

        # В SANE перед основным сканом выполняется калибровка.
        self.afe = list(ms.MODEL["afe_default"])
        self.exposure = list(ms.MODEL["exposure_default"])
        if do_calibration:
            self._calibrate(request, progress, should_cancel)

        if progress:
            progress("Сканирование…")
        # После калибровки SANE сканирует с mbs=False (каретка уже у начала
        # рабочей области после калибровочных проходов).
        final_req = replace(request, calculate=False, mbs=False, mds=True,
                            mas=False, lamp=True, backtrack=False,
                            backtrack_lines=0)
        params = self.device.setup_scan(final_req, "scan")
        self.device.set_exposure(self.exposure)
        self.device.set_afe(self.afe)
        self.device.wait_for_positioning()
        self.device.start_scan()
        ready = False
        for _ in range(600):
            _check_cancel(should_cancel)
            if self.device.is_data_ready():
                ready = True
                break
            time.sleep(0.05)
        if not ready:
            raise ms.ScannerError("Сканер не сообщил о готовности данных")

        total_lines = params.pixel_ys + params.overscan_lines
        if params.color and not params.line_mode:
            raw_lines = []
            for _ in range(total_lines):
                _check_cancel(should_cancel)
                raw_lines.append(self.device.read_exact(params.scan_bpl))
            if progress:
                progress("Обработка изображения…")
            return self._assemble_color(raw_lines, params, finish_device)
        elif not params.color:
            raw_lines = []
            for _ in range(params.pixel_ys + params.overscan_lines):
                _check_cancel(should_cancel)
                raw_lines.append(self.device.read_exact(params.scan_bpl)[:params.pixel_xs])
            if progress:
                progress("Обработка изображения…")
            return self._assemble_gray(raw_lines, params, finish_device)
        else:
            raise ms.ScannerError("Цветной line-mode пока не поддерживается")

    def _finish_scan_device(self) -> None:
        try:
            self.device.stop_scan()
            self.device.wait_for_positioning(timeout=60)
            self.device.carriage_home()
            self.device.wait_for_positioning(timeout=60)
        except Exception:
            pass

    def park_after_scan(self) -> None:
        """Остановить каретку и вернуть домой, оставив устройство открытым.

        Используется после раннего показа предпросмотра: изображение уже
        отдано в UI, а парковка идёт в фоновом потоке перед следующим сканом.
        """
        if not self.opened:
            return
        try:
            self.device.stop_scan()
            self.device.wait_for_positioning(timeout=30)
            self.device.carriage_home()
            self.device.wait_for_positioning(timeout=30)
        except Exception:
            pass

    def _assemble_gray(self, raw_lines: list[bytes], params: ms.ScanParameters,
                       finish_device: bool = True) -> np.ndarray:
        # отбрасываем overscan в начале (для данной модели у серого он 0)
        lines = raw_lines[params.overscan_lines:params.overscan_lines + params.pixel_ys]
        arr = np.frombuffer(b"".join(lines), dtype=np.uint8).reshape(params.pixel_ys, params.pixel_xs)
        arr16 = arr.astype(np.uint32) * 257
        if self.calibration is not None:
            # калибровка была сделана для ширины/режима; проверим размеры
            cal = self.calibration
            if cal["diff"].ndim == 1 and cal["diff"].shape[0] == params.pixel_xs:
                val = self._process_channel(arr16, cal)
                g = self._gamma_table()
                out = g[(val >> 8).astype(np.uint32)]
                if finish_device:
                    self._finish_scan_device()
                return out.astype(np.uint8)
        if finish_device:
            self._finish_scan_device()
        g = self._gamma_table()
        return g[arr].astype(np.uint8)

    def _assemble_color(self, raw_lines: list[bytes], params: ms.ScanParameters,
                        finish_device: bool = True) -> np.ndarray:
        # разбираем все сырые строки (пиксели RGB вперемешку)
        used = b"".join(line[:params.pixel_xs * 3] for line in raw_lines)
        raw = np.frombuffer(used, dtype=np.uint8).reshape(len(raw_lines), params.pixel_xs, 3)
        out = np.empty((params.pixel_ys, params.pixel_xs, 3), dtype=np.uint8)
        gtab = self._gamma_table()
        dark = params.overscan_lines
        for c, shift in enumerate((params.ld_shift_r, params.ld_shift_g, params.ld_shift_b)):
            start = dark - shift
            vals = raw[start:start + params.pixel_ys, :, c].astype(np.uint32) * 257
            if self.calibration is not None:
                if self.calibration["diff"].ndim == 2 and self.calibration["diff"].shape[1] == 3:
                    v = self._process_channel(vals, {
                        "black": self.calibration["black"][:, c],
                        "diff": self.calibration["diff"][:, c],
                    })
                    out[:, :, c] = gtab[(v >> 8).astype(np.uint32)]
                    continue
            out[:, :, c] = gtab[vals >> 8]
        if finish_device:
            self._finish_scan_device()
        return out


OUTPUT_SIZES_MM = {
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "full": (297.0, 433.0),
}

# A4 сканируется повёрнутым на 90°: по стеклу каретка проходит 210 мм вместо
# 297 мм (на ~30 % меньше строк), а готовое изображение поворачивается обратно
# в портрет.  A3 и вся область не помещаются на стекло в альбомной ориентации.
ROTATED_SCAN_PRESETS = {"A4"}


def preset_rotated(preset: str) -> bool:
    return preset in ROTATED_SCAN_PRESETS


def preset_output_size(preset: str) -> tuple[float, float]:
    """Размер итогового документа в мм (портрет A4 — 210 × 297)."""
    return OUTPUT_SIZES_MM.get(preset, OUTPUT_SIZES_MM["A4"])


def preset_request(preset: str, dpi: int = 300, color: bool = True) -> ms.ScanRequest:
    """Запрос с координатами из верхнего левого угла стекла.

    Для A4 область на стекле — 297 × 210 мм (лист кладётся боком), чтобы
    каретка проходила короткое расстояние. Вызывающий код поворачивает
    результат обратно в портрет (preset_rotated()).
    """
    w, h = preset_output_size(preset)
    if preset_rotated(preset):
        w, h = h, w
    return ms.ScanRequest(x0=0.0, y0=0.0, xs=w, ys=h, xdpi=dpi, ydpi=dpi,
                          depth=8, color=color, mbs=False, mds=True,
                          mas=False, lamp=True, backtrack=False)
