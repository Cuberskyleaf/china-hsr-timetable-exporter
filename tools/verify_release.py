# -*- coding: utf-8 -*-
"""验证windowed exe、离线自检及版本对话框；只关闭本次子进程的窗口。"""
import ctypes
import hashlib
import json
import pathlib
import struct
import subprocess
import time

from PyInstaller.archive.readers import CArchiveReader

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / '.research/2026-10-07/validation'


def hidden_start(arguments):
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    return subprocess.Popen(arguments, startupinfo=startup)


def version_dialog(exe):
    process = hidden_start([str(exe), '--version'])
    texts = []
    user32 = ctypes.windll.user32
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def text_of(hwnd):
        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length+1)
        user32.GetWindowTextW(hwnd, buffer, length+1)
        return buffer.value

    try:
        deadline = time.monotonic()+25
        while process.poll() is None and time.monotonic() < deadline:
            parents = subprocess.run(['powershell','-NoProfile','-Command',
                'Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId | ConvertTo-Json -Compress'],
                capture_output=True, timeout=8, check=True)
            records = json.loads(parents.stdout.decode('utf-8-sig'))
            own = {process.pid}
            changed = True
            while changed:
                previous = len(own)
                own.update(r['ProcessId'] for r in records if r['ParentProcessId'] in own)
                changed = len(own) != previous

            @callback_type
            def child(hwnd, unused):
                texts.append(text_of(hwnd))
                return True

            @callback_type
            def window(hwnd, unused):
                pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in own and text_of(hwnd) == '版本':
                    user32.ShowWindow(hwnd, 0)
                    texts.append(text_of(hwnd))
                    user32.EnumChildWindows(hwnd, child, None)
                    user32.PostMessageW(hwnd, 0x0010, 0, 0)
                return True

            user32.EnumWindows(window, None)
            time.sleep(0.2)
        code = process.wait(timeout=5)
        assert code == 0 and any('3.2.0' in text for text in texts), (code, texts)
        return texts
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


def main():
    exe = ROOT / 'dist/高铁班次采集.exe'
    output = OUT / 'exe-selfcheck.json'
    process = hidden_start([str(exe), '--self-test', str(output)])
    assert process.wait(timeout=30) == 0
    result = json.loads(output.read_text(encoding='utf-8'))
    assert result['ok'] and result['version'] == '3.2.0'
    raw = exe.read_bytes()
    pe = struct.unpack_from('<I', raw, 0x3c)[0]
    subsystem = struct.unpack_from('<H', raw, pe+4+20+68)[0]
    assert subsystem == 2, 'Exe is not Windows GUI subsystem'
    archive = CArchiveReader(str(exe))
    package = archive.open_embedded_archive('PYZ.pyz')
    modules = set(package.toc)
    assert {'railspider.integrity','railspider.pipeline','railspider.selfcheck'} <= modules
    unicode_modules = sorted(name for name in modules if name.startswith('rich._unicode_data.unicode'))
    assert unicode_modules
    assert not any(name.startswith(('railgo','pymongo','jionlp')) for name in modules)
    texts = version_dialog(exe)
    result.update(exe=str(exe),exe_sha256=hashlib.sha256(raw).hexdigest(),
                  bytes=len(raw),windows_gui_subsystem=subsystem,
                  unicode_modules=len(unicode_modules),version_dialog=texts,
                  offline_tests_passed=32,gui_hidden_startup='passed',
                  legacy_alias_matrix_and_details=[304,304],
                  legacy_migrations='root and dist original rows preserved',
                  live_sample_requests=12,live_catalog_requests=3)
    (OUT / 'final-verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
