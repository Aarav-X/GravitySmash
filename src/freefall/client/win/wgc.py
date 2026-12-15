"""Per-window capture with Windows.Graphics.Capture, through ctypes.

One capture item per window handle. Its frames hold that window's own pixels
as the compositor renders them, whatever covers the window on screen: no
other window, and never the desktop, can end up in one. Windows draws a
border around a captured window, so the user sees what is being watched.

ctypes only, so no new dependency: WinRT activation through combase, a D3D11
device, and vtable calls by slot number. The slots follow the Windows SDK
headers (`windows.graphics.capture.h`, `d3d11.h`); the first six of every
WinRT interface are IUnknown and IInspectable.
"""
from __future__ import annotations

import ctypes
import time
import uuid
from ctypes import POINTER, Structure, byref, c_int32, c_long, c_uint, c_uint32, c_void_p, wintypes

from PIL import Image


class CaptureError(OSError):
    pass


class GUID(Structure):
    _fields_ = [("d1", c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]


def _iid(text: str) -> GUID:
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


IID_IDXGIDevice = _iid("54ec77fa-1377-44e6-8c32-88fd5f44c84c")
IID_ID3D11Texture2D = _iid("6f15aaf2-d208-4e89-9ab4-489535d34f9c")
IID_ID3D11Multithread = _iid("9b7e4e00-342c-4106-a19f-4f2704f689f0")
IID_IDirect3DDevice = _iid("a37624ab-8d5f-4650-9d3e-9eae3d9bc670")
IID_IDirect3DDxgiInterfaceAccess = _iid("a9b3d012-3df2-4ee3-b8d1-8695f457d3c1")
IID_IGraphicsCaptureItemInterop = _iid("3628e81b-3cac-4c60-b7f4-23ce0e0c3356")
IID_IGraphicsCaptureItem = _iid("79c3f95b-31f7-4ec2-a464-632ef5d30760")
IID_IDirect3D11CaptureFramePoolStatics2 = _iid("589b103f-6bbc-5df5-a991-02e28b3b66d5")
IID_IClosable = _iid("30d5a829-7fa4-4026-83bb-d75bae4ea99e")

BGRA8 = 87  # DirectXPixelFormat.B8G8R8A8UIntNormalized, also DXGI_FORMAT_B8G8R8A8_UNORM
D3D11_SDK_VERSION = 7
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE_WARP = 1, 5
D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ, D3D11_MAP_READ = 3, 0x20000, 1
MAX_EDGE = 16384  # a capture item claiming more than this is not a window we read


class SizeInt32(Structure):
    _fields_ = [("width", c_int32), ("height", c_int32)]


class TEXTURE2D_DESC(Structure):
    _fields_ = [(n, c_uint) for n in ("Width", "Height", "MipLevels", "ArraySize", "Format", "SampleCount", "SampleQuality",
                                      "Usage", "BindFlags", "CPUAccessFlags", "MiscFlags")]


class MAPPED_SUBRESOURCE(Structure):
    _fields_ = [("pData", c_void_p), ("RowPitch", c_uint), ("DepthPitch", c_uint)]


def _call(obj, slot: int, name: str, *args, argtypes=(), restype=c_long):
    """Call method `slot` of a COM object; raise on a failed HRESULT."""
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
    out = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtable[slot])(obj, *args)
    if restype is c_long and out < 0:
        raise CaptureError(f"{name} failed (0x{out & 0xFFFFFFFF:08X})")
    return out


def _release(obj) -> None:
    if obj:
        _call(obj, 2, "Release", restype=c_uint32)


def _query(obj, iid: GUID, name: str) -> c_void_p:
    out = c_void_p()
    _call(obj, 0, f"QueryInterface({name})", byref(iid), byref(out), argtypes=(POINTER(GUID), POINTER(c_void_p)))
    return out


def _close(obj) -> None:
    """IClosable.Close, then Release: ends a capture at once (and its border)."""
    if not obj:
        return
    try:
        closable = _query(obj, IID_IClosable, "IClosable")
        try:
            _call(closable, 6, "Close")
        finally:
            _release(closable)
    except CaptureError:
        pass
    _release(obj)


class Device:
    """A D3D11 device and the two WinRT factories, shared by every window capture."""

    def __init__(self) -> None:
        combase, d3d11 = ctypes.WinDLL("combase"), ctypes.WinDLL("d3d11")
        combase.RoInitialize.argtypes, combase.RoInitialize.restype = [c_uint], c_long
        combase.RoInitialize(1)  # multithreaded; "already initialized" answers are fine
        d3d11.D3D11CreateDevice.restype = c_long
        d3d11.D3D11CreateDevice.argtypes = [c_void_p, c_uint, c_void_p, c_uint, c_void_p, c_uint, c_uint,
                                            POINTER(c_void_p), c_void_p, POINTER(c_void_p)]
        self.device, self.context = c_void_p(), c_void_p()
        for driver in (D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE_WARP):  # WARP: no GPU (VMs, some remote sessions)
            hr = d3d11.D3D11CreateDevice(None, driver, None, D3D11_CREATE_DEVICE_BGRA_SUPPORT, None, 0, D3D11_SDK_VERSION,
                                         byref(self.device), None, byref(self.context))
            if hr >= 0:
                break
        else:
            raise CaptureError(f"cannot create a Direct3D 11 device (0x{hr & 0xFFFFFFFF:08X})")
        try:
            # The capture session uses this device from its own threads.
            lock = _query(self.context, IID_ID3D11Multithread, "ID3D11Multithread")
            _call(lock, 5, "SetMultithreadProtected", True, argtypes=(wintypes.BOOL,), restype=wintypes.BOOL)
            _release(lock)
        except CaptureError:
            pass
        dxgi = _query(self.device, IID_IDXGIDevice, "IDXGIDevice")
        inspectable = c_void_p()
        d3d11.CreateDirect3D11DeviceFromDXGIDevice.restype = c_long
        d3d11.CreateDirect3D11DeviceFromDXGIDevice.argtypes = [c_void_p, POINTER(c_void_p)]
        hr = d3d11.CreateDirect3D11DeviceFromDXGIDevice(dxgi, byref(inspectable))
        _release(dxgi)
        if hr < 0:
            raise CaptureError(f"CreateDirect3D11DeviceFromDXGIDevice failed (0x{hr & 0xFFFFFFFF:08X})")
        self.winrt = _query(inspectable, IID_IDirect3DDevice, "IDirect3DDevice")
        _release(inspectable)
        self.items = self._factory(combase, "Windows.Graphics.Capture.GraphicsCaptureItem", IID_IGraphicsCaptureItemInterop)
        self.pools = self._factory(combase, "Windows.Graphics.Capture.Direct3D11CaptureFramePool", IID_IDirect3D11CaptureFramePoolStatics2)

    @staticmethod
    def _factory(combase, class_name: str, iid: GUID) -> c_void_p:
        combase.WindowsCreateString.argtypes, combase.WindowsCreateString.restype = [ctypes.c_wchar_p, c_uint32, POINTER(c_void_p)], c_long
        combase.WindowsDeleteString.argtypes, combase.WindowsDeleteString.restype = [c_void_p], c_long
        combase.RoGetActivationFactory.argtypes, combase.RoGetActivationFactory.restype = [c_void_p, POINTER(GUID), POINTER(c_void_p)], c_long
        name, out = c_void_p(), c_void_p()
        combase.WindowsCreateString(class_name, len(class_name), byref(name))
        try:
            hr = combase.RoGetActivationFactory(name, byref(iid), byref(out))
        finally:
            combase.WindowsDeleteString(name)
        if hr < 0:
            raise CaptureError(f"{class_name} is not available on this Windows (0x{hr & 0xFFFFFFFF:08X}); "
                               "window capture needs Windows 10 version 1903 or later")
        return out

    def close(self) -> None:
        for obj in (self.pools, self.items, self.winrt, self.context, self.device):
            _release(obj)
        self.pools = self.items = self.winrt = self.context = self.device = None


class WindowCapture:
    """A running capture of one window. `latest()` is its newest picture."""

    BUFFERS = 2
    RESTART_WAIT = 0.15  # seconds a restarted capture gets to deliver its first frame

    def __init__(self, device: Device, hwnd: int):
        self.device = device
        self.hwnd = hwnd
        self.item = self.pool = self.session = self.staging = None
        self.staging_size = (0, 0)
        self.size = SizeInt32()
        self.image: Image.Image | None = None
        self.pending = True  # no frame from the running capture yet
        self.restarted_for: tuple[int, int] | None = None
        self._start()

    def _start(self) -> None:
        device = self.device
        try:
            item = c_void_p()
            _call(device.items, 3, "CreateForWindow", self.hwnd, byref(IID_IGraphicsCaptureItem), byref(item),
                  argtypes=(wintypes.HWND, POINTER(GUID), POINTER(c_void_p)))
            self.item = item
            _call(item, 7, "get_Size", byref(self.size), argtypes=(POINTER(SizeInt32),))
            if not (0 < self.size.width <= MAX_EDGE and 0 < self.size.height <= MAX_EDGE):
                raise CaptureError("window has no size to capture")
            pool = c_void_p()
            _call(device.pools, 6, "CreateFreeThreaded", device.winrt, BGRA8, self.BUFFERS, self.size, byref(pool),
                  argtypes=(c_void_p, c_int32, c_int32, SizeInt32, POINTER(c_void_p)))
            self.pool = pool
            session = c_void_p()
            _call(pool, 10, "CreateCaptureSession", item, byref(session), argtypes=(c_void_p, POINTER(c_void_p)))
            self.session = session
            _call(session, 6, "StartCapture")
            self.pending = True
        except BaseException:
            self.close()
            raise

    def latest(self, wait: float = 0.0) -> Image.Image | None:
        """The window's newest frame as an RGB image (the last one again when
        nothing changed), or None before the first frame. `wait` (seconds)
        gives a capture that just started time to deliver that first frame."""
        deadline = time.monotonic() + wait
        while True:
            newest = None
            while True:  # drain the pool, keep the newest
                frame = c_void_p()
                _call(self.pool, 7, "TryGetNextFrame", byref(frame), argtypes=(POINTER(c_void_p),))
                if not frame:
                    break
                _release(newest)
                newest = frame
            if newest:
                try:
                    self.image, content, clipped = self._read(newest)
                finally:
                    _release(newest)
                self.pending = False
                if clipped and content != self.restarted_for:
                    # The window outgrew the buffers this capture started with, so its
                    # frames are cut off, and the next one only comes when the window
                    # redraws. Start over at the new size: a new capture always
                    # delivers a first frame. Once per size, so this cannot loop.
                    self.restarted_for = content
                    self._stop()
                    self._start()
                    deadline = max(deadline, time.monotonic() + self.RESTART_WAIT)
            if not self.pending or time.monotonic() >= deadline:
                return self.image
            time.sleep(0.005)

    def _read(self, frame) -> tuple[Image.Image, tuple[int, int], bool]:
        """A frame's picture, the window's size when it was taken, and whether
        the picture is cut off because the buffers are smaller than that."""
        dev, surface, access, texture = self.device, c_void_p(), None, c_void_p()
        _call(frame, 6, "get_Surface", byref(surface), argtypes=(POINTER(c_void_p),))
        try:
            access = _query(surface, IID_IDirect3DDxgiInterfaceAccess, "IDirect3DDxgiInterfaceAccess")
            _call(access, 3, "GetInterface", byref(IID_ID3D11Texture2D), byref(texture), argtypes=(POINTER(GUID), POINTER(c_void_p)))
            desc = TEXTURE2D_DESC()
            _call(texture, 10, "GetDesc", byref(desc), argtypes=(POINTER(TEXTURE2D_DESC),), restype=None)
            if (desc.Width, desc.Height) != self.staging_size:
                _release(self.staging)
                self.staging, self.staging_size = None, (0, 0)
                want = TEXTURE2D_DESC(desc.Width, desc.Height, 1, 1, BGRA8, 1, 0, D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0)
                staging = c_void_p()
                _call(dev.device, 5, "CreateTexture2D", byref(want), None, byref(staging),
                      argtypes=(POINTER(TEXTURE2D_DESC), c_void_p, POINTER(c_void_p)))
                self.staging, self.staging_size = staging, (desc.Width, desc.Height)
            _call(dev.context, 47, "CopyResource", self.staging, texture, argtypes=(c_void_p, c_void_p), restype=None)
            mapped = MAPPED_SUBRESOURCE()
            _call(dev.context, 14, "Map", self.staging, 0, D3D11_MAP_READ, 0, byref(mapped),
                  argtypes=(c_void_p, c_uint, c_uint, c_uint, POINTER(MAPPED_SUBRESOURCE)))
            try:
                pixels = ctypes.string_at(mapped.pData, mapped.RowPitch * desc.Height)
            finally:
                _call(dev.context, 15, "Unmap", self.staging, 0, argtypes=(c_void_p, c_uint), restype=None)
            image = Image.frombuffer("RGB", (desc.Width, desc.Height), pixels, "raw", "BGRX", mapped.RowPitch, 1)
            # The window may have been resized since the buffers were sized.
            # Smaller: the picture is the content part. Larger: it is cut off.
            size = SizeInt32()
            _call(frame, 8, "get_ContentSize", byref(size), argtypes=(POINTER(SizeInt32),))
            content = (size.width, size.height)
            if not (0 < size.width <= MAX_EDGE and 0 < size.height <= MAX_EDGE):
                return image, content, False
            clipped = size.width > desc.Width or size.height > desc.Height
            return image.crop((0, 0, min(size.width, desc.Width), min(size.height, desc.Height))), content, clipped
        finally:
            _release(texture)
            _release(access)
            _release(surface)

    def _stop(self) -> None:
        _close(self.session)
        _close(self.pool)
        _release(self.item)
        self.session = self.pool = self.item = None

    def close(self) -> None:
        self._stop()
        _release(self.staging)
        self.staging, self.staging_size = None, (0, 0)
