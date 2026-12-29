"""Discover ONVIF cameras on the local IPv4 links and choose a video stream."""

from base64 import b64encode
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from ipaddress import IPv4Address, IPv4Interface
import select
import socket
import subprocess
import sys
import time
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import uuid4
import xml.etree.ElementTree as XML
from xml.sax.saxutils import escape

from PyQt5 import QtCore as C, QtNetwork as N, QtWidgets as W


SOAP = "http://www.w3.org/2003/05/soap-envelope"
ADDRESSING = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
DISCOVERY = "http://schemas.xmlsoap.org/ws/2005/04/discovery"
DEVICE = "http://www.onvif.org/ver10/device/wsdl"
MEDIA = "http://www.onvif.org/ver10/media/wsdl"
SCHEMA = "http://www.onvif.org/ver10/schema"
MULTICAST = ("239.255.255.250", 3702)
FOTRIC_ADDRESS = IPv4Address("192.168.1.100")
DIRECT_ADDRESS = IPv4Interface("192.168.1.200/24")
FOTRIC_SERVICE = f"http://{FOTRIC_ADDRESS}:12080/onvif/device_service"


@dataclass(frozen=True)
class Camera:
    name: str
    ip: str
    service: str


def probe():
    return (f'<s:Envelope xmlns:s="{SOAP}" xmlns:a="{ADDRESSING}" xmlns:d="{DISCOVERY}">'
            f'<s:Header><a:MessageID>urn:uuid:{uuid4()}</a:MessageID>'
            '<a:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>'
            f'<a:Action>{DISCOVERY}/Probe</a:Action></s:Header>'
            '<s:Body><d:Probe/></s:Body></s:Envelope>').encode()


def endpoint(url, ip, schemes):
    address = urlsplit(url)
    if address.scheme not in schemes or not address.hostname:
        raise ValueError("设备返回的地址无效")
    # Use the responding interface even when the device advertises a different hostname.
    host = f"{ip}:{address.port}" if address.port else ip
    return urlunsplit((address.scheme, host, address.path, address.query, ""))


def probe_cameras(packet, ip):
    root = XML.fromstring(packet)
    for match in root.findall(f".//{{{DISCOVERY}}}ProbeMatch"):
        scopes = match.findtext(f"{{{DISCOVERY}}}Scopes", "").split()
        if not any(scope in ("onvif://www.onvif.org/type/video_encoder",
                             "onvif://www.onvif.org/type/NetworkVideoTransmitter") for scope in scopes):
            # An untyped WS-Discovery probe can also find non-camera devices.
            types = match.findtext(f"{{{DISCOVERY}}}Types", "").split()
            if not any(item.rsplit(":", 1)[-1] == "NetworkVideoTransmitter" for item in types):
                continue
        names = [unquote(scope.split("/name/", 1)[1]) for scope in scopes if "/name/" in scope]
        for url in match.findtext(f"{{{DISCOVERY}}}XAddrs", "").split():
            try:
                yield Camera(next((name for name in names if name), "ONVIF 相机"),
                             ip, endpoint(url, ip, ("http", "https")))
                break
            except ValueError:
                continue


def ipv4_links():
    for nic in N.QNetworkInterface.allInterfaces():
        flags = nic.flags()
        if not (flags & N.QNetworkInterface.IsUp and flags & N.QNetworkInterface.IsRunning):
            continue
        if flags & N.QNetworkInterface.IsLoopBack:
            continue
        addresses = tuple(IPv4Interface(f"{entry.ip().toString()}/{entry.prefixLength()}")
                          for entry in nic.addressEntries()
                          if entry.ip().protocol() == N.QAbstractSocket.IPv4Protocol and entry.prefixLength() > 0)
        yield nic, addresses


def direct_link_candidate():
    if sys.platform != "win32":
        return None
    links = list(ipv4_links())
    if any(FOTRIC_ADDRESS in address.network for _, addresses in links for address in addresses):
        return None
    candidates = [nic for nic, addresses in links if nic.type() == N.QNetworkInterface.Ethernet
                  and all(address.ip.is_link_local for address in addresses)]
    return candidates[0] if len(candidates) == 1 else None


def configure_direct_link(interface_index):
    index = int(interface_index)
    # Recheck the Windows adapter after elevation in case it was unplugged or
    # reconfigured while the dialog was open. Add an address, with no gateway.
    command = f"""
$ErrorActionPreference = 'Stop'
try {{
    $nic = Get-NetAdapter -InterfaceIndex {index} -ErrorAction SilentlyContinue
    if (!$nic -or !$nic.HardwareInterface -or $nic.Status -ne 'Up' -or $nic.MediaType -ne '802.3') {{ exit 11 }}
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex {index} -ErrorAction SilentlyContinue)
    if ($addresses.IPAddress -contains '{DIRECT_ADDRESS.ip}') {{ exit 0 }}
    if (($addresses | Where-Object IPAddress -NotLike '169.254.*') -or
        (Get-NetRoute -InterfaceIndex {index} -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue) -or
        (Get-NetRoute -DestinationPrefix '{DIRECT_ADDRESS.network}' -ErrorAction SilentlyContinue)) {{ exit 12 }}
    New-NetIPAddress -InterfaceIndex {index} -IPAddress '{DIRECT_ADDRESS.ip}' -PrefixLength {DIRECT_ADDRESS.network.prefixlen} | Out-Null
    exit 0
}} catch {{ exit 13 }}
"""
    encoded = b64encode(command.encode("utf-16-le")).decode("ascii")
    launcher = ("try { $p = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -Verb RunAs "
                "-WindowStyle Hidden -ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand',"
                f"'{encoded}' -Wait -PassThru; exit $p.ExitCode }} catch {{ exit 14 }}")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", launcher],
                            creationflags=subprocess.CREATE_NO_WINDOW).returncode
    if result:
        errors = {11: "直连网口已断开或发生变化，请重新搜索。",
                  12: "网口已有其他地址，或电脑已有 192.168.1 网段。请核对接线后重新搜索。",
                  14: "Windows 未授予管理员权限，直连网口尚未配置。"}
        raise ValueError(errors.get(result, "Windows 未能为直连网口添加 IPv4 地址。"))


def discover_cameras():
    addresses = {address for _, entries in ipv4_links() for address in entries}
    links = {str(address.ip) for address in addresses}

    sockets, cameras = [], {}
    try:
        for address in sorted(links):
            receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            try:
                receiver.bind((address, 0))
                receiver.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
                receiver.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                receiver.sendto(probe(), MULTICAST)
            except OSError:
                receiver.close()
            else:
                sockets.append(receiver)
        for duration in (0.35, 1.25):
            if not sockets:
                break
            deadline = time.monotonic() + duration
            while time.monotonic() < deadline:
                ready, _, _ = select.select(sockets, [], [], max(0, deadline - time.monotonic()))
                for receiver in ready:
                    try:
                        packet, peer = receiver.recvfrom(8192)
                        for camera in probe_cameras(packet, peer[0]):
                            cameras.setdefault(camera.ip, camera)
                    except (OSError, XML.ParseError, ValueError):
                        continue
            if duration == 0.35:
                for receiver in sockets:
                    try:
                        receiver.sendto(probe(), MULTICAST)
                    except OSError:
                        continue
    finally:
        for receiver in sockets:
            receiver.close()
    # A direct link can carry ONVIF/RTSP even when the discovery multicast
    # reply is blocked. Probe only the documented FOTRIC address and service.
    default_ip = str(FOTRIC_ADDRESS)
    if default_ip not in cameras and any(FOTRIC_ADDRESS in address.network for address in addresses):
        try:
            info = request(FOTRIC_SERVICE, DEVICE, "GetDeviceInformation", timeout=0.6)
            manufacturer = info.findtext(f".//{{{DEVICE}}}Manufacturer", "")
            model = info.findtext(f".//{{{DEVICE}}}Model", "")
            if "fotric" in f"{manufacturer} {model}".casefold() or model.upper() == "628C":
                cameras[default_ip] = Camera(model or manufacturer, default_ip, FOTRIC_SERVICE)
        except (OSError, ValueError, HTTPException, XML.ParseError):
            pass
    return sorted(cameras.values(), key=lambda camera: (camera.name.casefold(), socket.inet_aton(camera.ip)))


def request(url, namespace, action, body="", timeout=2):
    target = urlsplit(url)
    transport = HTTPSConnection if target.scheme == "https" else HTTPConnection
    connection = transport(target.hostname, target.port, timeout=timeout)
    xml = (f'<s:Envelope xmlns:s="{SOAP}" xmlns:v="{namespace}" xmlns:t="{SCHEMA}">'
           f'<s:Body><v:{action}>{body}</v:{action}></s:Body></s:Envelope>').encode()
    headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{namespace}/{action}"',
               "SOAPAction": f'"{namespace}/{action}"'}
    try:
        connection.request("POST", urlunsplit(("", "", target.path or "/", target.query, "")), xml, headers)
        response = connection.getresponse()
        if response.status in (401, 403):
            raise ValueError("相机需要登录，请手动输入带账号的 RTSP 地址")
        if response.status != 200:
            raise ValueError("相机暂未提供视频地址，可手动输入 RTSP")
        return XML.fromstring(response.read(65536))
    finally:
        connection.close()


def stream_url(camera):
    capabilities = request(camera.service, DEVICE, "GetCapabilities", "<v:Category>Media</v:Category>")
    media_url = capabilities.findtext(f".//{{{SCHEMA}}}Media/{{{SCHEMA}}}XAddr", "")
    if not media_url:
        raise ValueError("相机未公布媒体服务，可手动输入 RTSP")
    media_url = endpoint(media_url, camera.ip, ("http", "https"))
    profiles = request(media_url, MEDIA, "GetProfiles")
    profile = next((node.get("token") for node in profiles.findall(f".//{{{MEDIA}}}Profiles")
                    if node.get("token")), None)
    if profile is None:
        raise ValueError("相机未公布视频配置，可手动输入 RTSP")
    stream = ("<v:StreamSetup><t:Stream>RTP-Unicast</t:Stream><t:Transport>"
              "<t:Protocol>RTSP</t:Protocol></t:Transport></v:StreamSetup>"
              f"<v:ProfileToken>{escape(profile)}</v:ProfileToken>")
    reply = request(media_url, MEDIA, "GetStreamUri", stream)
    uri = reply.findtext(f".//{{{SCHEMA}}}Uri", "")
    return endpoint(uri, camera.ip, ("rtsp",))


class CameraTaskSignals(C.QObject):
    done = C.pyqtSignal(object, str)


class CameraTask(C.QRunnable):
    def __init__(self, operation):
        super().__init__()
        self.operation = operation
        self.signals = CameraTaskSignals()

    def run(self):
        try:
            result = self.operation()
        except ValueError as error:
            self.signals.done.emit(None, str(error))
        except (OSError, HTTPException, XML.ParseError):
            self.signals.done.emit(None, "相机响应超时或无法读取，可以重新搜索或手动输入 RTSP")
        else:
            self.signals.done.emit(result, "")


class CameraDialog(W.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("连接相机")
        self.setWindowFlag(C.Qt.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(395)
        self.url = None
        self.manual = False
        self.cameras = W.QComboBox()
        self.status = W.QLabel()
        self.status.setWordWrap(True)
        self.retry_search = C.QTimer(self, interval=1600, singleShot=True)
        self.retry_search.timeout.connect(self.search)
        self.finished.connect(self.retry_search.stop)
        self.connect_button = W.QPushButton("连接", clicked=self.connect_camera)
        self.connect_button.setDefault(True)
        self.search_button = W.QPushButton("重新搜索", clicked=self.search)
        self.direct_button = W.QPushButton("配置直连网口", clicked=self.configure_direct)
        self.direct_button.hide()
        manual_button = W.QPushButton("手动输入", clicked=self.use_manual)
        cancel_button = W.QPushButton("取消", clicked=self.reject)
        for button in (manual_button, cancel_button, self.search_button, self.direct_button):
            button.setAutoDefault(False)
        buttons = W.QHBoxLayout()
        buttons.addWidget(manual_button)
        buttons.addWidget(self.direct_button)
        buttons.addStretch()
        buttons.addWidget(self.search_button)
        buttons.addWidget(cancel_button)
        buttons.addWidget(self.connect_button)
        layout = W.QVBoxLayout(self)
        layout.addWidget(self.cameras)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self.search()

    def start_task(self, operation, finished, message):
        self.retry_search.stop()
        self.status.setText(message)
        for widget in (self.cameras, self.search_button, self.connect_button, self.direct_button):
            widget.setEnabled(False)
        task = CameraTask(operation)
        task.signals.done.connect(finished)
        C.QThreadPool.globalInstance().start(task)

    def search(self):
        self.cameras.clear()
        self.start_task(discover_cameras, self.show_cameras, "正在搜索局域网相机…")

    @C.pyqtSlot(object, str)
    def show_cameras(self, cameras, error):
        if not self.isVisible():
            return
        for camera in cameras or ():
            self.cameras.addItem(f"{camera.name} · {camera.ip}", camera)
        self.cameras.setEnabled(bool(cameras))
        self.connect_button.setEnabled(bool(cameras))
        self.search_button.setEnabled(True)
        direct = direct_link_candidate() if not cameras else None
        self.direct_button.setVisible(direct is not None)
        self.direct_button.setEnabled(direct is not None)
        if cameras and len(cameras) == 1:
            self.connect_camera()
        elif cameras:
            self.status.setText(f"找到 {len(cameras)} 台相机，请选择要连接的设备。")
        elif direct is not None:
            self.status.setText(f"未找到相机。{direct.humanReadableName()}尚未配置到 FOTRIC 网段。"
                                f"网线直连时可为该网口添加 {DIRECT_ADDRESS.ip}。")
        else:
            self.status.setText(error or "未找到相机，正在重试。请确认相机已开机且网线已接好。")
            self.retry_search.start()

    def configure_direct(self):
        direct = direct_link_candidate()
        if direct is None:
            self.search()
            return
        index = direct.index()
        self.start_task(lambda: configure_direct_link(index), self.direct_configured,
                        f"正在配置 {direct.humanReadableName()}，请确认 Windows 管理员提示…")

    @C.pyqtSlot(object, str)
    def direct_configured(self, _result, error):
        if not self.isVisible():
            return
        if error:
            self.status.setText(error)
            self.direct_button.setEnabled(True)
            self.search_button.setEnabled(True)
        else:
            self.search()

    def connect_camera(self):
        camera = self.cameras.currentData()
        if camera is not None:
            self.start_task(lambda: stream_url(camera), self.open_stream, "正在读取相机的视频地址…")

    @C.pyqtSlot(object, str)
    def open_stream(self, url, error):
        if not self.isVisible():
            return
        if url:
            self.url = url
            self.accept()
        else:
            self.cameras.setEnabled(True)
            self.connect_button.setEnabled(True)
            self.search_button.setEnabled(True)
            self.status.setText(error)

    def use_manual(self):
        self.manual = True
        self.accept()
