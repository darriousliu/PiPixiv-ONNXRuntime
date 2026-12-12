"""通过导出的稳定 C API 确认当前桌面运行库可加载且版本准确。"""

import ctypes
import sys


class OrtApiBase(ctypes.Structure):
    _fields_ = [
        ("GetApi", ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_uint32)),
        ("GetVersionString", ctypes.CFUNCTYPE(ctypes.c_char_p)),
    ]


runtime = ctypes.CDLL(sys.argv[1])
runtime.OrtGetApiBase.restype = ctypes.POINTER(OrtApiBase)
api = runtime.OrtGetApiBase().contents
version = api.GetVersionString().decode("ascii")
if version != sys.argv[2] or not api.GetApi(int(version.split(".")[1])):
    raise RuntimeError(f"ORT 版本或 API 不匹配：{version}")
print("ORT API", version)
