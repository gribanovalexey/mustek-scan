"""Низкоуровневый драйвер Mustek ScanExpress A3 USB (GT6816) для Windows.

Протокол / геометрия этого сканера портированы из свободного бэкенда SANE
gt68xx (GPL-2.0-or-later, авторы Sergey Vlasov, Henning Geinitz и др.).
Транспорт — штатный драйвер Windows usbscan.sys: управляющие запросы через
IOCTL_SEND_USB_REQUEST, чтение изображения через bulk-канал ReadFile.
"""

from __future__ import annotations

import ctypes
import struct
import sys
import time
from dataclasses import dataclass, field
from ctypes import wintypes


class ScannerError(RuntimeError):
    pass


GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _ctl(device_type: int, function: int, method: int = 0, access: int = 0) -> int:
    return (device_type << 16) | (access << 14) | (function << 2) | method


FILE_DEVICE_USB_SCAN = 0x8000
IOCTL_INDEX = 0x0800
IOCTL_GET_VERSION = _ctl(FILE_DEVICE_USB_SCAN, IOCTL_INDEX + 0)
IOCTL_GET_CHANNEL_ALIGN_RQST = _ctl(FILE_DEVICE_USB_SCAN, IOCTL_INDEX + 5)
IOCTL_GET_DEVICE_DESCRIPTOR = _ctl(FILE_DEVICE_USB_SCAN, IOCTL_INDEX + 6)
IOCTL_SEND_USB_REQUEST = _ctl(FILE_DEVICE_USB_SCAN, IOCTL_INDEX + 9)
IOCTL_GET_PIPE_CONFIGURATION = _ctl(FILE_DEVICE_USB_SCAN, IOCTL_INDEX + 10)
IOCTL_SET_TIMEOUT = _ctl(FILE_DEVICE_USB_SCAN, IOCTL_INDEX + 11)


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.DeviceIoControl.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
    wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
_k32.DeviceIoControl.restype = wintypes.BOOL
_k32.ReadFile.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
]
_k32.ReadFile.restype = wintypes.BOOL
_k32.WriteFile.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
]
_k32.WriteFile.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL


def _win_error() -> tuple[int, str]:
    err = ctypes.get_last_error()
    return err, ctypes.FormatError(err).strip()


class IO_BLOCK_EX(ctypes.Structure):
    _fields_ = [
        ("uOffset", wintypes.ULONG),
        ("uLength", wintypes.ULONG),
        ("pbyData", ctypes.c_void_p),
        ("uIndex", wintypes.ULONG),
        ("bRequest", ctypes.c_ubyte),
        ("bmRequestType", ctypes.c_ubyte),
        ("fTransferDirectionIn", ctypes.c_ubyte),
    ]


# ---- Параметры именно Mustek ScanExpress A3 USB (055f:0210), из SANE ----
MODEL = {
    "name": "Mustek ScanExpress A3 USB",
    "usb_vid": 0x055F,
    "usb_pid": 0x0210,
    "optical_xdpi": 300,
    "optical_ydpi": 600,
    "base_xdpi": 300,
    "base_ydpi": 300,
    "x_offset": 7.0,
    "y_offset": 11.5,
    "x_size": 297.0,
    "y_size": 433.0,
    "y_offset_calib": 2.4,
    "x_offset_mark": 0.0,
    "ld_shift_r": 0,
    "ld_shift_g": 5,
    "ld_shift_b": 5,
    "ld_shift_double": 0,
    "calibration_height": 2.5,
    "is_cis": True,
    "flags": 1 << 6,  # GT68XX_FLAG_CIS_LAMP
    "afe_default": (0x14, 0x05, 0x12, 0x05, 0x17, 0x0C),
    "exposure_default": (0x157, 0x157, 0x157),
    "gamma": 1.5,
    "max_pixel_mode": 15600,
    "resolutions": (600, 300, 150, 75, 50),
}


@dataclass
class ScanRequest:
    x0: float            # мм, левый край
    y0: float            # мм, верхний край
    xs: float            # мм, ширина
    ys: float            # мм, высота
    xdpi: int = 300
    ydpi: int = 300
    depth: int = 8
    color: bool = True
    mbs: bool = False
    mds: bool = True
    mas: bool = False
    lamp: bool = True
    calculate: bool = False
    use_ta: bool = False
    backtrack: bool = False
    backtrack_lines: int = 0


@dataclass
class ScanParameters:
    xdpi: int
    ydpi: int
    depth: int
    color: bool
    pixel_xs: int
    pixel_ys: int
    scan_xs: int
    scan_ys: int
    scan_bpl: int
    line_mode: bool
    overscan_lines: int
    ld_shift_r: int = 0
    ld_shift_g: int = 0
    ld_shift_b: int = 0
    ld_shift_double: int = 0
    double_column: int = 0
    pixel_x0: int = 0


def _mm_to_px(mm: float, dpi: int) -> int:
    return int(mm * dpi / 25.4 + 0.5)


def compute_setup_scan(request: ScanRequest, action: str = "scan") -> ScanParameters:
    """Порт gt68xx_generic_setup_scan для модели mustek_a3usb_model."""
    m = MODEL
    xdpi, ydpi = request.xdpi, request.ydpi
    color, depth = request.color, request.depth
    base_xdpi = m["base_xdpi"]
    base_ydpi = m["base_ydpi"]
    if xdpi > base_xdpi:
        base_xdpi = m["optical_xdpi"]

    if action == "calibrate_one_line":
        x0 = request.x0
        y0 = m["y_offset_calib"]
        ys = 1.0 * 25.4 / ydpi
        xs = request.xs
        depth = 8
        backtrack = False
    elif action == "calibrate":
        x0 = request.x0 + m["x_offset"]
        y0 = m["y_offset_calib"] if request.mbs else 0.0
        ys = m["calibration_height"]
        xs = request.xs
        backtrack = False
    elif action == "scan":
        x_offset = m["x_offset"]
        if request.mbs:
            y_offset = m["y_offset"]
        else:
            y_offset = m["y_offset"] - m["y_offset_calib"] - m["calibration_height"]
            if request.y0 + y_offset < 0:
                y_offset = m["y_offset"]
                request.mbs = True
        x0 = request.x0 + x_offset
        y0 = request.y0 + y_offset
        if y0 < 0:
            y0 = 0.0
        ys = request.ys
        xs = request.xs
        backtrack = request.backtrack
    else:
        raise ValueError(action)

    pixel_x0 = _mm_to_px(x0, xdpi)
    pixel_y0 = _mm_to_px(y0, ydpi)
    pixel_ys = _mm_to_px(ys, ydpi)
    pixel_xs = _mm_to_px(xs, xdpi)

    color_mode_code = 0x80
    if color:
        color_mode_code |= 1 << 2
    else:
        color_mode_code |= 0x02  # gray mode color: green
    if depth > 12:
        color_mode_code |= 1 << 5
    elif depth > 8:
        color_mode_code &= 0x7F
        color_mode_code |= 1 << 4

    overscan_lines = 0
    ld_r = ld_g = ld_b = ld_double = 0
    if action == "scan" and color:
        ld_r = m["ld_shift_r"] * ydpi // m["optical_ydpi"]
        ld_g = m["ld_shift_g"] * ydpi // m["optical_ydpi"]
        ld_b = m["ld_shift_b"] * ydpi // m["optical_ydpi"]
        max_ld = max(m["ld_shift_r"], m["ld_shift_g"], m["ld_shift_b"])
        overscan_lines = max_ld * ydpi // m["optical_ydpi"]
        ld_double = 0

    abs_x0 = pixel_x0 * base_xdpi // xdpi
    abs_y0 = pixel_y0 * base_ydpi // ydpi
    double_column = abs_x0 & 1

    pixel_align = 32
    while (depth * pixel_align) % (64 * 8) != 0:
        pixel_align *= 2

    if pixel_xs % pixel_align == 0:
        scan_xs = pixel_xs
    else:
        scan_xs = (pixel_xs // pixel_align + 1) * pixel_align
    scan_ys = pixel_ys + overscan_lines

    abs_xs = scan_xs * base_xdpi // xdpi
    if action == "calibrate_one_line":
        abs_ys = 2
    else:
        abs_ys = scan_ys * base_ydpi // ydpi

    if m["flags"] & (1 << 11):  # ALWAYS_LINEMODE (нет у этой модели)
        line_mode = True
    else:
        max_bpl = int(xdpi * 3 * depth * (m["x_size"] - m["x_offset"]) / 25.4 / 8)
        line_mode = (not color) or max_bpl > m["max_pixel_mode"]

    bits_per_line = depth * scan_xs
    if color and not line_mode:
        bits_per_line *= 3
    if bits_per_line % 8:
        raise ScannerError("Невыровненная строка сканирования")
    scan_bpl = bits_per_line // 8

    if color and line_mode:
        scan_ys *= 3

    if not request.calculate:
        if scan_bpl > 16 * 1024:
            raise ScannerError(f"Строка сканирования слишком большая: {scan_bpl}")
        motor_mode_1 = ((0 if request.mbs else 1) << 1)
        motor_mode_1 |= (0 if request.mds else 1) << 2
        motor_mode_1 |= (0 if request.mas else 1)
        motor_mode_1 |= (1 if backtrack else 0) << 3
        motor_mode_2 = (0 if request.lamp else 1)
        motor_mode_2 |= (0 if line_mode else 1) << 2
        if action != "scan":
            motor_mode_2 |= 1 << 3
        req = bytearray(64)
        req[0x00] = 0x20
        req[0x01] = 0x01
        struct.pack_into("<HHHH", req, 0x02, abs_y0 & 0xFFFF, abs_ys & 0xFFFF,
                         abs_x0 & 0xFFFF, abs_xs & 0xFFFF)
        req[0x0A] = color_mode_code
        req[0x0B] = 0x20  # is_cis + CIS_LAMP
        struct.pack_into("<H", req, 0x0C, xdpi & 0xFFFF)
        req[0x0E] = 0x12
        struct.pack_into("<HH", req, 0x10, scan_bpl & 0xFFFF, scan_ys & 0xFFFF)
        req[0x14] = motor_mode_1
        req[0x15] = motor_mode_2
        struct.pack_into("<H", req, 0x16, ydpi & 0xFFFF)
        req[0x18] = request.backtrack_lines if backtrack else 0
        request._setup_packet = bytes(req)  # type: ignore[attr-defined]
        request._setup_values = {  # type: ignore[attr-defined]
            "abs_x0": abs_x0, "abs_y0": abs_y0, "abs_xs": abs_xs, "abs_ys": abs_ys,
            "color_mode_code": color_mode_code, "line_mode": line_mode,
            "motor_mode_1": motor_mode_1, "motor_mode_2": motor_mode_2,
        }

    return ScanParameters(
        xdpi=xdpi, ydpi=ydpi, depth=depth, color=color,
        pixel_xs=pixel_xs, pixel_ys=pixel_ys, scan_xs=scan_xs,
        scan_ys=scan_ys, scan_bpl=scan_bpl, line_mode=line_mode,
        overscan_lines=overscan_lines, ld_shift_r=ld_r, ld_shift_g=ld_g,
        ld_shift_b=ld_b, ld_shift_double=ld_double,
        double_column=double_column, pixel_x0=pixel_x0,
    )


class UsbScanDevice:
    r"""Доступ к сканеру через \\.\Usbscan0 (usbscan.sys)."""

    def __init__(self, device_name: str = r"\\.\Usbscan0"):
        self.device_name = device_name
        self.handle = None
        self._data_ready_seen = False

    # ---- открытие / закрытие ----
    def open(self) -> "UsbScanDevice":
        h = _k32.CreateFileW(self.device_name, GENERIC_READ | GENERIC_WRITE, 3,
                             None, OPEN_EXISTING, 0, None)
        if h in (0, None, INVALID_HANDLE_VALUE):
            err, msg = _win_error()
            raise ScannerError(f"Не удалось открыть {self.device_name}: {msg} (код {err}). "
                               "Проверьте, что сканер подключён и драйвер usbscan активен.")
        self.handle = h
        # На Windows 7 IOCTL_SET_TIMEOUT в usbscan.sys приводит к тому, что
        # следующий ReadFile сразу возвращает ERROR_OPERATION_ABORTED (995).
        # Без этой настройки драйвер использует штатный таймаут 120 с, и
        # сканирование работает. На Windows 10/11 оставляем короткий таймаут.
        try:
            if sys.getwindowsversion().major >= 10:
                self.set_timeout(30000, 30000, 1000)
        except ScannerError:
            pass
        return self

    def close(self) -> None:
        if self.handle:
            _k32.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()

    # ---- базовые IOCTL ----
    def _ioctl(self, code: int, inbuf: bytes | None = None, outsize: int = 0) -> bytes:
        if self.handle is None:
            raise ScannerError("Устройство не открыто")
        inbuf_c = ctypes.create_string_buffer(inbuf) if inbuf else None
        out_c = ctypes.create_string_buffer(outsize) if outsize else None
        returned = wintypes.DWORD(0)
        ok = _k32.DeviceIoControl(
            self.handle, code,
            inbuf_c, len(inbuf) if inbuf else 0,
            out_c, outsize, ctypes.byref(returned), None,
        )
        if not ok:
            err, msg = _win_error()
            raise ScannerError(f"DeviceIoControl 0x{code:08X}: {msg} (код {err})")
        return out_c.raw[:returned.value] if out_c else b""

    def get_version(self) -> tuple[int, int, int]:
        return struct.unpack("<3I", self._ioctl(IOCTL_GET_VERSION, outsize=12))

    def get_device_descriptor(self) -> dict:
        vid, pid, bcd, lang = struct.unpack("<4H", self._ioctl(IOCTL_GET_DEVICE_DESCRIPTOR, outsize=8))
        return {"vendor": vid, "product": pid, "bcd": bcd, "language": lang}

    def get_pipe_configuration(self) -> list[dict]:
        raw = self._ioctl(IOCTL_GET_PIPE_CONFIGURATION, outsize=68)
        count = struct.unpack_from("<I", raw)[0]
        pipes = []
        for i in range(min(count, 8)):
            mps, addr, interval, ptype = struct.unpack_from("<HBBi", raw, 4 + i * 8)
            pipes.append({"max_packet": mps, "address": addr, "interval": interval, "type": ptype})
        return pipes

    def set_timeout(self, read_ms: int, write_ms: int, event_ms: int = 1000) -> None:
        self._ioctl(IOCTL_SET_TIMEOUT, struct.pack("<3I", read_ms, write_ms, event_ms))

    def vendor_request(self, wvalue: int, windex: int, data: bytes | None = None,
                       length: int = 0) -> bytes:
        """Управляющий vendor-запрос (IOCTL_SEND_USB_REQUEST).

        data is None -> чтение length байт; data is bytes -> запись.
        """
        if self.handle is None:
            raise ScannerError("Устройство не открыто")
        if data is None:
            buf = ctypes.create_string_buffer(max(length, 1))
            direction = 1
            outlen = length
        else:
            buf = ctypes.create_string_buffer(data, max(len(data), 1))
            direction = 0
            outlen = len(data)
        st = IO_BLOCK_EX(wvalue & 0xFFFF, outlen, ctypes.addressof(buf), windex & 0xFFFF,
                         0x01, 0x40, direction)
        returned = wintypes.DWORD(0)
        ok = _k32.DeviceIoControl(
            self.handle, IOCTL_SEND_USB_REQUEST,
            ctypes.byref(st), ctypes.sizeof(st),
            buf if outlen else None, outlen,
            ctypes.byref(returned), None,
        )
        if not ok:
            err, msg = _win_error()
            raise ScannerError(f"USB-запрос wValue=0x{wvalue:04X} wIndex=0x{windex:04X}: "
                               f"{msg} (код {err})")
        if data is None:
            # иногда драйвер возвращает меньше, чем просили; дополняем нулями
            got = buf.raw[:length]
            if returned.value < length:
                got = got[:returned.value] + b"\0" * (length - returned.value)
            return got
        return b""

    # ---- команды GT6816 ----
    def normal_request(self, payload: bytes) -> bytes:
        cmd = (payload + b"\0" * 64)[:64]
        self.vendor_request(0x2010, 0x3F40, cmd)
        return self.vendor_request(0x2011, 0x3F00, None, 64)

    def small_request(self, payload: bytes) -> bytes:
        cmd = (payload + b"\0" * 8)[:8] * 8
        self.vendor_request(0x2012, 0x3F40, cmd)
        return self.vendor_request(0x2013, 0x3F00, None, 8)

    @staticmethod
    def _check_result(response: bytes, command: int, what: str) -> None:
        if not response or response[0] != 0:
            raise ScannerError(f"{what}: сканер вернул ошибку {response[:12].hex() if response else 'пусто'}")

    def memory_write(self, addr: int, data: bytes) -> None:
        self.vendor_request(0x200B, addr, data)

    def memory_read(self, addr: int, size: int) -> bytes:
        return self.vendor_request(0x200C, addr, None, size)

    def check_firmware_loaded(self) -> bool:
        try:
            r = self.small_request(bytes([0x70, 0x01]))
        except ScannerError:
            return False
        return len(r) >= 3 and r[0] == 0 and r[1] == 0x70 and r[2] == 0xFF

    def download_firmware(self, firmware: bytes) -> None:
        size = len(firmware)
        print(f"Загрузка прошивки: {size} байт ...", flush=True)
        for addr in range(0, size, 64):
            block = (firmware[addr:addr + 64] + b"\0" * 64)[:64]
            self.memory_write(addr, block)
            check = self.memory_read(addr, 64)
            if check != block:
                raise ScannerError(f"Прошивка не прошла проверку в блоке 0x{addr:X}")
        boot = bytearray(64)
        boot[0] = 0x69
        boot[1] = 0x01
        boot[2] = size & 0xFF
        boot[3] = (size >> 8) & 0xFF
        self.normal_request(bytes(boot))
        time.sleep(0.5)

    def get_id(self) -> dict:
        r = self.normal_request(bytes([0x2E, 0x01]))
        self._check_result(r, 0x2E, "get_id")
        return {
            "word_a": struct.unpack_from("<H", r, 2)[0],
            "word_b": struct.unpack_from("<H", r, 4)[0],
            "did": struct.unpack_from("<I", r, 6)[0],
            "fid": struct.unpack_from("<H", r, 10)[0],
            "raw": r[:16].hex(),
        }

    def get_power_status(self) -> bool:
        r = self.normal_request(bytes([0x3F, 0x01]))
        return (len(r) >= 3 and r[0] == 0 and r[1] == 0x3F and r[2] == 0x01)

    def lamp_control(self, flatbed: bool, transparency: bool = False) -> None:
        cmd = bytearray(64)
        cmd[0] = 0x25
        cmd[1] = 0x01
        cmd[2] = (1 if flatbed else 0) | (2 if transparency else 0)
        self.normal_request(bytes(cmd))

    def is_moving(self) -> bool:
        r = self.normal_request(bytes([0x17, 0x01]))
        if len(r) < 4 or r[0] != 0 or r[1] != 0x17:
            raise ScannerError(f"is_moving: неожиданный ответ {r[:8].hex()}")
        return not (r[2] == 0 and r[3] in (0, 2))

    def wait_for_positioning(self, timeout: float = 120.0) -> None:
        time.sleep(0.1)
        deadline = time.monotonic() + timeout
        errors = 0
        while True:
            try:
                moving = self.is_moving()
                errors = 0
            except ScannerError:
                errors += 1
                if errors > 10:
                    raise
                moving = True
            if not moving:
                return
            if time.monotonic() > deadline:
                raise ScannerError("Каретка не остановилась за отведённое время")
            time.sleep(0.1)

    def carriage_home(self) -> None:
        self.normal_request(bytes([0x24, 0x01]))

    def stop_scan(self) -> None:
        self.small_request(bytes([0x41, 0x01]))

    def set_afe(self, values: tuple[int, ...] | list[int]) -> None:
        def fix_offset(o):
            return max(0, min(63, o))

        def fix_gain(g):
            if g < 0:
                return 0
            if g > 31:
                g += 12
            return g & 0xFF

        cmd = bytearray(64)
        cmd[0] = 0x22
        cmd[1] = 0x01
        cmd[2] = fix_offset(values[0])
        cmd[3] = fix_gain(values[1])
        cmd[4] = fix_offset(values[2])
        cmd[5] = fix_gain(values[3])
        cmd[6] = fix_offset(values[4])
        cmd[7] = fix_gain(values[5])
        self._check_result(self.normal_request(bytes(cmd)), 0x22, "set_afe")

    def set_exposure(self, values: tuple[int, ...] | list[int]) -> None:
        cmd = bytearray(64)
        cmd[0] = 0x76
        cmd[1] = 0x01
        cmd[2] = cmd[6] = cmd[10] = 0x04
        for i, value in enumerate(values):
            struct.pack_into("<H", cmd, 4 + i * 4, value & 0xFFFF)
        self._check_result(self.normal_request(bytes(cmd)), 0x76, "set_exposure")

    def start_scan(self) -> None:
        r = self.normal_request(bytes([0x43, 0x01]))
        self._check_result(r, 0x43, "start_scan")

    def is_data_ready(self) -> bool:
        r = self.normal_request(bytes([0x35, 0x01]))
        return bool(r and r[0] == 0)

    def setup_scan(self, request: ScanRequest, action: str = "scan") -> ScanParameters:
        params = compute_setup_scan(request, action)
        if not request.calculate:
            packet = request._setup_packet  # type: ignore[attr-defined]
            r = self.normal_request(packet)
            self._check_result(r, 0x20, "setup_scan")
        return params

    # ---- чтение изображения ----
    def read_exact(self, size: int) -> bytes:
        if self.handle is None:
            raise ScannerError("Устройство не открыто")
        out = bytearray()
        while len(out) < size:
            remaining = size - len(out)
            buf = ctypes.create_string_buffer(min(remaining, 1024 * 1024))
            got = wintypes.DWORD(0)
            ok = _k32.ReadFile(self.handle, buf, len(buf), ctypes.byref(got), None)
            if not ok:
                err, msg = _win_error()
                raise ScannerError(f"ReadFile: получено {len(out)} из {size}: {msg} (код {err})")
            if got.value == 0:
                raise ScannerError(f"ReadFile: сканер не прислал данные ({len(out)} из {size})")
            out += buf.raw[:got.value]
        return bytes(out)

    def abort_read(self) -> None:
        """Попытка разбудить/сбросить зависшее чтение (закрывает и открывает драйвер)."""
        try:
            self.close()
        finally:
            time.sleep(0.2)
            self.open()


def load_firmware(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()
