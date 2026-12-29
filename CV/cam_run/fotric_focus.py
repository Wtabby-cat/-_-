"""Single-shot autofocus for the Ethernet+ station using AnalyzIR Venus 6."""

import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

from camera_discovery import DEVICE, FOTRIC_ADDRESS, FOTRIC_SERVICE, request


# AnalyzIR 6.1.19.610 ships a 32-bit .NET Framework assembly. Keep it out
# of the 64-bit Qt process. Pass no user-entered text to the command line.
_FOCUS = r"""
$ErrorActionPreference = 'Stop'
$sdk = [Reflection.Assembly]::LoadFrom((Join-Path ([Environment]::CurrentDirectory) 'OWB.NetSDK.dll'))
$camera = [OWB.NetSDK.ConnectionData]::new()
$camera.IP = $env:FOTRIC_FOCUS_IP
$camera.Port = [uint16]$env:FOTRIC_FOCUS_PORT
$camera.Username = ''
$camera.Password = ''
[OWB.NetSDK.OWBNetSDK]::PostPeriPTZAF($camera)
"""


def is_station(url):
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    return parts.scheme == "rtsp" and parts.hostname == str(FOTRIC_ADDRESS)


def sdk_directory():
    if os.name == "nt":
        import winreg
        key = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
               r"\{19993DA0-6B6A-47FE-97E8-00259A6E2169}_is1")
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as app:
                    root = Path(winreg.QueryValueEx(app, "InstallLocation")[0])
                    if root.is_absolute() and (root / "OWB.NetSDK.dll").is_file():
                        return root
            except OSError:
                continue
    raise ValueError("未找到 AnalyzIR Venus 的 OWB.NetSDK.dll，请检查安装位置")


def _sdk_autofocus(root, ip, port):
    powershell = Path(os.environ["SystemRoot"]) / "SysWOW64/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _FOCUS],
            cwd=root, env=dict(os.environ, FOTRIC_FOCUS_IP=str(ip), FOTRIC_FOCUS_PORT=str(port)),
            capture_output=True, timeout=7, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("自动对焦请求超时，结果未知，未重试") from exc
    except OSError as exc:
        raise ValueError("无法启动 32 位调焦组件，请检查 Windows PowerShell") from exc
    if result.returncode:
        raise ValueError("厂商调焦组件调用失败，请检查 AnalyzIR Venus 安装")
    try:
        return int(result.stdout.strip())
    except ValueError as exc:
        raise ValueError("厂商调焦组件未返回有效状态") from exc


def autofocus(url, cancelled):
    """Make one request. Acknowledgement does not certify optical sharpness."""
    if not is_station(url):
        raise ValueError("仅支持当前机位的 FOTRIC 实时热像")
    root = sdk_directory()
    info = request(FOTRIC_SERVICE, DEVICE, "GetDeviceInformation", timeout=1.5)
    if info.findtext(f".//{{{DEVICE}}}Manufacturer", "").strip().casefold() != "fotric":
        raise ValueError("未确认目标相机为 FOTRIC，已取消调焦")
    if cancelled.is_set():
        raise ValueError("已取消调焦")
    status = _sdk_autofocus(root, FOTRIC_ADDRESS, 10080)
    if status in (401, 403):
        raise ValueError("相机拒绝调焦，请在 AnalyzIR 检查设备授权")
    if status not in (200, 202, 204):
        raise ValueError(f"未确认相机受理调焦，厂商接口返回 {status}")
    return status
