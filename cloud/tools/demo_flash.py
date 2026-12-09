"""Build the existing Demo firmware for a new LAN and flash only its app partition."""

import argparse
import getpass
import ipaddress
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP_OFFSET = 0x10000
PARTITION_TABLE_OFFSET = 0x8000
PARTITION_TABLE_SIZE = 0x1000


def lan_address(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        raise argparse.ArgumentTypeError("请输入电脑的局域网 IPv4 地址") from None
    if not any(ip in ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise argparse.ArgumentTypeError("请输入 ESP32 能访问的私有局域网 IPv4 地址")
    return str(ip)


def load_device_config(path):
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("请先启动 Demo 后端并使用该 checkout 的私有 local-config.json（权限 600）")
    try:
        config = json.loads(path.read_text())
    except (ValueError, UnicodeError):
        raise ValueError("无法读取 Demo 设备配置") from None
    if not isinstance(config, dict):
        raise ValueError("Demo 设备配置应包含设备 ID 和令牌")
    device_id, token = config.get("device_id"), config.get("device_token")
    if not isinstance(device_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", device_id):
        raise ValueError("Demo 设备 ID 无效")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", token):
        raise ValueError("Demo 设备令牌无效")
    return device_id, token


def firmware_header(ssid, password, url, device_id, token):
    if not 1 <= len(ssid.encode()) <= 32 or len(password.encode()) > 64:
        raise ValueError("Wi-Fi 名称应为 1–32 字节，密码至多 64 字节")
    if any(ord(char) < 32 or ord(char) == 127 for char in ssid + password):
        raise ValueError("Wi-Fi 名称和密码不能包含控制字符")
    values = {
        "WIFI_SSID": ssid,
        "WIFI_PASS": password,
        "WIFI_FALLBACK_SSID": "",
        "API_BASE": url,
        "DEVICE_ID": device_id,
        "DEVICE_TOKEN": token,
    }
    # C++ string literals share JSON quoting for printable characters, apart from trigraphs.
    definitions = [f"#define {key} " + json.dumps(value, ensure_ascii=False).replace("?", r"\?")
                   for key, value in values.items()]
    return "\n".join(["#pragma once", *definitions, ""])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_backend(url, device_id, token):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(url + "/healthz", timeout=5) as response:
            healthy = response.status == 200 and json.load(response).get("ok") is True
    except (OSError, ValueError, AttributeError):
        healthy = False
    if not healthy:
        raise ValueError(f"无法访问 {url}/healthz。请先启动后端并确认端口和局域网地址。")

    request = urllib.request.Request(f"{url}/v1/devices/{device_id}", headers={"X-Device-Token": token})
    try:
        with opener.open(request, timeout=5) as response:
            if response.status == 200 and json.load(response).get("device_id") == device_id:
                return
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise ValueError("后端拒绝了设备令牌。请核对启动后端和烧录使用同一份 local-config.json。") from None
    except (OSError, ValueError, AttributeError):
        pass
    raise ValueError("无法在该地址验证 Demo 设备，请检查后端地址和本地设备配置。")


def build_firmware(stage, header, libdeps):
    source = ROOT / "firmware"
    shutil.copyfile(source / "platformio.ini", stage / "platformio.ini")
    shutil.copytree(source / "src", stage / "src", ignore=shutil.ignore_patterns("secrets.h", "certs.h"))
    include = stage / "include"
    include.mkdir()
    shutil.copyfile(source / "include" / "pins.h", include / "pins.h")
    (include / "secrets.h").write_text(header, encoding="utf-8")
    build = stage / ".pio" / "build"
    environment = os.environ | {"PLATFORMIO_BUILD_DIR": str(build), "PLATFORMIO_LIBDEPS_DIR": str(libdeps)}
    subprocess.run([sys.executable, "-m", "platformio", "run", "-d", str(stage), "-e", "feather_s3"],
                   env=environment, check=True)
    image = build / "feather_s3" / "firmware.bin"
    # Keep the last build (ELF for decoding crash backtraces). cloud/data is gitignored: it contains settings.
    keep = ROOT / "cloud" / "data" / "demo" / "last-firmware.elf"
    shutil.copyfile(build / "feather_s3" / "firmware.elf", keep)
    keep.chmod(0o600)
    keepbin = ROOT / "cloud" / "data" / "demo" / "last-firmware.bin"
    shutil.copyfile(image, keepbin)
    keepbin.chmod(0o600)
    with image.open("rb") as handle:
        if handle.read(1) != b"\xe9":
            raise ValueError("编译输出不是可用的 ESP32 应用镜像")
    return image


def find_serial_port(explicit):
    if explicit:
        return explicit
    from serial.tools.list_ports import comports

    ports = [port for port in comports() if port.device.startswith(("/dev/cu.usbmodem", "/dev/ttyACM"))]
    if len(ports) == 1:
        return ports[0].device
    detected = ", ".join(port.device for port in ports) or "无"
    raise ValueError(f"请用 --upload-port 指定串口。自动检测到的串口为 {detected}")


def app_partition_size(table):
    for offset in range(0, len(table) - 31, 32):
        magic, kind, subtype, start, size = struct.unpack_from("<HBBII", table, offset)
        if magic != 0x50AA:
            break
        if kind == 0 and subtype in (0, 0x10) and start == APP_OFFSET and size > 0:
            return size
    raise ValueError("板子分区和当前 MusePal Demo 不匹配，烧录未执行")


def flash_app(image, explicit_port, backup_root):
    print("关闭串口监视器，按住 Feather 的 BOOT，点一下 RESET，再松开 BOOT。")
    input("进入烧录模式后按 Enter：")
    port = find_serial_port(explicit_port)
    esptool = [sys.executable, "-m", "esptool", "--chip", "esp32s3", "--port", port, "--baud", "460800",
               "--before", "no-reset", "--after", "no-reset"]
    table = image.parent / "live-partitions.bin"
    subprocess.run(esptool + ["read-flash", hex(PARTITION_TABLE_OFFSET), hex(PARTITION_TABLE_SIZE), str(table)],
                   check=True)
    capacity = app_partition_size(table.read_bytes())
    if image.stat().st_size > capacity:
        raise ValueError("固件超过现有应用分区大小，烧录未执行")

    backup_root.mkdir(mode=0o700, exist_ok=True)
    if backup_root.stat().st_mode & 0o077:
        raise ValueError("固件备份目录必须私有（权限 700）")
    backup_dir = Path(tempfile.mkdtemp(prefix="before-flash-", dir=backup_root))
    partial = backup_dir / "app-0x10000.partial"
    subprocess.run(esptool + ["read-flash", hex(APP_OFFSET), hex(capacity), str(partial)], check=True)
    with partial.open("rb") as handle:
        if partial.stat().st_size != capacity or handle.read(1) != b"\xe9":
            raise ValueError("读回的应用备份不完整，烧录未执行")
    backup = partial.rename(backup_dir / "app-0x10000.bin")
    print(f"旧应用备份在 {backup}，请留在本机。", flush=True)
    subprocess.run(esptool + ["write-flash", "--flash-mode", "keep", "--flash-size", "keep", "--flash-freq", "keep",
                              hex(APP_OFFSET), str(image)], check=True)
    print("应用已烧录并校验。点一下 RESET 后，查看家长页的设备状态。")


def main():
    parser = argparse.ArgumentParser(description="将 ESP32 切换到组员电脑上的 MusePal Demo 后端")
    parser.add_argument("--host", type=lan_address, required=True)
    parser.add_argument("--port", type=int, default=8768)
    parser.add_argument("--upload-port", help="例如 /dev/cu.usbmodem1101 或 /dev/ttyACM0")
    parser.add_argument("--ssid", help="Wi-Fi 名称。留空时询问")
    parser.add_argument("--config", type=Path, default=ROOT / "cloud" / "data" / "demo" / "local-config.json")
    parser.add_argument("--build-only", action="store_true", help="测试编译，跳过联网检查和烧录")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须是 1–65535")
    os.umask(0o077)
    try:
        config = args.config.resolve()
        device_id, token = load_device_config(config)
        url = f"http://{args.host}:{args.port}"
        if not args.build_only:
            check_backend(url, device_id, token)
        ssid = args.ssid or input("Wi-Fi 名称（ESP32 使用 2.4 GHz）：")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Wi-Fi 密码（隐藏输入，无密码可直接 Enter）：")
        header = firmware_header(ssid, password, url, device_id, token)
        with tempfile.TemporaryDirectory(prefix="musepal-firmware-") as temp:
            image = build_firmware(Path(temp), header, config.parent / "pio-libdeps")
            if args.build_only:
                print("编译通过。")
            else:
                flash_app(image, args.upload_port, config.parent / "device-backups")
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    except subprocess.CalledProcessError:
        parser.exit(1, "固件工具未完成。请根据上方输出检查依赖、数据线和 BOOT 模式。\n")
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        parser.exit(1, "请在交互式终端重新执行。\n")


if __name__ == "__main__":
    main()
