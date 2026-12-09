import json
import io
import struct
from pathlib import Path
from urllib.error import HTTPError

import pytest

from tools import demo_flash


def test_firmware_header_allows_quoted_wifi_and_open_network():
    ssid = '测试 "WiFi" \\'
    header = demo_flash.firmware_header(ssid, '', 'http://192.168.7.5:8768', 'musepal-001', 'test-token')
    ssid_definition = next(line for line in header.splitlines() if line.startswith('#define WIFI_SSID '))
    assert json.loads(ssid_definition.removeprefix('#define WIFI_SSID ')) == ssid
    assert '#define WIFI_PASS ""' in header
    assert '#define WIFI_FALLBACK_SSID ""' in header
    assert '#define API_BASE "http://192.168.7.5:8768"' in header


def test_reads_device_token_only_from_private_config(tmp_path):
    config = tmp_path / 'local-config.json'
    token = 'device-fixture-value-for-test'
    config.write_text(json.dumps({'device_id': 'musepal-001', 'device_token': token, 'app_token': 'parent-fixture'}))
    config.chmod(0o644)
    with pytest.raises(ValueError, match='权限 600'):
        demo_flash.load_device_config(config)
    config.chmod(0o600)
    assert demo_flash.load_device_config(config) == ('musepal-001', token)


def test_preflight_authenticates_device_before_flash(monkeypatch):
    url = 'http://192.168.7.5:8768'

    class Response(io.BytesIO):
        status = 200

    class Backend:
        def open(self, request, *, timeout):
            if request == url + '/healthz':
                return Response(b'{"ok":true}')
            assert request.full_url == url + '/v1/devices/musepal-001'
            if request.get_header('X-device-token') == 'fixture-token':
                return Response(b'{"device_id":"musepal-001"}')
            raise HTTPError(request.full_url, 401, 'Unauthorized', None, None)

    monkeypatch.setattr(demo_flash.urllib.request, 'build_opener', lambda *args: Backend())
    demo_flash.check_backend(url, 'musepal-001', 'fixture-token')
    with pytest.raises(ValueError, match='后端拒绝了设备令牌'):
        demo_flash.check_backend(url, 'musepal-001', 'different-token')


def test_flash_backs_up_and_writes_only_the_checked_application(tmp_path, monkeypatch):
    monkeypatch.setattr('builtins.input', lambda _: '')
    app_image = tmp_path / 'firmware.bin'
    app_image.write_bytes(b'\xe9new firmware')
    capacity = 4096
    previous = b'\xe9' + b'\xff' * (capacity - 1)
    table = struct.pack('<HBBII16sI', 0x50AA, 0, 0x10, 0x10000, capacity, b'app0', 0)
    operations = []

    def fake_esptool(command, *, check):
        action, *args = command[13:]
        operations.append(args)
        if action == 'read-flash':
            Path(args[-1]).write_bytes(table if args[0] == '0x8000' else previous)

    monkeypatch.setattr(demo_flash.subprocess, 'run', fake_esptool)
    backups = tmp_path / 'device-backups'
    demo_flash.flash_app(app_image, '/dev/example', backups)
    assert [operation[0] for operation in operations] == ['0x8000', '0x10000', '--flash-mode']
    assert operations[-1][-2:] == ['0x10000', str(app_image)]
    assert next(backups.glob('*/app-0x10000.bin')).read_bytes() == previous

    app_image.write_bytes(b'\xe9' * (capacity + 1))
    operations.clear()
    with pytest.raises(ValueError, match='超过'):
        demo_flash.flash_app(app_image, '/dev/example', backups)
    assert [operation[0] for operation in operations] == ['0x8000']
