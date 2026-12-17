# -*- coding: utf-8 -*-
"""
Claude Screen Agent — портативный ИИ-помощник для Windows (работает с флешки).

Вход — через ваш аккаунт Claude (Pro / Max), без API-ключа: программа использует
официальный Claude Code (claude.exe), который лежит рядом на флешке. Данные входа
хранятся тоже на флешке (папка data\\claude-config), поэтому на любом компьютере
входить заново не нужно.

Значок в трее (возле часов) -> горячая клавиша -> снимок экрана -> ответ в маленьком окне.
"""
import ctypes
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

# ---------------------------------------------------------------- самокопирование с флешки
# Python внутри .exe дочитывает модули из файла во время работы. С ненадёжной флешки это
# ломается, поэтому при запуске копируем свой .exe на компьютер (блоками по 1 МБ с проверкой
# SHA-256 по файлу ClaudeScreenAgent.exe.blocks) и перезапускаемся оттуда.
def _flash_dir():
    if os.environ.get("CSA_APP_DIR"):
        return os.environ["CSA_APP_DIR"]
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _rlog(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n"
    pc = os.environ.get("COMPUTERNAME", "pc")
    for d in (os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ClaudeScreenAgent"),
              os.path.join(_flash_dir(), "data", "logs")):
        try:
            os.makedirs(d, exist_ok=True)
            name = "agent.log" if "logs" not in d else f"agent-{pc}.log"
            with open(os.path.join(d, name), "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass


def _read_range(path, off, n, attempt=0):
    if attempt % 2 == 0:
        with open(path, "rb", buffering=0) as f:
            f.seek(off)
            return f.read(n)
    if sys.platform.startswith("win"):
        try:
            import ctypes.wintypes as wt
            k32 = ctypes.windll.kernel32
            k32.CreateFileW.restype = ctypes.c_void_p
            k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
            k32.SetFilePointerEx.argtypes = [ctypes.c_void_p, ctypes.c_longlong, ctypes.c_void_p, wt.DWORD]
            k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.VirtualAlloc.restype = ctypes.c_void_p
            k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, wt.DWORD]
            k32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wt.DWORD]
            h = k32.CreateFileW(path, 0x80000000, 1, None, 3, 0x20000000, None)
            if h and h != ctypes.c_void_p(-1).value:
                alloc = (n + 65535) // 65536 * 65536
                buf = k32.VirtualAlloc(None, alloc, 0x3000, 0x04)
                try:
                    if k32.SetFilePointerEx(h, off, None, 0):
                        got, r = 0, wt.DWORD(0)
                        while got < n:
                            if not k32.ReadFile(h, buf + got, alloc - got, ctypes.byref(r), None) or r.value == 0:
                                break
                            got += r.value
                        if got >= n:
                            return ctypes.string_at(buf, n)
                finally:
                    k32.VirtualFree(buf, 0, 0x8000)
                    k32.CloseHandle(h)
        except Exception:
            pass
    with open(path, "rb") as f:
        f.seek(off)
        return f.read(n)


def _relocate_from_flash():
    import hashlib
    if not getattr(sys, "frozen", False) or os.environ.get("CSA_APP_DIR"):
        return
    exe = sys.executable
    man_path = exe + ".blocks"
    if not os.path.isfile(man_path):
        return
    try:
        m = None
        for _ in range(20):  # noqa
            try:
                raw = _read_range(man_path, 0, os.path.getsize(man_path), _)
                cand = json.loads(raw.decode("utf-8"))
                body = json.dumps({k: cand[k] for k in ("size", "sha256", "block", "blocks")}, sort_keys=True)
                if hashlib.sha256(body.encode()).hexdigest() == cand.get("check"):
                    m = cand
                    break
            except Exception:
                pass
            time.sleep(0.2)
        if not m:
            return
        local = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ClaudeScreenAgent", "app")
        os.makedirs(local, exist_ok=True)
        dst = os.path.join(local, f"ClaudeScreenAgent-{m['sha256'][:10]}.exe")
        for old in os.listdir(local):  # убрать старые версии
            if old.startswith("ClaudeScreenAgent") and os.path.join(local, old) != dst:
                try:
                    os.remove(os.path.join(local, old))
                except Exception:
                    pass

        def sha_file(p):
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for c in iter(lambda: f.read(4 << 20), b""):
                    h.update(c)
            return h.hexdigest()

        if not (os.path.isfile(dst) and os.path.getsize(dst) == m["size"] and sha_file(dst) == m["sha256"]):
            tmp = dst + ".part"
            bs, size = m["block"], m["size"]
            with open(tmp, "wb") as out:
                deadline = time.time() + 120
                for i, want in enumerate(m["blocks"]):
                    n = min(bs, size - i * bs)
                    for t in range(40):
                        try:
                            data = _read_range(exe, i * bs, n, t)
                        except Exception as e:
                            data = b""
                            _rlog(f"relocate block {i} try {t}: {e!r}")
                        if hashlib.sha256(data).hexdigest() == want:
                            break
                        _rlog(f"relocate block {i} try {t}: bad ({len(data)} bytes)")
                        if time.time() > deadline:
                            break
                        time.sleep(0.05 * (t + 1))
                    else:
                        data = None
                    if data is None or hashlib.sha256(data).hexdigest() != want:
                        out.close()
                        os.remove(tmp)
                        _rlog("relocate: gave up, running from flash")
                        return  # не вышло — работаем как есть
                    out.write(data)
            if sha_file(tmp) != m["sha256"]:
                os.remove(tmp)
                return
            os.replace(tmp, dst)
            _rlog("relocate: copied OK")
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("_MEI", "_PYI", "_PYIBOOT"))}
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"   # новый процесс = новая распаковка
        env["CSA_APP_DIR"] = os.path.dirname(exe)
        _rlog("relocate: launching local copy")
        subprocess.Popen([dst], env=env, cwd=os.path.dirname(exe))
        os._exit(0)
    except Exception as e:
        _rlog(f"relocate error: {e!r}")
        return


_rlog(f"start exe={sys.executable} frozen={getattr(sys, 'frozen', False)} "
      f"app_dir={os.environ.get('CSA_APP_DIR', '-')} win={sys.getwindowsversion() if hasattr(sys, 'getwindowsversion') else '-'}")
_relocate_from_flash()

import tkinter as tk
from tkinter import messagebox, ttk

import mss
import mss.tools
import pystray
from PIL import Image, ImageDraw, ImageFont
from pynput import keyboard

APP_NAME = "Claude Screen Agent"

# Liquid Glass: цвет-ключ становится прозрачным, сквозь него видно размытый фон
GLASS_BG = "#fefefe"      # цвет-ключ: эти пиксели Windows делает полностью прозрачными (фона нет)
GLASS_EDGE = "#e3e7ee"    # тонкая рамка
GLASS_TEXT = "#2b3038"
GLASS_DIM = "#8b93a3"
GLASS_ACCENT = "#d97757"
GLASS_ERR = "#c2412d"
GLASS_FONT = ("Segoe UI", 7)

MODELS = ["sonnet", "opus", "haiku"]

OLD_DEFAULT_PROMPT = (
    "Посмотри на снимок экрана.\n"
    "- Если там вопрос, задача или тест — дай ответ и коротко объясни.\n"
    "- Если там код — найди ошибки и покажи исправленный код.\n"
    "- Если там текст на другом языке — переведи главное.\n"
    "- Иначе — кратко скажи, что на экране и чем можно помочь.\n"
    "Без вступлений, сразу ответ."
)

DEFAULT_PROMPT = (
    "Посмотри на снимок экрана и ответь ОДНИМ коротким предложением, без объяснений и подробностей.\n"
    "- Вопрос или задача — только ответ.\n"
    "- Код — одна главная ошибка и как её исправить.\n"
    "- Текст на другом языке — краткий перевод сути.\n"
    "- Иначе — что на экране, в одном предложении."
)

DEFAULTS = {
    "model": "sonnet",
    "hotkey": "<ctrl>+<shift>+<space>",
    "language": "русский",
    "prompt": DEFAULT_PROMPT,
    "timeout_sec": 180,
    "keep_local_copy": False,
    "glass_opacity": 55,
    "capture_mode": "region",
}

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010


# ---------------------------------------------------------------- пути
def app_dir():
    """Папка программы на флешке (и для .exe, и для .py)."""
    if os.environ.get("CSA_APP_DIR"):
        return os.environ["CSA_APP_DIR"]
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = app_dir()
DATA_DIR = os.path.join(APP_DIR, "data")
CLAUDE_CONFIG_DIR = os.path.join(DATA_DIR, "claude-config")   # вход в аккаунт хранится здесь
WORK_DIR = os.path.join(DATA_DIR, "work")                      # временные снимки
CONFIG_PATH = os.path.join(DATA_DIR, "settings.json")


def exe_check(path):
    """None если файл — целый x64/ARM64 exe Windows, иначе текст проблемы.
    Проверяет и заголовок, и что файл скопирован до конца (частые сбои на флешках)."""
    import struct
    try:
        if not os.path.isfile(path):
            return "файла нет"
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            h = f.read(4096)
            if h[:2] != b"MZ":
                return "это не программа Windows (скрипт или повреждённый файл)"
            off = struct.unpack("<I", h[0x3C:0x40])[0]
            f.seek(off)
            pe = f.read(24)
            if pe[:4] != b"PE\0\0":
                return "повреждённый заголовок exe"
            machine, nsec = struct.unpack("<HH", pe[4:8])
            opt = struct.unpack("<H", pe[20:22])[0]
            f.seek(off + 24 + opt)
            secs = f.read(40 * nsec)
        end = 0
        for i in range(nsec):
            raw_size, raw_ptr = struct.unpack("<II", secs[i * 40 + 16:i * 40 + 24])
            end = max(end, raw_ptr + raw_size)
        if size < end:
            return (f"файл скопирован НЕ ПОЛНОСТЬЮ: {size // 1048576} МБ из минимум "
                    f"{end // 1048576} МБ. Скопируйте claude.exe на флешку заново "
                    "(проверьте, что на флешке хватает места).")
        if machine not in (0x8664, 0xAA64):
            return f"неподходящая архитектура exe (0x{machine:04x})"
        return None
    except Exception as e:
        return f"не удалось проверить файл: {e}"


def _is_exe(path):
    return exe_check(path) is None


def _candidates():
    home = os.path.expanduser("~")
    appdata = os.environ.get("APPDATA", "")
    localapp = os.environ.get("LOCALAPPDATA", "")
    custom = (load_config().get("claude_path") or "").strip()
    if custom and not os.path.isabs(custom):
        custom = os.path.join(APP_DIR, custom)
    c = [custom,
         os.path.join(APP_DIR, "claude", "claude.exe"),
         os.path.join(APP_DIR, "claude.exe"),
         os.path.join(home, ".local", "bin", "claude.exe"),
         os.path.join(localapp, "Microsoft", "WinGet", "Links", "claude.exe")]
    w = shutil.which("claude.exe")
    if w:
        c.append(w)
    # npm-установка: настоящий бинарник лежит внутри пакета
    npm_root = os.path.join(appdata, "npm", "node_modules", "@anthropic-ai")
    if os.path.isdir(npm_root):
        for dp, dn, fn in os.walk(npm_root):
            if "claude.exe" in fn:
                c.append(os.path.join(dp, "claude.exe"))
    return [x for x in c if x]


def find_claude():
    for p in _candidates():
        if _is_exe(p):
            return p
    return None


def claude_problem():
    """Текст для пользователя, почему claude.exe не подходит."""
    lines = []
    for p in _candidates():
        if os.path.exists(p):
            lines.append(f"{p}:\n   {exe_check(p) or 'OK'}")
    if lines:
        return "Не найден рабочий claude.exe.\n\n" + "\n".join(lines)
    return ("Не найден claude.exe. Положите его в папку «claude» рядом с программой "
            "или нажмите «Указать claude.exe…».")


def claude_env():
    env = os.environ.copy()
    env["CLAUDE_CONFIG_DIR"] = CLAUDE_CONFIG_DIR   # логин живёт на флешке
    env["DISABLE_AUTOUPDATER"] = "1"               # ничего не ставим на чужой компьютер
    env.pop("ANTHROPIC_API_KEY", None)              # только аккаунт, без ключа
    env.pop("ANTHROPIC_AUTH_TOKEN", None)
    return env


def ensure_dirs():
    """Создаёт папки на флешке. Если флешка не даёт писать — снимки идут во временную папку Windows."""
    global WORK_DIR
    try:
        os.makedirs(CLAUDE_CONFIG_DIR, exist_ok=True)
    except OSError:
        pass
    try:
        os.makedirs(WORK_DIR, exist_ok=True)
        test = os.path.join(WORK_DIR, ".write_test")
        with open(test, "w") as f:
            f.write("ok")
        os.remove(test)
    except OSError:
        import tempfile
        WORK_DIR = os.path.join(tempfile.gettempdir(), "ClaudeScreenAgent")
        os.makedirs(WORK_DIR, exist_ok=True)


LOCAL_CACHE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ClaudeScreenAgent")
_runtime_lock = threading.Lock()
_runtime_exe = None


def _sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _expected_hash(src):
    try:
        with open(src + ".sha256", "r", encoding="ascii", errors="ignore") as f:
            return f.read().split()[0].strip().lower()
    except Exception:
        return None


def _on_flash(path):
    try:
        return os.path.commonpath([os.path.abspath(path), APP_DIR]) == APP_DIR
    except ValueError:
        return False


def runtime_claude(progress=None):
    """Claude Code читает свой exe во время работы, поэтому с флешки он может падать.
    Копируем claude.exe на этот компьютер (с проверкой SHA-256) и запускаем копию."""
    global _runtime_exe
    with _runtime_lock:
        if _runtime_exe and os.path.isfile(_runtime_exe):
            return _runtime_exe
        if has_pack():
            os.makedirs(LOCAL_CACHE, exist_ok=True)
            _runtime_exe = assemble_from_pack(os.path.join(LOCAL_CACHE, "claude.exe"), progress)
            return _runtime_exe
        src = find_claude()
        if not src:
            raise RuntimeError(claude_problem())
        if not _on_flash(src):
            _runtime_exe = src
            return src
        os.makedirs(LOCAL_CACHE, exist_ok=True)
        dst = os.path.join(LOCAL_CACHE, "claude.exe")
        exp = _expected_hash(src)
        if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src) \
                and (exp is None or _sha256(dst) == exp):
            _runtime_exe = dst
            return dst
        last = None
        for _ in range(3):
            tmp = dst + ".part"
            shutil.copyfile(src, tmp)
            got = _sha256(tmp)
            if exp is None or got == exp:
                os.replace(tmp, dst)
                _runtime_exe = dst
                return dst
            last = got
            os.remove(tmp)
        # флешка бракованная — пробуем Claude Code, установленный на этом компьютере
        for alt in _candidates():
            if not _on_flash(alt) and _is_exe(alt):
                _runtime_exe = alt
                return alt
        raise RuntimeError("Флешка отдаёт повреждённые данные: claude.exe при чтении каждый раз "
                           f"получается другим (ожидался {exp[:12]}…, получен {last[:12]}…).\n"
                           "Флешка неисправна — используйте другую.\n"
                           "Временно: установите Claude Code на этот компьютер "
                           "(PowerShell: irm https://claude.ai/install.ps1 | iex) — программа возьмёт его.")


PACK_DIR = os.path.join(APP_DIR, "claude", "pack")


def has_pack():
    return os.path.isfile(os.path.join(PACK_DIR, "a", "manifest.json")) or \
        os.path.isfile(os.path.join(PACK_DIR, "b", "manifest.json"))


def _log(msg):
    _rlog(msg)


def read_unbuffered(path):
    """Читает файл мимо кэша Windows (если получится), иначе обычным способом."""
    size = os.path.getsize(path)
    try:
        data = _read_nobuf(path)
        if len(data) == size:
            return data
        _log(f"nobuf short read {path}: {len(data)}/{size}")
    except Exception as e:
        _log(f"nobuf failed {path}: {e!r}")
    with open(path, "rb") as f:
        return f.read()


def _read_nobuf(path):
    if not is_windows():
        with open(path, "rb") as f:
            return f.read()
    import ctypes.wintypes as wt
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
    k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.VirtualAlloc.restype = ctypes.c_void_p
    k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, wt.DWORD]
    k32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wt.DWORD]
    size = os.path.getsize(path)
    ctypes.set_last_error(0)
    h = k32.CreateFileW(path, 0x80000000, 1, None, 3, 0x20000000 | 0x08000000, None)
    if not h or h == ctypes.c_void_p(-1).value:
        with open(path, "rb") as f:
            return f.read()
    alloc = max(65536, (size + 65535) // 65536 * 65536)
    buf = k32.VirtualAlloc(None, alloc, 0x3000, 0x04)
    try:
        got, n = 0, wt.DWORD(0)
        while got < size:
            want = min(alloc - got, 1 << 20)
            if not k32.ReadFile(h, buf + got, want, ctypes.byref(n), None) or n.value == 0:
                break
            got += n.value
        return ctypes.string_at(buf, min(got, size))
    finally:
        k32.VirtualFree(buf, 0, 0x8000)
        k32.CloseHandle(h)


def _read_verified(paths, sha, tries=8):
    import hashlib
    for t in range(tries):
        for p in paths:
            try:
                if t % 2 == 0:
                    with open(p, "rb", buffering=0) as f:
                        data = f.read()
                else:
                    data = read_unbuffered(p)
            except OSError:
                continue
            if hashlib.sha256(data).hexdigest() == sha:
                return data
        time.sleep(0.15 * (t + 1))
    return None


def _load_manifest():
    for _ in range(8):
        for c in ("a", "b"):
            try:
                want = read_unbuffered(os.path.join(PACK_DIR, c, "manifest.sha256")).decode("ascii").strip()
                data = _read_verified([os.path.join(PACK_DIR, c, "manifest.json")], want, tries=2)
                if data:
                    return json.loads(data.decode("utf-8"))
            except Exception as e:
                _log(f"manifest {c}: {e!r}")
        time.sleep(0.3)
    raise RuntimeError("Не удалось прочитать claude\\pack\\manifest.json с флешки.\n"
                       f"Журнал: {os.path.join(LOCAL_CACHE, 'agent.log')}")


def assemble_from_pack(dst, progress=None):
    """Собирает claude.exe из проверенных кусков на флешке."""
    import zlib
    m = _load_manifest()
    if os.path.isfile(dst) and os.path.getsize(dst) == m["size"] and _sha256(dst) == m["sha256"]:
        return dst
    tmp = dst + ".part"
    n = len(m["chunks"])
    with open(tmp, "wb") as out:
        for i, ch in enumerate(m["chunks"]):
            data = _read_verified([os.path.join(PACK_DIR, "a", ch["name"]),
                                   os.path.join(PACK_DIR, "b", ch["name"])], ch["sha"])
            if data is None:
                out.close()
                os.remove(tmp)
                raise RuntimeError(f"Кусок {ch['name']} повреждён в обеих копиях на флешке.\n"
                                   "Скопируйте папку claude\\pack на флешку заново.")
            out.write(zlib.decompress(data))
            if progress:
                progress(int((i + 1) * 100 / n))
    if _sha256(tmp) != m["sha256"]:
        os.remove(tmp)
        raise RuntimeError("Собранный claude.exe не совпал с оригиналом. Попробуйте ещё раз.")
    os.replace(tmp, dst)
    return dst


def remove_local_copy():
    try:
        p = os.path.join(LOCAL_CACHE, "claude.exe")
        if os.path.isfile(p):
            os.remove(p)
    except Exception:
        pass


def run_claude(args, input_text=None, timeout=60):
    exe = runtime_claude()
    try:
        return _run(exe, args, input_text, timeout)
    except OSError as e:
        if getattr(e, "winerror", None) == 193:
            raise RuntimeError(f"Windows не может запустить:\n{exe}\n"
                               f"Размер: {os.path.getsize(exe) // 1048576} МБ.\n"
                               "Скопируйте claude.exe на флешку заново.") from e
        raise


def _run(exe, args, input_text, timeout):
    return subprocess.run(
        [exe] + args,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=claude_env(),
        cwd=WORK_DIR,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW if is_windows() else 0,
    )


# ---------------------------------------------------------------- утилиты
def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    if (cfg.get("prompt") or "").strip() == OLD_DEFAULT_PROMPT.strip():
        cfg["prompt"] = DEFAULT_PROMPT
    if not cfg.get("ui_textonly"):  # переход на «только текст»: старое значение 72 → 55
        cfg["ui_textonly"] = True
        if cfg.get("glass_opacity") == 72:
            cfg["glass_opacity"] = 55
    if cfg.get("model") not in MODELS:
        cfg["model"] = DEFAULTS["model"]
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def is_windows():
    return sys.platform.startswith("win")


def set_dpi_aware():
    if is_windows():
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def single_instance():
    if not is_windows():
        return True
    ctypes.windll.kernel32.CreateMutexW(None, False, "ClaudeScreenAgent_Mutex")
    return ctypes.windll.kernel32.GetLastError() != 183


def cursor_pos():
    if not is_windows():
        return None
    try:
        import ctypes.wintypes as wt
        pt = wt.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y
    except Exception:
        return None


def work_area(root):
    if is_windows():
        try:
            import ctypes.wintypes as wt
            r = wt.RECT()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(r), 0)
            return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight() - 48


def monitor_under_cursor():
    with mss.mss() as sct:
        mon = sct.monitors[1]
        pos = cursor_pos()
        if pos:
            for m in sct.monitors[1:]:
                if m["left"] <= pos[0] < m["left"] + m["width"] and m["top"] <= pos[1] < m["top"] + m["height"]:
                    mon = m
                    break
        return dict(mon)


def grab_screen(region=None):
    """Снимок области (x1, y1, x2, y2) или всего монитора с курсором -> PNG. Возвращает путь."""
    ensure_dirs()
    for f in os.listdir(WORK_DIR):          # удаляем старые снимки
        if f.startswith("screen_") and f.endswith(".png"):
            try:
                os.remove(os.path.join(WORK_DIR, f))
            except Exception:
                pass
    if region:
        x1, y1, x2, y2 = region
        mon = {"left": x1, "top": y1, "width": max(1, x2 - x1), "height": max(1, y2 - y1)}
    else:
        mon = monitor_under_cursor()
    with mss.mss() as sct:
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.rgb)
    img.thumbnail((1920, 1920))
    path = os.path.join(WORK_DIR, f"screen_{int(time.time())}.png")
    img.save(path, format="PNG", optimize=True)
    return path


def ask_claude(cfg, image_path):
    lang = cfg.get("language") or "русский"
    prompt = (
        f"{cfg.get('prompt') or DEFAULT_PROMPT}\n\n"
        f"Снимок (выделенная область экрана) находится в файле: {image_path}\n"
        f"Открой его инструментом Read и ответь. Отвечай на языке: {lang}. "
        "Не упоминай файл и инструменты. Ответ — строго одно короткое предложение, без пояснений."
    )
    r = run_claude(
        ["-p", "--model", cfg.get("model", "sonnet"),
         "--allowedTools", "Read",
         "--max-turns", "4",
         "--output-format", "text"],
        input_text=prompt,
        timeout=int(cfg.get("timeout_sec") or 180),
    )
    out = (r.stdout or "").strip()
    err = (r.stderr or "").strip()
    if r.returncode != 0 or not out:
        msg = err or out or f"код выхода {r.returncode}"
        low = msg.lower()
        if "login" in low or "log in" in low or "auth" in low or "expired" in low:
            raise PermissionError("Вы не вошли в аккаунт Claude (или вход истёк).\n"
                                  "Значок → Настройки → «Войти через аккаунт Claude».\n\n" + msg)
        raise RuntimeError(msg)
    return out


def auth_status():
    """(вошёл?, текст статуса)"""
    try:
        r = run_claude(["auth", "status", "--text"], timeout=30)
        text = ((r.stdout or "") + (r.stderr or "")).strip()
        low = text.lower()
        ok = r.returncode == 0 and "not logged in" not in low and "not signed in" not in low
        text = text or ("Вход выполнен" if ok else "Не выполнен вход")
        _rlog(f"auth ok={ok}: {text[:200]}")
        return ok, text + "\nclaude.exe: " + (find_claude() or "?")
    except Exception as e:
        return False, str(e)


def make_icon_image(busy=False):
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    color = (120, 120, 120, 255) if busy else (217, 119, 87, 255)
    d.ellipse((2, 2, size - 2, size - 2), fill=color)
    try:
        font = ImageFont.truetype("arialbd.ttf", 26)
    except Exception:
        font = ImageFont.load_default()
    d.text((size / 2, size / 2), "AI", fill="white", font=font, anchor="mm")
    return img


# ---------------------------------------------------------------- приложение
class App:
    def __init__(self):
        ensure_dirs()
        self.cfg = load_config()
        self.q = queue.Queue()
        self.busy = False
        self.listener = None
        self.answer_win = None
        self.toast_win = None
        self.settings_win = None
        self.last_answer = ""

        self.root = tk.Tk()
        self.root.withdraw()
        # ошибки внутри окон — только в журнал, без всплывающих окон
        self.root.report_callback_exception = lambda t, v, tb: _rlog(
            "UI error: " + "".join(__import__("traceback").format_exception(t, v, tb)))
        self.root.title(APP_NAME)

        self.icon = pystray.Icon(
            "claude_screen_agent",
            make_icon_image(),
            APP_NAME,
            menu=pystray.Menu(
                pystray.MenuItem("Выделить область", lambda: self.q.put(("analyze",)), default=True),
                pystray.MenuItem("Весь экран", lambda: self.q.put(("analyze_full",))),
                pystray.MenuItem("Показать последний ответ", lambda: self.q.put(("last",))),
                pystray.MenuItem("Настройки…", lambda: self.q.put(("settings",))),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Выход", lambda: self.q.put(("quit",))),
            ),
        )

    # -- горячая клавиша
    def bind_hotkey(self):
        if self.listener:
            try:
                self.listener.stop()
            except Exception:
                pass
            self.listener = None
        hk = (self.cfg.get("hotkey") or "").strip()
        if not hk:
            return True
        try:
            self.listener = keyboard.GlobalHotKeys({hk: lambda: self.q.put(("analyze",))})
            self.listener.daemon = True
            self.listener.start()
            return True
        except Exception as e:
            messagebox.showerror(APP_NAME, f"Неверная горячая клавиша «{hk}»:\n{e}")
            return False

    # -- главный цикл
    def run(self):
        self.icon.run_detached()
        self.bind_hotkey()
        if not has_pack() and not find_claude():
            self.root.after(500, self.open_settings)
        else:
            def check():
                self.q.put(("call", lambda: self.show_toast("Подготовка Claude на этом компьютере…")))

                def prog(pct):
                    self.q.put(("call", lambda: self.toast_win and self.show_toast(
                        f"Подготовка Claude на этом компьютере… {pct}%")))
                try:
                    runtime_claude(prog)
                except Exception as e:
                    self.q.put(("call", lambda: self.toast_win and self.toast_win.destroy()))
                    self.q.put(("error", str(e)))
                    return
                self.q.put(("call", self._hide_toast))
                ok, _ = auth_status()
                if not ok:
                    self.q.put(("settings",))
            threading.Thread(target=check, daemon=True).start()
        self.root.after(100, self.poll)
        hk = (self.cfg.get("hotkey") or "").replace("<", "").replace(">", "").replace("+", "+").title()
        self.root.after(300, lambda: self.show_toast(f"✓ Claude Screen Agent іске қосылды.  {hk}, содан кейін тінтуірмен аймақты белгілеңіз"))
        self.root.after(6000, self._hide_toast)
        _rlog("ui started")
        self.root.mainloop()

    def poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "analyze":
                    self.trigger_analyze()
                elif kind == "analyze_full":
                    self.trigger_analyze(full=True)
                elif kind == "settings":
                    self.open_settings()
                elif kind == "last":
                    if self.last_answer:
                        self.show_answer(self.last_answer)
                elif kind == "result":
                    self.set_busy(False)
                    self.last_answer = item[1]
                    self.show_answer(item[1])
                elif kind == "error":
                    _rlog("ERROR shown: " + str(item[1])[:500])
                    self.set_busy(False)
                    self.show_answer("⚠ " + item[1], error=True)
                elif kind == "call":
                    item[1]()
                elif kind == "quit":
                    self.quit()
                    return
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def _hide_toast(self):
        if self.toast_win and not self.busy:
            self.toast_win.destroy()
            self.toast_win = None

    def set_busy(self, busy):
        self.busy = busy
        try:
            self.icon.icon = make_icon_image(busy)
        except Exception:
            pass
        if not busy and self.toast_win:
            self.toast_win.destroy()
            self.toast_win = None

    # -- анализ
    def trigger_analyze(self, full=False):
        if self.busy:
            return
        self.close_answer()
        self.busy = True
        if full or self.cfg.get("capture_mode", "region") == "full":
            self.root.after(200, self.capture_and_send)
        else:
            self.root.after(50, self.select_region)

    def select_region(self):
        """Невидимое выделение: экран не затемняется и рамки не видно.
        Зажмите левую кнопку мыши и протяните по нужному месту. Esc — отмена."""
        m = monitor_under_cursor()
        ov = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.attributes("-alpha", 0.01)          # почти полностью прозрачный слой — ловит мышь, не виден
        ov.configure(bg="black", cursor="arrow")
        ov.geometry(f"{m['width']}x{m['height']}{m['left']:+d}{m['top']:+d}")
        st = {}

        def cancel(e=None):
            if ov.winfo_exists():
                ov.destroy()
            self.busy = False

        def press(e):
            st["p"] = (e.x_root, e.y_root)

        def release(e):
            if "p" not in st:
                return
            (x0, y0), (x1, y1) = st["p"], (e.x_root, e.y_root)
            ov.destroy()
            if abs(x1 - x0) < 8 or abs(y1 - y0) < 8:   # просто клик — отмена
                self.busy = False
                return
            region = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            self.root.after(120, lambda: self.capture_and_send(region))

        ov.bind("<ButtonPress-1>", press)
        ov.bind("<ButtonRelease-1>", release)
        ov.bind("<ButtonPress-3>", cancel)
        ov.bind("<Escape>", cancel)
        ov.after(30000, lambda: ov.winfo_exists() and "p" not in st and cancel())
        ov.focus_force()

    def capture_and_send(self, region=None):
        try:
            path = grab_screen(region)
        except Exception as e:
            self.q.put(("error", f"Не удалось сделать снимок экрана: {e}"))
            return
        self.set_busy(True)
        self.show_toast("Анализирую экран…")
        cfg = dict(self.cfg)

        def worker():
            try:
                self.q.put(("result", ask_claude(cfg, path)))
            except subprocess.TimeoutExpired:
                self.q.put(("error", "Claude долго не отвечает. Проверьте интернет и попробуйте ещё раз."))
            except Exception as e:
                self.q.put(("error", str(e)))
            finally:
                try:
                    os.remove(path)
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    # -- окна: «белое стекло» — полупрозрачная белая панель со скруглёнными углами
    def _glass(self, w):
        w.update_idletasks()
        op = max(30, min(100, int(self.cfg.get("glass_opacity", 55)))) / 100.0
        try:  # только текст: фон-ключ вырезается, сам текст полупрозрачный
            w.attributes("-transparentcolor", GLASS_BG)
        except Exception:
            pass
        try:
            w.attributes("-alpha", op)
        except Exception:
            pass
        return True

    def _place_corner(self, w):
        w.update_idletasks()
        l, t, r, b = work_area(self.root)
        w.geometry(f"+{r - w.winfo_width() - 12}+{b - w.winfo_height() - 8}")  # внизу справа

    def _panel(self, w):
        """Белая панель с тонкой светлой рамкой."""
        w.configure(bg=GLASS_BG)
        inner = tk.Frame(w, bg=GLASS_BG)
        inner.pack(fill="both", expand=True)
        return inner

    def show_toast(self, text):
        if self.toast_win:
            self.toast_win.destroy()
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        p = self._panel(w)
        tk.Label(p, text=text, bg=GLASS_BG, fg=GLASS_TEXT, font=GLASS_FONT, padx=10, pady=5).pack()
        self._glass(w)
        self._place_corner(w)
        self.toast_win = w

    def close_answer(self):
        if self.answer_win:
            self.answer_win.destroy()
            self.answer_win = None

    def show_answer(self, text, error=False):
        self.close_answer()
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        self.answer_win = w
        p = self._panel(w)

        # всё в одну строку: ● ответ ⧉ ✕
        line = " ".join((text or "").split())
        l_, t_, r_, b_ = work_area(self.root)
        bar = tk.Frame(p, bg=GLASS_BG)
        bar.pack(padx=2, pady=1)
        dot = tk.Label(bar, text="●", bg=GLASS_BG, fg=GLASS_ACCENT, font=("Segoe UI", 5))
        dot.pack(side="left")
        lbl = tk.Label(bar, text=line, bg=GLASS_BG, fg=GLASS_ERR if error else GLASS_TEXT,
                       font=GLASS_FONT, padx=3, pady=0, anchor="w")
        lbl.pack(side="left")

        def mk_btn(label, cmd):
            lb = tk.Label(bar, text=label, bg=GLASS_BG, fg=GLASS_DIM, font=("Segoe UI", 6), cursor="hand2", padx=1)
            lb.bind("<Button-1>", lambda e=None: cmd())
            lb.bind("<Enter>", lambda e=None: lb.config(fg=GLASS_TEXT))
            lb.bind("<Leave>", lambda e=None: lb.config(fg=GLASS_DIM))
            lb.pack(side="right")
            return lb

        mk_btn("✕", self.close_answer)

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            copy_btn.config(text="✓")
        copy_btn = mk_btn("⧉", copy)

        # длинная строка не должна вылезать за экран
        w.update_idletasks()
        maxw = max(200, (r_ - l_) - 60)
        if bar.winfo_reqwidth() > maxw:
            extra = bar.winfo_reqwidth() - lbl.winfo_reqwidth()
            lbl.config(width=0)
            avail = maxw - extra
            while line and lbl.winfo_reqwidth() > avail:
                line = line[:-4]
                lbl.config(text=line + "…")
                lbl.update_idletasks()

        def start(e):
            w._dx, w._dy = e.x_root - w.winfo_x(), e.y_root - w.winfo_y()

        def drag(e):
            w.geometry(f"+{e.x_root - w._dx}+{e.y_root - w._dy}")
        for el in (dot,):
            el.bind("<Button-1>", start)
            el.bind("<B1-Motion>", drag)

        w.bind("<Escape>", lambda e=None: self.close_answer())
        self._glass(w)
        self._place_corner(w)
        w.focus_force()

    def open_settings(self):
        if self.settings_win and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        w = tk.Toplevel(self.root)
        self.settings_win = w
        w.title("Настройки — " + APP_NAME)
        w.attributes("-topmost", True)
        w.resizable(False, False)
        frm = ttk.Frame(w, padding=12)
        frm.pack(fill="both", expand=True)

        # --- аккаунт
        acc = ttk.LabelFrame(frm, text="Аккаунт Claude (Pro / Max)", padding=8)
        acc.grid(row=0, column=0, columnspan=2, sticky="we")
        status = ttk.Label(acc, text="Проверяю вход…", foreground="#777", wraplength=430, justify="left")
        status.pack(anchor="w")
        accb = ttk.Frame(acc)
        accb.pack(anchor="w", pady=(6, 0))

        def refresh_status():
            status.config(text="Проверяю вход…", foreground="#777")

            def worker():
                ok, text = auth_status()
                self.q.put(("call", lambda: status.winfo_exists() and status.config(
                    text=("✓ " if ok else "✗ ") + text[:300], foreground="green" if ok else "red")))
            threading.Thread(target=worker, daemon=True).start()

        def login():
            try:
                exe = runtime_claude()
            except Exception as e:
                messagebox.showerror(APP_NAME, str(e), parent=w)
                return
            # отдельное окно консоли: откроется браузер, войдите своим аккаунтом Claude
            p = subprocess.Popen([exe, "auth", "login"], env=claude_env(), cwd=WORK_DIR,
                                 creationflags=CREATE_NEW_CONSOLE if is_windows() else 0)
            status.config(text="Войдите в аккаунт в открывшемся браузере…", foreground="#777")

            def wait():
                p.wait()
                self.q.put(("call", lambda: status.winfo_exists() and refresh_status()))
            threading.Thread(target=wait, daemon=True).start()

        def logout():
            if not messagebox.askyesno(APP_NAME, "Выйти из аккаунта Claude на этой флешке?", parent=w):
                return
            try:
                run_claude(["auth", "logout"], timeout=30)
            except Exception:
                pass
            refresh_status()

        ttk.Button(accb, text="Войти через аккаунт Claude", command=login).pack(side="left")
        ttk.Button(accb, text="Проверить", command=refresh_status).pack(side="left", padx=6)
        ttk.Button(accb, text="Выйти", command=logout).pack(side="left")

        def choose_exe():
            from tkinter import filedialog
            path = filedialog.askopenfilename(parent=w, title="Где лежит claude.exe?",
                                              filetypes=[("claude.exe", "claude.exe"), ("Программы", "*.exe")])
            if not path:
                return
            path = os.path.normpath(path)
            if not _is_exe(path):
                messagebox.showerror(APP_NAME, "Это не рабочий claude.exe.", parent=w)
                return
            try:  # на флешке храним относительный путь — работает при любой букве диска
                rel = os.path.relpath(path, APP_DIR)
                if not rel.startswith(".."):
                    path = rel
            except ValueError:
                pass
            self.cfg["claude_path"] = path
            save_config(self.cfg)
            refresh_status()

        ttk.Button(accb, text="Указать claude.exe…", command=choose_exe).pack(side="left", padx=6)
        refresh_status()

        # --- параметры
        ttk.Label(frm, text="Модель:").grid(row=1, column=0, sticky="w", pady=(10, 0))
        model_var = tk.StringVar(value=self.cfg.get("model"))
        ttk.Combobox(frm, textvariable=model_var, values=MODELS, state="readonly", width=30).grid(row=2, column=0, sticky="w")

        ttk.Label(frm, text="Горячая клавиша (пример: <ctrl>+<shift>+<space>, <alt>+q):").grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
        hk_var = tk.StringVar(value=self.cfg.get("hotkey"))
        ttk.Entry(frm, textvariable=hk_var, width=30).grid(row=4, column=0, sticky="w")

        ttk.Label(frm, text="Язык ответов:").grid(row=5, column=0, sticky="w", pady=(10, 0))
        lang_var = tk.StringVar(value=self.cfg.get("language"))
        ttk.Combobox(frm, textvariable=lang_var, values=["русский", "қазақша", "English"], width=30).grid(row=6, column=0, sticky="w")

        ttk.Label(frm, text="Инструкция для ИИ:").grid(row=7, column=0, sticky="w", pady=(10, 0))
        prompt_txt = tk.Text(frm, width=60, height=8, font=("Segoe UI", 9), wrap="word")
        prompt_txt.insert("1.0", self.cfg.get("prompt") or DEFAULT_PROMPT)
        prompt_txt.grid(row=8, column=0, columnspan=2, sticky="we")

        glass_row = ttk.Frame(frm)
        glass_row.grid(row=10, column=0, columnspan=2, sticky="we", pady=(8, 0))
        ttk.Label(glass_row, text="Окно:  прозрачное").pack(side="left")
        glass_var = tk.IntVar(value=int(self.cfg.get("glass_opacity", 55)))
        ttk.Scale(glass_row, from_=30, to=100, variable=glass_var, length=180).pack(side="left", padx=6)
        ttk.Label(glass_row, text="плотное").pack(side="left")
        ttk.Button(glass_row, text="Показать",
                   command=lambda: (self.cfg.__setitem__("glass_opacity", int(glass_var.get())),
                                    self.show_answer("Так будет выглядеть ответ."))).pack(side="left", padx=6)

        keep_var = tk.BooleanVar(value=bool(self.cfg.get("keep_local_copy")))
        ttk.Checkbutton(frm, text="Оставлять копию claude.exe на этом компьютере (быстрее старт, ~300 МБ)",
                        variable=keep_var).grid(row=11, column=0, columnspan=2, sticky="w", pady=(8, 0))

        def save():
            self.cfg["keep_local_copy"] = bool(keep_var.get())
            self.cfg["glass_opacity"] = int(glass_var.get())
            self.cfg.update({
                "model": model_var.get().strip() or DEFAULTS["model"],
                "hotkey": hk_var.get().strip(),
                "language": lang_var.get().strip() or "русский",
                "prompt": prompt_txt.get("1.0", "end").strip() or DEFAULT_PROMPT,
            })
            try:
                save_config(self.cfg)
            except Exception as e:
                messagebox.showerror(APP_NAME, f"Не удалось сохранить настройки:\n{e}", parent=w)
                return
            if self.bind_hotkey():
                w.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=12, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(btns, text="Сохранить", command=save).pack(side="left", padx=4)
        ttk.Button(btns, text="Отмена", command=w.destroy).pack(side="left", padx=4)
        w.focus_force()

    def quit(self):
        try:
            if self.listener:
                self.listener.stop()
        except Exception:
            pass
        try:
            self.icon.stop()
        except Exception:
            pass
        if not self.cfg.get("keep_local_copy"):
            remove_local_copy()
            if os.environ.get("CSA_APP_DIR") and is_windows():
                try:  # удалить копию самой программы после выхода
                    subprocess.Popen(f'cmd /c ping 127.0.0.1 -n 4 >nul & del /q "{sys.executable}"',
                                     creationflags=CREATE_NO_WINDOW)
                except Exception:
                    pass
        self.root.destroy()


def _install_hooks():
    import traceback

    def hook(t, v, tb):
        _rlog("CRASH: " + "".join(traceback.format_exception(t, v, tb)))
        try:
            messagebox.showerror(APP_NAME, f"Ошибка: {v}\n\nЖурнал: флешка\\ClaudeScreenAgent\\data\\logs")
        except Exception:
            pass
    sys.excepthook = hook
    threading.excepthook = lambda a: hook(a.exc_type, a.exc_value, a.exc_traceback)


if __name__ == "__main__":
    _install_hooks()
    set_dpi_aware()
    if not single_instance():
        _rlog("already running")
        try:
            r = tk.Tk(); r.withdraw(); r.attributes("-topmost", True)
            messagebox.showinfo(APP_NAME, "Бағдарлама қазірдің өзінде іске қосулы.\n\n"
                                "Ctrl+Shift+Пробел — экранды талдау.\n"
                                "Белгіше сағаттың жанында (^ астында болуы мүмкін).", parent=r)
        except Exception:
            pass
        sys.exit(0)
    App().run()
