"""Cifra dados com a conta do Windows (DPAPI): só o mesmo usuário, no mesmo PC, consegue abrir."""
import ctypes
from ctypes import wintypes

crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
NO_UI = 1


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


for _f in (crypt32.CryptProtectData, crypt32.CryptUnprotectData):
    _f.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                   wintypes.DWORD, ctypes.POINTER(Blob)]
    _f.restype = wintypes.BOOL
kernel32.LocalFree.argtypes = [ctypes.c_void_p]


def _call(function, data):
    buffer = ctypes.create_string_buffer(data, len(data))
    source, target = Blob(len(data), ctypes.addressof(buffer)), Blob()
    if not function(ctypes.byref(source), None, None, None, None, NO_UI, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel32.LocalFree(target.data)


def protect(data):
    return _call(crypt32.CryptProtectData, data)


def unprotect(data):
    return _call(crypt32.CryptUnprotectData, data)
