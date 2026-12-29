"""Windows native stable-file read; no lossy comparison across Python stat APIs."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path

# FILE_BASIC_INFO, FILE_STANDARD_INFO, FILE_ID_INFO per Win32 API.
class Basic(c.Structure):
    _fields_ = [("creation", c.c_int64), ("access", c.c_int64),
                ("write", c.c_int64), ("change", c.c_int64),
                ("attributes", w.DWORD)]


class Standard(c.Structure):
    _fields_ = [("allocation", c.c_int64), ("size", c.c_int64),
                ("links", w.DWORD), ("delete_pending", c.c_ubyte),
                ("directory", c.c_ubyte)]


class Identity(c.Structure):
    _fields_ = [("volume", c.c_uint64), ("identifier", c.c_ubyte * 16)]


def stable_bytes(path: Path, limit: int) -> bytes:
    # Delayed import avoids a cyclic import during initialization.
    from .core import require
    # Reject UNC/device namespaces, network shares and alternate data streams.
    # The caller supplies a local ordinary path; no raw names in diagnostics.
    path = path.absolute()
    require(len(path.drive) == 2 and path.drive[1] == ":" and
            path.drive[0].isascii() and path.drive[0].isalpha() and
            all(":" not in part for part in path.parts[1:]), "not-regular-file")
    k = c.WinDLL("kernel32", use_last_error=True)
    create = k.CreateFileW
    create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    create.restype = w.HANDLE
    close = k.CloseHandle
    close.argtypes, close.restype = [w.HANDLE], w.BOOL
    info = k.GetFileInformationByHandleEx
    info.argtypes, info.restype = [w.HANDLE, c.c_int, w.LPVOID, w.DWORD], w.BOOL
    file_type = k.GetFileType
    file_type.argtypes, file_type.restype = [w.HANDLE], w.DWORD
    read = k.ReadFile
    read.argtypes, read.restype = [w.HANDLE, w.LPVOID, w.DWORD, c.POINTER(w.DWORD), w.LPVOID], w.BOOL
    drive_type = k.GetDriveTypeW
    drive_type.argtypes, drive_type.restype = [w.LPCWSTR], w.UINT
    require(drive_type(path.anchor) in (2, 3, 5, 6), "not-regular-file")

    @contextmanager
    def opened():
        # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING,
        # FILE_FLAG_OPEN_REPARSE_POINT (never resolve the final leaf).
        # No sharing for writing/deletion during the read.
        handle = create(os.fspath(path), 0x80000000, 1, None, 3, 0x00200000, None)
        require(handle not in (None, c.c_void_p(-1).value), "unreadable-windows-file")
        try:
            yield handle
        finally:
            close(handle)

    def query(handle):
        require(file_type(handle) == 1, "not-regular-file")  # FILE_TYPE_DISK
        basic, standard, identity = Basic(), Standard(), Identity()
        # Inspect attributes before any attempt to read data or query ID.
        require(info(handle, 0, c.byref(basic), c.sizeof(basic)),
                "windows-file-metadata-unavailable")
        require(not (basic.attributes & (0x10 | 0x400 | 0x40)),
                "not-regular-file")  # DIRECTORY, REPARSE_POINT, DEVICE
        require(info(handle, 1, c.byref(standard), c.sizeof(standard)),
                "windows-file-metadata-unavailable")
        require(not standard.directory and not standard.delete_pending, "not-regular-file")
        # Do not fall back to legacy 64-bit identity on filesystems with
        # 128-bit file identifiers.
        require(info(handle, 18, c.byref(identity), c.sizeof(identity)),
                "windows-file-metadata-unavailable")
        require(standard.links == 1, "hardlinked-file")
        require(0 <= standard.size <= limit, "input-size-limit")
        # Last access naturally changes from reading; creation, last write
        # and change time do not, and include native file identity.
        require(any(identity.identifier), "windows-file-metadata-unavailable")
        return (identity.volume, bytes(identity.identifier), basic.creation,
                basic.write, basic.change, basic.attributes, standard.links, standard.size)

    with opened() as handle:
        first = query(handle)
        contents, size = [], 0
        buf = c.create_string_buffer(65536)
        while True:
            amount = w.DWORD()
            want = min(len(buf), limit + 1 - size)
            require(read(handle, buf, want, c.byref(amount), None), "unreadable-windows-file")
            if amount.value == 0:
                break
            size += amount.value
            require(size <= limit, "input-size-limit")
            contents.append(buf.raw[:amount.value])
        # Reopen by path while the original handle is still held and compare
        # native metadata. A renamed parent/path alias may still interfere.
        with opened() as current:
            require(size == first[-1] and first == query(handle) == query(current), "input-changed")
        return b"".join(contents)
