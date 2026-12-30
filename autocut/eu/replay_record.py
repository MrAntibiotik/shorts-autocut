"""Запис реплеїв: гра відтворює реплей, OBS записує екран.

Для кожного реплею:
  1. запускаємо клієнт гри з файлом реплею (WorldOfTanks.exe <файл>.wotreplay) — гра сама його відтворює;
  2. через obs-websocket (OBS 28+: Інструменти → Налаштування WebSocket-сервера) вмикаємо запис;
  3. чекаємо: завантаження гри + тривалість бою з реплею + запас;
  4. зупиняємо запис, закриваємо гру — і так з наступним реплеєм.

Зайвий початок/кінець запису (ангар, завантаження, результати) не страшний: автонарізка сама знаходить
межі бою за таймером. Гра має бути англійською, звук — стандартний голос екіпажу, музика — вимкнена.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from autocut.eu.replay_meta import ReplayInfo, parse_version

log = logging.getLogger("replays")

WIN = sys.platform == "win32"
GAME_EXES = ["win64/WorldOfTanks.exe", "WorldOfTanks.exe"]
PROCESS_NAMES = ["WorldOfTanks.exe"]


class RecordError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass
class RecordOptions:
    game_dir: Path
    obs_host: str = "localhost"
    obs_port: int = 4455
    obs_password: str = ""
    obs_exe: str = r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"   # якщо OBS не відкритий — запустити
    obs_profile: str = ""         # профіль OBS для реплеїв (порожньо — поточний)
    obs_collection: str = ""      # набір сцен OBS для реплеїв (порожньо — поточний)
    record_dir: str = ""          # куди OBS пише записи реплеїв; порожньо — «wot replays eu» на робочому столі
    obs_start_wait_s: float = 90.0   # перший запуск OBS буває довгим
    load_s: float = 60.0          # завантаження гри й реплею до початку відліку
    # ОДИН клік лівою кнопкою в грі — камера від обличчя гравця (кожен наступний клік перемикає на вільну
    # камеру і назад, тому клік один). Секунди від запуску гри; «load+15» — через 15 с після завантаження.
    click_at: tuple = ("load-5",)   # 55 с від запуску гри
    tail_s: float = 20.0          # після кінця бою (запасний варіант, якщо кінець не розпізнано)
    detect_end: bool = True       # бачити кінець бою на екрані (знімок з OBS + розпізнавання тексту)
    check_camera: bool = True     # після кліку прочитати напис унизу: поки немає «Fixed camera activated» — клікати ще
    max_camera_clicks: int = 8
    end_tail_s: float = 4.0       # скільки ще писати після «Перемога» / «Відтворення… закінчено»
    default_battle_s: float = 900  # якщо тривалість у реплеї невідома (бій не дограно)
    max_s: float = 1500
    # розрахований час вийшов (гра вантажилась довше, бій довший), а «Перемога»/«Поразка» на екрані ще немає —
    # писати далі ще стільки секунд, щоб не обрізати кінець бою
    overrun_s: float = 240


STEAM_ROOTS = [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]
KNOWN_DIRS = [r"C:\Games\World_of_Tanks_EU", r"C:\Games\World_of_Tanks", r"C:\Games\World_of_Tanks_NA",
              r"D:\Games\World_of_Tanks_EU", r"D:\Games\World_of_Tanks", r"C:\Wargaming.net\World_of_Tanks_EU"]


def is_game_dir(d) -> bool:
    try:
        return bool(d) and any((Path(d) / x).is_file() for x in ["version.xml", *GAME_EXES])
    except OSError:
        return False


def steam_dirs(roots=None) -> list[Path]:
    """«World of Tanks» у всіх бібліотеках Steam (libraryfolders.vdf), на будь-якому диску."""
    out = []
    for root in roots or STEAM_ROOTS:
        libs = [Path(root)]
        vdf = Path(root) / "steamapps" / "libraryfolders.vdf"
        try:
            libs += [Path(m.replace("\\\\", "\\")) for m in
                     re.findall(r'"path"\s+"([^"]+)"', vdf.read_text(encoding="utf-8", errors="replace"))]
        except OSError:
            pass
        out += [lib / "steamapps" / "common" / "World of Tanks" for lib in libs]
    return out


REGION_DIRS = ["eu", "na", "asia", "ru", "ct"]   # Steam-версія: гра — у підпапці регіону


def _game_in(d) -> Path | None:
    """Гра в самій папці або в підпапці регіону (Steam: …\\World of Tanks\\eu, …\\ru)."""
    if not str(d or "").strip():
        return None
    d = Path(d)
    if is_game_dir(d):
        return d
    try:
        subs = [x for x in d.iterdir() if x.is_dir()]
    except OSError:
        return None
    order = {r: i for i, r in enumerate(REGION_DIRS)}
    for sub in sorted(subs, key=lambda x: (order.get(x.name.lower(), 99), x.name.lower())):
        if is_game_dir(sub):
            return sub
    return None


def find_game_dir(preferred="") -> Path:
    """Папка гри: вказана у вкладці → Steam (усі бібліотеки) → стандартні папки Wargaming Game Center;
    у кожній — і підпапки регіонів (eu, na, asia, ru…). Нічого не знайдено — повертає вказану."""
    cands = [preferred] if str(preferred or "").strip() else []
    cands += steam_dirs() + KNOWN_DIRS
    for c in cands:
        found = _game_in(c)
        if found:
            return found
    return Path(preferred or KNOWN_DIRS[0])


def game_exe(game_dir: Path) -> Path:
    game_dir = find_game_dir(game_dir)
    for rel in GAME_EXES:
        p = Path(game_dir) / rel
        if p.exists():
            return p
    raise RecordError(f"Не знайдено WorldOfTanks.exe (шукав у {game_dir}, у Steam і стандартних папках) — "
                      "вкажіть у вкладці «🎮 Реплеї» папку, куди встановлено гру, напр. "
                      "C:\\Program Files (x86)\\Steam\\steamapps\\common\\World of Tanks")


def client_version(game_dir: Path) -> tuple:
    """Версія встановленої гри з version.xml: «v.1.26.0.1 #1234» → (1, 26, 0, 1)."""
    game_dir = find_game_dir(game_dir)
    try:
        text = (Path(game_dir) / "version.xml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ()
    m = re.search(r"<version>\s*([^<]+)</version>", text)
    return parse_version(m.group(1))[1] if m else ()


END_WORDS = ("відтворення запису", "запису бою закінчено", "перемога", "поразка", "нічия",
             "victory", "defeat", "draw", "replay playback", "playback has", "победа", "поражение", "ничья")


# Ліва кнопка в реплеї перемикає камеру: вільний огляд ↔ за напрямком гравця («фіксація камери»).
# Точний напис залежить від мови й версії клієнта — шукаємо корені слів і стан (увімкнено / вимкнено).
CAM_FREE = ("вільн", "свобод", "free")                          # вільна камера
CAM_LOCK = ("береж", "сохран", "saved cam", "фікс", "фиксир", "закріп", "прив'яз", "привяз", "fixed", "fix cam", "lock", "слідк", "слеж",
            "follow")   # прив'язка до гравця: «Fixed camera activated.», українською — «Збережена камера активована»
CAM_PLAYER = ("першої особи", "першого лиця", "первого лица", "first person", "first-person",
              "від гравця", "камера гравця", "player camera", "від обличчя")
CAM_ON = ("увімкн", "ввімкн", "включ", "активн", "активов", " on", "enabled", "activated")
CAM_OFF = ("вимкн", "відімкн", "деактив", "выключ", "відключ", "отключ", " off", "disabled", "deactivated")
# Розпізнавання (uk+en) інколи пише в українських словах латинські літери-двійники («Фiксовану», «ввiмкнено»).
_LAT2CYR = str.maketrans("iaeocpxykmthb", "іаеосрхукмтнв")


CAM_SHOTS_AFTER_CLICK = (0.8, 1.6, 2.6, 3.8)   # коли знімати кадр після кліку (напис висить кілька секунд)
CAM_SHOT_W = 2560   # знімок для напису про камеру — більший, бо напис дрібний (на 3440×1440 при 1280 не читається)


def camera_state(text: str) -> str | None:
    """«free» — вільна камера, «player» — за гравцем, None — напису про камеру немає.
    Напис буває англійською й українською («Фіксовану камеру ввімкнено»)."""
    st = _camera_state(text)
    if st is None and text and re.search(r"[а-яіїєґ]", text.lower()):
        st = _camera_state(text.lower().translate(_LAT2CYR))      # латинські двійники в українських словах
    return st


def _camera_state(text: str) -> str | None:
    t = f" {(text or '').lower()} "
    off = any(w in t for w in CAM_OFF)
    t_on = t
    for w in CAM_OFF:                       # «deactivated» містить «activated», «выключ» — «включ»
        t_on = t_on.replace(w, " ")
    on = any(w in t_on for w in CAM_ON)
    if any(w in t for w in CAM_PLAYER):
        return "free" if off and not on else "player"
    if any(w in t for w in CAM_FREE):
        return "player" if off and not on else "free"
    if any(w in t for w in CAM_LOCK):
        return "free" if off and not on else "player"
    if ("камер" in t or "camera" in t) and (on or off):        # «… камера активована» без першого слова
        return "free" if off and not on else "player"
    return None


def green_text(img) -> bool:
    """Яскраво-зелений рядок тексту по центру — унизу над панеллю снарядів або в області прицілу (буває і так) —
    так гра пише, що камеру прив'язано до гравця. Трава/кущі сюди не потрапляють: вони темніші й жовтуватіші."""
    if img is None:
        return False
    try:
        import numpy as np
        h, w = img.shape[:2]
        crop = np.asarray(img[int(h * 0.3):int(h * 0.92), int(w * 0.2):int(w * 0.8)]).astype(int)
        b, g, r = crop[..., 0], crop[..., 1], crop[..., 2]          # кадр з OBS — у BGR
        # «Fixed camera activated.» — приблизно RGB(113,181,47): зелений канал 160–195, синій низький.
        # Трава/кущі жовтіші (R близько до G) і темніші — їх відсікає різниця G-R.
        mask = (g >= 140) & (g - r >= 45) & (g - b >= 80)
        if mask.sum() < max(40, mask.size * 0.0004):
            return False
        rows = np.where(mask.sum(axis=1) >= 3)[0]
        cols = np.where(mask.any(axis=0))[0]
        if not len(rows) or not len(cols):
            return False
        band, span = rows[-1] - rows[0] + 1, cols[-1] - cols[0] + 1
        return band <= h * 0.09 and span >= w * 0.06 and span > band * 2   # саме рядок тексту, а не пляма
    except Exception:  # noqa: BLE001
        return False


class EndDetector:
    """Кінець бою на екрані: «ПЕРЕМОГА!» / «Поразка» / «Нічия» або вікно «Відтворення запису бою закінчено»."""

    def __init__(self):
        self.reader = None
        self.failed = False

    OCR_TIMEOUT_S = 25          # розпізнавання не має зупиняти запис (перший запуск EasyOCR може тягнутись хвилинами)
    _pool = None

    def _read(self, img) -> str:
        if self.reader is None:
            import easyocr
            try:
                self.reader = easyocr.Reader(["uk", "en"], gpu=True, verbose=False)
            except Exception:  # noqa: BLE001 — без відеокарти
                self.reader = easyocr.Reader(["uk", "en"], gpu=False, verbose=False)
        return " ".join(t for _, t, _ in self.reader.readtext(img)).lower()

    def text(self, img) -> str:
        if img is None or self.failed:
            return ""
        try:
            import concurrent.futures as cf
            if EndDetector._pool is None:
                EndDetector._pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr")
            fut = EndDetector._pool.submit(self._read, img)
            try:
                return fut.result(timeout=self.OCR_TIMEOUT_S if self.reader is not None else 120)
            except cf.TimeoutError:
                log.warning("Розпізнавання тексту на екрані надто довге — далі без нього (запис іде)")
                self.failed = True
                return ""
        except Exception as e:  # noqa: BLE001
            log.warning("Розпізнавання кінця бою недоступне (%s) — зупинка за часом", e)
            self.failed = True
            return ""

    def warm(self) -> None:
        """Завантажити моделі розпізнавання заздалегідь (у фоні), щоб перша перевірка не чекала хвилину."""
        try:
            import concurrent.futures as cf
            import numpy as np
            if EndDetector._pool is None:
                EndDetector._pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr")
            EndDetector._pool.submit(self._read, np.zeros((32, 32, 3), dtype="uint8"))
        except Exception as e:  # noqa: BLE001
            log.debug("Розпізнавання тексту не підготовлено заздалегідь: %s", e)

    def camera(self, img, bottom: float = 0.7) -> str | None:
        """Напис після кліку («Fixed camera activated.» — зелений): зазвичай унизу над панеллю снарядів, але інколи
        гра пише його в області прицілу (центр екрана) — тому читаємо від 30 % висоти до низу.
        «free» — вільна камера, «player» — зафіксована за гравцем, None — напису немає."""
        if img is None:
            return None
        try:   # центр знизу: там напис; менша ділянка — точніше розпізнавання дрібного тексту
            h, w = img.shape[:2]
            crop = img[int(h * (1 - bottom)):int(h * 0.97), int(w * 0.25):int(w * 0.75)]
        except Exception:  # noqa: BLE001
            crop = img
        self.last_text = self.text(crop)
        state = camera_state(self.last_text)
        if state is None and green_text(img) and not getattr(self, "green_before", False):
            state = "player"                     # слів не впізнали, але з'явився зелений напис — значить від гравця
            self.last_text = (self.last_text + " (зелений напис)").strip()
        return state

    def ended(self, img) -> str | None:
        t = self.text(img)
        self.last_text = t
        if len(re.sub(r"[^\w]", "", t)) >= 4:     # на екрані хоч щось прочиталось — розпізнавання працює
            self.seen_text = True
        return end_word(t)


def frames_same(a, b) -> bool:
    """Два знімки OBS однакові — картинка завмерла. Строго: у бою навіть техніка в кущах «рухає» таймер
    і мінікарту — така дрібна, але різка зміна вже означає «не однакові»."""
    if a is None or b is None:
        return False
    try:
        import cv2
        import numpy as np
        if a.shape != b.shape:
            return False
        ga = cv2.cvtColor(cv2.resize(a, (640, 360), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(cv2.resize(b, (640, 360), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        if float(ga.std()) < 3:                       # суцільний (чорний) кадр — це не екран кінця бою
            return False
        d = np.abs(ga.astype(np.int16) - gb.astype(np.int16))
        return float(d.mean()) < 1.0 and int((d > 25).sum()) < 20    # навіть цифри таймера — сотні пікселів
    except Exception:  # noqa: BLE001
        return False


def end_word(text: str) -> str | None:
    """Слово кінця бою як окреме слово («draw», а не «withdraw»/«drawn»). Українські слова — і з латинськими
    літерами-двійниками, як їх інколи пише розпізнавання («пeрeмога»)."""
    t = (text or "").lower()
    if re.search(r"[а-яіїєґ]", t):
        t = f"{t} {t.translate(_LAT2CYR)}"
    for w in END_WORDS:
        if re.search(r"(?<![\w])" + re.escape(w) + r"(?![\w])", t):
            return w
    return None


def record_seconds(info: ReplayInfo | None, opts: RecordOptions) -> float:
    battle = info.duration_s if info and info.duration_s else opts.default_battle_s
    # +30 с — відлік перед боєм, який реплей теж показує
    return min(opts.max_s, opts.load_s + 30 + battle + opts.tail_s)


class Obs:
    """Тонка обгортка над obs-websocket v5 (пакет obsws-python)."""

    launched = False                  # OBS запустила програма (а не ви)

    def __init__(self, host: str, port: int, password: str = ""):
        self.prev: tuple[str, str] = ("", "")
        self.prev_dir = ""
        try:
            import obsws_python as obs
        except ImportError as e:
            raise RecordError("Не встановлено пакет obsws-python: запустіть extra\\update.bat "
                              "або pip install obsws-python") from e
        try:
            self.cl = obs.ReqClient(host=host, port=port, password=password or "", timeout=10)
        except Exception as e:  # noqa: BLE001 — бібліотека кидає різне
            raise RecordError(f"Немає зв'язку з OBS ({host}:{port}): {e}. Відкрийте OBS і ввімкніть "
                              "Інструменти → Налаштування WebSocket-сервера (порт і пароль — як у вкладці).") from e

    def recording(self) -> bool:
        return bool(getattr(self.cl.get_record_status(), "output_active", False))

    def screenshot(self, width: int = 1280):
        """Знімок поточної сцени OBS (numpy BGR) або None."""
        try:
            import base64

            import cv2
            import numpy as np
            sc = self.cl.get_current_program_scene()
            name = getattr(sc, "current_program_scene_name", None) or getattr(sc, "scene_name", None)
            try:                                              # пропорції кадру OBS (широкий монітор — не стискати текст)
                vs = self.cl.get_video_settings()
                bw, bh = int(getattr(vs, "base_width", 0) or 0), int(getattr(vs, "base_height", 0) or 0)
                height = max(8, round(width * bh / bw)) if bw and bh else round(width * 9 / 16)
            except Exception:  # noqa: BLE001
                height = round(width * 9 / 16)
            r = self.cl.get_source_screenshot(name, "jpg", width, height, 70)
            data = str(getattr(r, "image_data", "") or "").split(",", 1)[-1]
            return cv2.imdecode(np.frombuffer(base64.b64decode(data), np.uint8), cv2.IMREAD_COLOR)
        except Exception as e:  # noqa: BLE001
            if not getattr(self, "_shot_warned", False):
                self._shot_warned = True
                log.warning("Знімок сцени OBS не вдався (розпізнавання екрана не працюватиме): %s", e)
            else:
                log.debug("Знімок OBS: %s", e)
            return None

    def status(self) -> tuple[bool, str]:
        """(чи йде запис, лічильник OBS «00:03:12»)."""
        r = self.cl.get_record_status()
        tc = str(getattr(r, "output_timecode", "") or "").split(".")[0]
        return bool(getattr(r, "output_active", False)), tc

    def start(self, wait_s: float = 10.0) -> None:
        """Починає запис і ПЕРЕВІРЯЄ, що OBS справді пише (інакше — зрозуміла помилка)."""
        if self.recording():
            raise RecordError("OBS уже записує — зупиніть запис вручну і спробуйте ще раз")
        try:
            self.cl.start_record()
        except Exception as e:  # noqa: BLE001
            raise RecordError(f"OBS відмовився починати запис: {e}") from e
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if self.recording():
                log.info("OBS: запис іде")
                return
            time.sleep(0.5)
        raise RecordError("OBS не почав запис. В OBS перевірте: Налаштування → Вивід → Запис — «Шлях запису» "
                          "(папка існує) і формат (mkv/mp4); спробуйте натиснути «Почати запис» в OBS вручну — "
                          "OBS покаже, що не так. Якщо вказано профіль OBS у вкладці — перевірте саме його.")

    def stop(self) -> str:
        r = self.cl.stop_record()
        return str(getattr(r, "output_path", "") or "")

    def switch(self, profile: str = "", collection: str = "") -> None:
        """Профіль і набір сцен для реплеїв (запам'ятовує поточні, щоб повернути)."""
        try:
            cur_p = getattr(self.cl.get_profile_list(), "current_profile_name", "") or ""
            cur_c = getattr(self.cl.get_scene_collection_list(), "current_scene_collection_name", "") or ""
        except Exception as e:  # noqa: BLE001
            log.warning("OBS: не вдалося прочитати профіль/набір сцен: %s", e)
            return
        self.prev = (cur_p, cur_c)
        _save_prev(profile=cur_p, collection=cur_c)       # на диск: якщо бот впаде посеред запису — повернемо
        try:
            if collection and collection != cur_c:
                self.cl.set_current_scene_collection(collection)
                log.info("OBS: набір сцен «%s»", collection)
                time.sleep(2)
            if profile and profile != cur_p:
                self.cl.set_current_profile(profile)
                log.info("OBS: профіль «%s»", profile)
                time.sleep(2)
        except Exception as e:  # noqa: BLE001
            raise RecordError(f"OBS не перемкнувся на профіль «{profile}» / набір сцен «{collection}»: {e}. "
                              "Перевірте назви (Профіль / Набір сцен у меню OBS).") from e

    def set_dir(self, folder: str) -> None:
        """Папка записів OBS на час запису реплеїв (попередню restore() повертає)."""
        if not folder:
            return
        Path(folder).mkdir(parents=True, exist_ok=True)
        try:
            self.prev_dir = str(getattr(self.cl.get_record_directory(), "record_directory", "") or "")
            _save_prev(dir=self.prev_dir, replay_dir=str(folder))
            if os.path.normcase(os.path.abspath(self.prev_dir or ".")) != os.path.normcase(os.path.abspath(folder)):
                self.cl.set_record_directory(str(folder))
                log.info("OBS: записи реплеїв — у %s", folder)
        except Exception as e:  # noqa: BLE001 — старий OBS (до 30) не вміє — пише в свою папку
            self.prev_dir = ""
            log.warning("OBS не змінив папку записів (%s) — запис піде в папку з налаштувань OBS. "
                        "Оновіть OBS до 30+ або вкажіть папку в OBS: Налаштування → Вивід → Шлях запису.", e)

    def restore(self) -> None:
        """Повертає профіль, набір сцен і папку записів, які були до запису реплеїв."""
        if getattr(self, "prev_dir", ""):
            try:
                self.cl.set_record_directory(self.prev_dir)
            except Exception as e:  # noqa: BLE001
                log.warning("OBS: не вдалося повернути папку записів: %s", e)
        p, c = self.prev
        try:
            cur_p = getattr(self.cl.get_profile_list(), "current_profile_name", "") or ""
            cur_c = getattr(self.cl.get_scene_collection_list(), "current_scene_collection_name", "") or ""
            if p and p != cur_p:
                self.cl.set_current_profile(p)
            if c and c != cur_c:
                self.cl.set_current_scene_collection(c)
        except Exception as e:  # noqa: BLE001
            log.warning("OBS: не вдалося повернути профіль/набір сцен: %s", e)
            return
        _prev_file().unlink(missing_ok=True)            # повернули — більше не потрібно


def _prev_file() -> Path:
    """Що було в OBS до запису реплеїв (профіль, набір сцен, папка) — щоб повернути навіть після збою бота."""
    try:
        from autocut.core.config import load_settings, work_dir
        return work_dir(load_settings()) / "obs_before_replays.json"
    except Exception:  # noqa: BLE001
        return Path.home() / ".obs_before_replays.json"


def _save_prev(**kw) -> None:
    import json
    f = _prev_file()
    try:
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, ValueError):
        data = {}
    data.update({k: v for k, v in kw.items() if v is not None})
    try:
        f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        log.warning("Не збережено стан OBS: %s", e)


def recover_obs(host: str, port: int, password: str = "") -> dict:
    """Після збою чи перезапуску бота посеред запису реплею: зупинити запис OBS (якщо він писав реплей),
    повернути профіль / набір сцен / папку запису, які були до реплеїв. Повертає {"stopped": шлях|"", "restored": bool}."""
    import json
    f = _prev_file()
    try:
        prev = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, ValueError):
        prev = {}
    out = {"stopped": "", "restored": False}
    try:
        obs = Obs(host, int(port), password)
    except RecordError:
        return out                                       # OBS закритий — запис і так не йде
    try:
        cur_dir = str(getattr(obs.cl.get_record_directory(), "record_directory", "") or "")
    except Exception:  # noqa: BLE001
        cur_dir = ""
    if not prev:
        return out                                       # реплей не записувався — нічого не чіпаємо
    norm = lambda x: os.path.normcase(os.path.abspath(x)) if x else ""   # noqa: E731
    if prev.get("replay_dir") and norm(cur_dir) == norm(prev["replay_dir"]):
        try:                                             # OBS досі пише в папку реплеїв — це наш запис, не стрім
            if obs.recording():
                out["stopped"] = obs.stop() or "?"
        except Exception as e:  # noqa: BLE001
            log.warning("OBS не зупинився: %s", e)
    if prev:
        obs.prev = (prev.get("profile", ""), prev.get("collection", ""))
        obs.prev_dir = prev.get("dir", "")
        obs.restore()
        out["restored"] = True
    return out


RECORD_FOLDER = "wot replays eu"


def desktop_dir() -> Path:
    """Робочий стіл Windows (у т.ч. перенесений в OneDrive)."""
    if WIN:
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:   # CSIDL_DESKTOPDIRECTORY
                return Path(buf.value)
        except Exception:  # noqa: BLE001
            pass
        for d in (Path(os.environ.get("OneDrive", "")) / "Desktop", Path.home() / "OneDrive" / "Desktop"):
            if str(d).strip() and d.is_dir():
                return d
    return Path.home() / "Desktop"


def default_record_dir() -> Path:
    """Типова папка записів реплеїв: …\\Контент\\EU-канал\\Записи реплеїв (усе відео — в одному місці)."""
    try:
        from autocut.core.config import load_settings
        from autocut.core.content import folder
        return folder(load_settings(), "eu_records")
    except Exception:  # noqa: BLE001
        return desktop_dir() / RECORD_FOLDER


OBS_PROCESSES = ("obs64.exe", "obs32.exe", "obs.exe")


def obs_running() -> bool:
    """Чи вже працює OBS (будь-яка копія, зокрема згорнута в трей)."""
    try:
        if WIN:
            r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace",
                               timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            names = {line.split('","')[0].strip('"').lower() for line in r.stdout.splitlines() if line}
        else:
            r = subprocess.run(["ps", "-A", "-o", "comm="], capture_output=True, text=True, timeout=20)
            names = {Path(x.strip()).name.lower() for x in r.stdout.splitlines()}
    except (OSError, subprocess.SubprocessError):
        return False
    return any(n in names for n in OBS_PROCESSES)


def launch_obs(opts: RecordOptions) -> bool:
    """Запускає OBS (згорнутим на панель задач, НЕ в трей) з профілем і набором сцен для реплеїв.
    Якщо OBS уже працює — друга копія НЕ запускається (False)."""
    exe = Path(opts.obs_exe or "")
    if not exe.is_file() or obs_running():
        return False
    args = [str(exe), "--disable-shutdown-check"]
    if opts.obs_profile:
        args += ["--profile", opts.obs_profile]
    if opts.obs_collection:
        args += ["--collection", opts.obs_collection]
    kw: dict = {"start_new_session": True}
    if WIN:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 7                                   # SW_SHOWMINNOACTIVE: згорнуто, видно на панелі задач
        kw = {"creationflags": subprocess.DETACHED_PROCESS, "startupinfo": si}
    subprocess.Popen(args, cwd=str(exe.parent), **kw)   # OBS шукає свої файли поруч із exe
    log.info("Запускаю OBS: %s", exe)
    return True


WS_HELP = ("у OBS увімкніть Інструменти → Налаштування WebSocket-сервера (порт і пароль — як у вкладці "
           "«🎮 Реплеї»)")


def ensure_obs(opts: RecordOptions) -> "Obs":
    """Зв'язок з OBS. Якщо OBS закритий — запускає ОДНУ копію й чекає WebSocket; якщо OBS уже відкритий
    (навіть у треї), нову копію не запускає. Перемикає профіль / набір сцен (obs.restore() повертає)."""
    try:
        obs = Obs(opts.obs_host, opts.obs_port, opts.obs_password)
    except RecordError as first:
        if obs_running():
            raise RecordError(f"OBS уже відкритий (можливо, згорнутий у трей), але WebSocket не відповідає — "
                              f"{WS_HELP}. Другу копію OBS не запускаю.") from None
        if not launch_obs(opts):
            raise RecordError(f"{first} Шлях до OBS («{opts.obs_exe}») не знайдено — вкажіть obs64.exe у вкладці "
                              "«🎮 Реплеї», і програма запускатиме OBS сама.") from None
        deadline = time.time() + opts.obs_start_wait_s
        while True:
            time.sleep(3)
            try:
                obs = Obs(opts.obs_host, opts.obs_port, opts.obs_password)
                break
            except RecordError:
                if time.time() > deadline:
                    raise RecordError(f"OBS запустився, але WebSocket не відповідає — {WS_HELP}.") from None
        obs.launched = True
        _OBS_OURS["on"] = True
    obs.switch(opts.obs_profile, opts.obs_collection)
    obs.set_dir(opts.record_dir or str(default_record_dir()))
    return obs


def game_running() -> bool | None:
    """Чи працює гра (WorldOfTanks.exe — будь-який процес, не лише запущений нами). None — невідомо."""
    if not WIN:
        return None
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace",
                           timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    names = {line.split('","')[0].strip('"').lower() for line in r.stdout.splitlines() if line}
    return any(n.lower() in names for n in PROCESS_NAMES)


_OBS_OURS = {"on": False}         # OBS відкрила програма (а не ви) — після запису закриємо


def obs_ours() -> bool:
    return _OBS_OURS["on"]


def close_obs(wait_s: float = 15.0) -> bool:
    """Закриває OBS, який відкрила програма: спершу м'яко (як хрестик вікна), потім — примусово.
    OBS, відкритий вами, не чіпається. True — закрито."""
    if not _OBS_OURS["on"]:
        return False
    _OBS_OURS["on"] = False
    if not WIN:
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for name in OBS_PROCESSES:
        subprocess.run(["taskkill", "/IM", name], capture_output=True, creationflags=flags)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if not obs_running():
            log.info("OBS закрито (його відкривала програма)")
            return True
        time.sleep(1)
    for name in OBS_PROCESSES:                      # --disable-shutdown-check: без «безпечного режиму» потім
        subprocess.run(["taskkill", "/IM", name, "/F"], capture_output=True, creationflags=flags)
    log.info("OBS закрито примусово")
    return True


def kill_game() -> None:
    for name in PROCESS_NAMES:
        if WIN:
            subprocess.run(["taskkill", "/IM", name, "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.run(["pkill", "-f", name], capture_output=True)


GAME_TITLES = ("WoT Client", "World of Tanks")


def click_times(opts: RecordOptions) -> list[float]:
    """«load», «load+10», «75» → секунди від запуску гри."""
    out = []
    for c in opts.click_at or ():
        t = str(c).replace(" ", "").lower()
        try:
            if t.startswith("load"):
                out.append(float(opts.load_s) + float(t[4:] or 0))
            else:
                out.append(float(t))
        except ValueError:
            log.warning("Неправильний час кліку: %r", c)
    return sorted(out)


def _game_window():
    """Вікно гри (Windows): за назвою «WoT Client» / «World of Tanks»."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    for title in GAME_TITLES:
        h = user32.FindWindowW(None, title)
        if h:
            return h
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if any(t.lower() in buf.value.lower() for t in GAME_TITLES):
                found.append(hwnd)
                return False
        return True
    user32.EnumWindows(each, 0)
    return found[0] if found else None


def cam_frame_path(replay) -> Path:
    return Path("work") / "logs" / f"camera_{Path(replay).stem}.jpg"


def _save_cam_frame(frames: list, replay: Path) -> None:
    """Для розбору: кадр, на якому не прочитали напис про камеру, — у work/logs/camera_<реплей>.jpg."""
    try:
        import cv2
        fr = next((f for f in reversed(frames) if f is not None), None)
        if fr is None:
            return
        out = cam_frame_path(replay)
        out.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out), fr)
        log.info("Кадр для перевірки збережено: %s", out.resolve())
    except Exception as e:  # noqa: BLE001
        log.debug("Кадр камери не збережено: %s", e)


def window_too_small(win: tuple, screen: tuple) -> bool:
    """Вікно гри (ліво, верх, право, низ) займає помітно менше за екран (ширина, висота)."""
    w, h = win[2] - win[0], win[3] - win[1]
    sw, sh = screen
    return sw > 0 and sh > 0 and w * h < 0.9 * sw * sh


def fit_game_window() -> bool:
    """Гра відкрилась у вікні, меншому за екран (тоді запис — не лише гра) — розгорнути вікно на весь екран.
    Повноекранну гру не чіпаємо. True — розгорнули."""
    if not WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hwnd = _game_window()
        if not hwnd:
            return False
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        screen = (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
        if not window_too_small((r.left, r.top, r.right, r.bottom), screen):
            return False
        user32.ShowWindow(hwnd, 3)                   # SW_MAXIMIZE: вікно гри — на весь екран
        user32.SetForegroundWindow(hwnd)
        log.warning("Гра відкрилась у вікні %dx%d (екран %dx%d) — розгорнула на весь екран. Щоб так не було, "
                    "у налаштуваннях гри: Графіка → Режим екрана → «Повноекранний» або «Вікно без рамки»",
                    r.right - r.left, r.bottom - r.top, *screen)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Не вдалося розгорнути вікно гри: %s", e)
        return False


def click_player_view() -> bool:
    """Ліва кнопка миші в центрі вікна гри — камера переходить на танк гравця. True — клікнули."""
    if not WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hwnd = _game_window()
        if hwnd:
            if user32.IsIconic(hwnd):                # лише згорнуте: SW_RESTORE з розгорнутого робить вікно
                user32.ShowWindow(hwnd, 9)           # меншим за екран → гра не на весь кадр запису
            user32.SetForegroundWindow(hwnd)
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        else:
            x, y = user32.GetSystemMetrics(0) // 2, user32.GetSystemMetrics(1) // 2
        time.sleep(0.3)
        user32.SetCursorPos(x, y)
        user32.mouse_event(0x0002, 0, 0, 0, 0)       # ліва кнопка вниз
        time.sleep(0.08)
        user32.mouse_event(0x0004, 0, 0, 0, 0)       # ліва кнопка вгору
        log.info("Клік у грі — камера від обличчя гравця%s", "" if hwnd else " (вікно гри не знайдено — центр екрана)")
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Клік у грі не вдався: %s", e)
        return False


def _mmss(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 60}:{sec % 60:02d}"


def record_one(replay: Path, info: ReplayInfo | None, opts: RecordOptions, obs: Obs,
               progress=None, cancel=None, on_camera=None) -> Path:
    """on_camera(стан, текст напису) — що показала гра після кліку (для живої картки)."""
    """Відтворює один реплей і повертає шлях до запису OBS."""
    exe = game_exe(opts.game_dir)
    total = record_seconds(info, opts)
    kill_game()                    # гра з попереднього реплею могла лишитися
    time.sleep(2)
    log.info("Реплей %s: запускаю гру, запис ~%d хв", replay.name, round(total / 60))
    proc = subprocess.Popen([str(exe), str(Path(replay).resolve())], cwd=str(exe.parent))
    launched = time.time()
    clicks = click_times(opts)
    started = False
    try:
        obs.start()
        started = True
        t0 = time.time()
        last_check, obs_tc = t0, ""
        last_game_check, gone, seen_game, obs_fail = t0, 0, False, 0
        # кінець бою бачимо на екрані: перевіряємо ближче до розрахованого кінця (або з 90-ї с, якщо тривалість невідома)
        known = bool(info and info.duration_s)
        end_from = max(opts.load_s + 60, total - opts.tail_s - 150) if known else opts.load_s + 90
        detector = EndDetector() if opts.detect_end else None
        cam = EndDetector() if opts.check_camera else None   # напис про камеру внизу екрана після кліку
        cam_checks: list[float] = []
        cam_clicks, cam_done, cam_frames, cam_read, cam_frames_seen = 0, False, [], False, []
        if cam:
            cam.warm()                       # моделі розпізнавання — завантажити, поки гра вантажиться
        last_end_check, end_at = t0, None
        end_hits, overrun_logged = 0, False
        still, prev_shot = 0, None
        while True:
            el = time.time() - t0
            # чекати «Перемогу» понад розрахований час — лише якщо екран узагалі читається (інакше марно: +4 хв)
            watching = bool(detector and not detector.failed and end_at is None
                            and getattr(detector, "seen_text", False))
            if el >= total and watching and el < min(opts.max_s, total + opts.overrun_s):
                if not overrun_logged:
                    overrun_logged = True
                    log.info("Розрахований час запису вийшов, а кінця бою на екрані ще немає — пишу далі "
                             "(до +%d с), щоб не обрізати бій", int(opts.overrun_s))
            elif el >= total:
                if watching:
                    log.warning("Кінця бою на екрані так і не видно (+%d с) — зупиняю запис. Останнє прочитане: «%s»",
                                int(el - total), (getattr(detector, "last_text", "") or "")[:120])
                elif detector and end_at is None:
                    log.warning("Екран не читається (жодного слова за запис) — зупиняю за розрахованим часом")
                break
            if cancel and cancel():
                raise Cancelled()
            if progress:
                progress(f"Запис {replay.name}: {int(time.time() - t0)} / {int(total)} с"
                         + (f" · OBS ● REC {obs_tc}" if obs_tc else ""), min(1.0, (time.time() - t0) / total))
            if time.time() - t0 > opts.load_s and time.time() - last_game_check >= 5:
                last_game_check = time.time()
                alive = game_running()
                if alive is None:                               # не вдалось дізнатися — як раніше, за процесом
                    alive = proc.poll() is None
                gone = 0 if alive else gone + 1
                seen_game = seen_game or bool(alive)
                if not seen_game and time.time() - t0 > opts.load_s + 45:
                    raise RecordError("Гра не запустилась (немає процесу World of Tanks) — запис скасовано")
                if gone >= 2 and seen_game and end_at is None and time.time() - t0 < total * 0.85:
                    raise RecordError(f"Гру закрито посеред бою (на {_mmss(time.time() - t0)} з ~{_mmss(total)}) "
                                      "— запис перервано")
                if gone >= 2 and seen_game:
                    log.info("Гру закрито — зупиняю запис")
                    break
            if end_at is not None and time.time() >= end_at:
                log.info("Бій закінчився — зупиняю запис")
                break
            if (detector and end_at is None and time.time() - t0 >= end_from
                    and time.time() - last_end_check >= 5):
                last_end_check = time.time()
                shot = obs.screenshot()
                word = detector.ended(shot)
                # Запасна ознака кінця, без розпізнавання тексту: відтворення закінчилось — кадр завмирає
                # (у бою завжди щось рухається: таймер, мінікарта, техніка). Незмінний ≥15 с — кінець.
                still = still + 1 if frames_same(prev_shot, shot) else 0
                prev_shot = shot
                if still >= 3 and not word:
                    log.info("Кадр не змінюється вже %d с — відтворення бою закінчилось, зупиняю запис", still * 5)
                    break
                end_hits = end_hits + 1 if word else 0
                if word and end_hits == 1:
                    log.info("На екрані «%s» — схоже на кінець бою, перевіряю ще раз", word)
                if end_hits >= 2:                # двічі поспіль (5 с) — справді екран кінця, а не випадкове слово
                    log.info("На екрані «%s» — кінець бою, ще %.0f с і зупиняю", word, opts.end_tail_s)
                    end_at = time.time() + max(0.0, opts.end_tail_s - 5)
            while clicks and time.time() - launched >= clicks[0]:   # камера від обличчя гравця
                clicks.pop(0)
                if cam_done:                                        # уже зафіксовано — більше не клікаємо
                    continue
                if not cam_clicks and fit_game_window():            # гра у вікні — спершу на весь екран
                    time.sleep(2)
                if cam and not cam_clicks:                          # зелене було ще до кліку — йому не віримо
                    cam.green_before = green_text(obs.screenshot(width=CAM_SHOT_W))
                click_player_view()
                cam_clicks += 1
                now = time.time()
                cam_checks = [now + d for d in CAM_SHOTS_AFTER_CLICK] if cam else []
                cam_frames = []
            # Кадри після кліку знімаємо вчасно (поки напис на екрані), а читаємо потім: повільне розпізнавання
            # тексту не має «проґавити» напис — інакше програма клацала ще раз і знімала фіксацію.
            if cam_checks and time.time() >= cam_checks[0]:
                cam_checks.pop(0)
                cam_frames.append(obs.screenshot(width=CAM_SHOT_W))
                if cam_checks:
                    continue
                state, seen = None, ""
                shot_ok = any(fr is not None for fr in cam_frames)
                for frame in cam_frames:                            # перший кадр, де видно напис
                    state = cam.camera(frame)
                    seen = (getattr(cam, "last_text", "") or "").strip()
                    if state:
                        break
                cam_frames_seen, cam_frames = cam_frames, []
                if state is None:                                   # напис міг з'явитися із запізненням (гра
                    state = cam.camera(obs.screenshot(width=CAM_SHOT_W))   # підвисла) — ще раз дивимось перед кліком
                    seen = (getattr(cam, "last_text", "") or "").strip()
                if len(re.sub(r"[^\w]", "", seen)) >= 3:
                    cam_read = True                                 # хоч щось на екрані прочитали
                if state:
                    log.info("Напис про камеру: «%s» → %s", seen[:120], state)
                if state == "player":
                    log.info("Камеру зафіксовано за гравцем — так і лишаю")
                    cam_done = True
                    if on_camera:
                        on_camera(state, seen)
                elif state is None and not cam_read:
                    # Екран не читається зовсім (знімок OBS порожній або розпізнавання нічого не бачить). Кожен клік
                    # ПЕРЕМИКАЄ камеру — «наосліп» 8 кліків повертали її назад (парна кількість). Лишаємо один клік:
                    # найімовірніше, камеру вже зафіксовано.
                    log.warning("Напис про камеру не прочитати: %s — більше не клікаю (кожен клік перемикає камеру)",
                                "знімок OBS порожній (OBS не віддає кадр сцени)" if not shot_ok
                                else "на знімку не розпізнано жодного слова")
                    _save_cam_frame(cam_frames_seen, replay)
                    cam_done = True
                    if on_camera:
                        on_camera("blind", "")
                elif cam_clicks < opts.max_camera_clicks:
                    # вільна камера або напису «Fixed camera activated» немає — клікаємо ще (лівою кнопкою)
                    log.info("%s — клікаю ще раз (%d/%d)", "Увімкнулась вільна камера" if state == "free" else
                             "Напису «Fixed camera activated» немає", cam_clicks + 1, opts.max_camera_clicks)
                    if on_camera and state == "free":
                        on_camera("free", seen)
                    cam.green_before = green_text(obs.screenshot(width=CAM_SHOT_W))
                    click_player_view()
                    cam_clicks += 1
                    now = time.time()
                    cam_checks = [now + d for d in CAM_SHOTS_AFTER_CLICK]
                else:
                    log.warning("Камера не зафіксувалась після %d кліків. Останнє прочитане: «%s»",
                                cam_clicks, seen[:120])
                    _save_cam_frame(cam_frames_seen, replay)
                    cam_done = True
                    if on_camera:
                        on_camera(None, seen)
            if time.time() - last_check >= 15:                       # OBS справді пише?
                last_check = time.time()
                try:
                    active, tc = obs.status()
                    obs_fail = 0
                except Exception as e:  # noqa: BLE001
                    obs_fail += 1
                    active, tc = True, ""
                    log.warning("OBS не відповідає (%d): %s", obs_fail, e)
                    if obs_fail >= 2:                       # ~30 с без відповіді — OBS закрили або він завис
                        raise RecordError("OBS закрито або він не відповідає — запис перервано") from e
                if not active:
                    raise RecordError("OBS зупинив запис посеред бою (закрили OBS, скінчилось місце на диску?)")
                obs_tc = tc
            time.sleep(1)
    finally:
        out = ""
        if started:
            try:
                out = obs.stop()
            except Exception as e:  # noqa: BLE001
                log.warning("OBS не зупинив запис: %s", e)
        kill_game()
    if not out:
        raise RecordError("OBS не повідомив, куди збережено запис (перевірте Налаштування → Вивід → Шлях запису)")
    path = Path(out)
    for _ in range(30):            # OBS дописує файл ще кілька секунд
        if path.exists() and path.stat().st_size > 0:
            break
        time.sleep(1)
    if not path.exists():
        raise RecordError(f"Файл запису не знайдено: {path}")
    return path


__all__ = ["Cancelled", "EndDetector", "green_text", "Obs", "camera_state", "close_obs", "obs_ours", "RecordError", "RecordOptions", "default_record_dir", "desktop_dir", "obs_running", "click_player_view", "click_times", "client_version",
           "ensure_obs", "find_game_dir",
           "game_exe", "kill_game",
           "launch_obs",
           "record_one", "record_seconds"]
