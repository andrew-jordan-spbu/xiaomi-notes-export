"""
Automated export of handwritten notes from Xiaomi HyperOS Notes → PDF.

Chain: Open note → Share → Image to PDF → Save (kmo editor) → back to list.
Reading via uiautomator2 dump_hierarchy, navigation via adb shell input.
"""

import re
import csv
import time
import subprocess
import logging
from dataclasses import dataclass, field
from pathlib import Path

try:
    import uiautomator2 as u2
    from lxml import etree
except ImportError:
    u2 = None
    etree = None

log = logging.getLogger("notes_export")

# --- Resource IDs ---
RID_NOTE_GROUP = "com.miui.notes:id/note_group"
RID_HW_ICON = "com.miui.notes:id/hand_write_icon"
RID_ROW_TITLE = "com.miui.notes:id/title"
RID_TITLE_TIME_MULTI = "com.miui.notes:id/multi_page_title_time"
RID_TITLE_TIME_SINGLE = "com.miui.notes:id/titleTime"
RID_DATE = "com.miui.notes:id/date"
RID_OPEN_MARKERS = [RID_TITLE_TIME_MULTI, RID_TITLE_TIME_SINGLE, RID_DATE]
RID_RECYCLER = "com.miui.notes:id/recycler_view"
RID_SHARE = "com.miui.notes:id/share"
RID_CHOOSER_RV = "com.miui.notes:id/chooser_recycler"
RID_KMO_SAVE_1 = "com.kmo.pdf.editor:id/preview"
RID_KMO_NAME = "com.kmo.pdf.editor:id/tv_file_name"
RID_KMO_SAVE_2 = "com.kmo.pdf.editor:id/right_title"

NOTES_ACTIVITY = "com.miui.notes/.ui.NotesListActivity"
NOTES_PKG = "com.miui.notes"

# --- Layout profiles (measured on Xiaomi Pad 6 Pro) ---
PROFILES = {
    "landscape": {
        "screen_bottom": 1700,
        "swipe_down": "input swipe 500 1200 500 800 500",
        "swipe_up": "input swipe 500 800 500 1200 500",
    },
    "portrait": {
        "screen_bottom": 2780,
        "swipe_down": "input swipe 400 2400 400 1600 500",
        "swipe_up": "input swipe 400 1600 400 2400 500",
    },
}


def detect_orientation(xml_str: str) -> str:
    root = etree.fromstring(xml_str.encode("utf-8"))
    rotation = root.get("rotation", "1")
    return "portrait" if rotation in ("0", "2") else "landscape"


@dataclass
class NoteRow:
    title: str
    cx: int
    cy: int
    is_handwritten: bool
    y_bottom: int


def parse_bounds(bounds_str: str):
    nums = list(map(int, re.findall(r"-?\d+", bounds_str)[:4]))
    return nums  # [x1, y1, x2, y2]


def bounds_center(bounds_str: str):
    x1, y1, x2, y2 = parse_bounds(bounds_str)
    return (x1 + x2) // 2, (y1 + y2) // 2


def make_filename(title: str, created_time: str) -> str:
    # Sanitize title: убираем недопустимые символы для имени файла
    safe = re.sub(r'[\\/:*?"<>|]', '_', title.strip())
    safe = re.sub(r'_+', '_', safe).strip('_')
    if not safe or safe == "Handwritten note":
        # Для дефолтных/пустых названий — fallback на дату
        m = re.search(r"(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2})", created_time or "")
        if m:
            return f"{m[3]}-{m[1]}-{m[2]}_{m[4]}-{m[5]}"
        return f"note_{int(time.time())}"
    return safe


def parse_rows_from_xml(xml_str: str) -> list[NoteRow]:
    """Parse note rows from UI hierarchy XML. Returns rows sorted top-to-bottom."""
    root = etree.fromstring(xml_str.encode("utf-8"))
    rows = []
    for g in root.iter("node"):
        if g.get("resource-id") != RID_NOTE_GROUP:
            continue
        title_node = None
        has_hw = False
        for n in g.iter("node"):
            rid = n.get("resource-id")
            if rid == RID_ROW_TITLE:
                title_node = n
            if rid == RID_HW_ICON:
                has_hw = True
        if title_node is None:
            continue
        gb = parse_bounds(g.get("bounds"))
        tcx, tcy = bounds_center(title_node.get("bounds"))
        rows.append(NoteRow(
            title=(title_node.get("text") or "").strip(),
            cx=tcx, cy=tcy,
            is_handwritten=has_hw,
            y_bottom=gb[3],
        ))
    rows.sort(key=lambda r: r.cy)
    return rows


def find_open_time(xml_str: str) -> str | None:
    root = etree.fromstring(xml_str.encode("utf-8"))
    for n in root.iter("node"):
        rid = n.get("resource-id")
        if rid in RID_OPEN_MARKERS:
            txt = (n.get("text") or "").strip()
            if txt:
                return txt
    return None


def has_recycler(xml_str: str) -> bool:
    root = etree.fromstring(xml_str.encode("utf-8"))
    return any(n.get("resource-id") == RID_RECYCLER for n in root.iter("node"))


def is_on_notes_list(xml_str: str) -> bool:
    """In dual-panel landscape, recycler is always visible even when a note is open."""
    return has_recycler(xml_str)


class AdbController:
    """Low-level adb shell commands."""

    def __init__(self, timeout: int = 20, profile: dict | None = None):
        self.timeout = timeout
        self.profile = profile or PROFILES["landscape"]

    def shell(self, cmd: str, timeout: int | None = None) -> str:
        t = timeout or self.timeout
        try:
            r = subprocess.run(
                ["adb", "shell", cmd],
                capture_output=True, text=True, timeout=t,
            )
            return r.stdout
        except subprocess.TimeoutExpired:
            log.warning("adb timeout: %s", cmd[:60])
            return ""

    def tap(self, x: int, y: int):
        self.shell(f"input tap {x} {y}")

    def swipe_down(self):
        self.shell(self.profile["swipe_down"])
        time.sleep(1.0)

    def swipe_up(self):
        self.shell(self.profile["swipe_up"])
        time.sleep(1.0)

    def back(self):
        self.shell("input keyevent 4")

    def start_notes(self):
        self.shell(f"am start -n {NOTES_ACTIVITY}")

    def current_package(self) -> str:
        out = self.shell("dumpsys activity activities | grep mResumedActivity", timeout=10)
        m = re.search(r"(\S+)/(\S+)", out)
        return m.group(1) if m else ""


class ScreenReader:
    """Read screen via uiautomator2 dump_hierarchy (no conflict with own agent)."""

    def __init__(self, device):
        self.device = device

    def dump_xml(self, retries: int = 4) -> str:
        for attempt in range(retries):
            try:
                xml = self.device.dump_hierarchy()
                if xml and "<hierarchy" in xml:
                    return xml
            except Exception as e:
                log.warning("u2 dump error (attempt %d): %s", attempt, str(e)[:80])
                try:
                    self.device.reset_uiautomator()
                except Exception:
                    pass
                time.sleep(2)
            time.sleep(0.5)
        raise RuntimeError("Failed to dump UI hierarchy after retries")

    def find_element_center(self, resource_id: str) -> tuple[int, int] | None:
        """Find element by resource-id in XML dump, return its center (cx, cy)."""
        try:
            root = etree.fromstring(self.dump_xml().encode("utf-8"))
        except Exception:
            return None
        for n in root.iter("node"):
            if n.get("resource-id") == resource_id:
                return bounds_center(n.get("bounds"))
        return None

    def wait_for_element(self, resource_id: str, timeout: float = 15) -> tuple[int, int] | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            pos = self.find_element_center(resource_id)
            if pos:
                return pos
            time.sleep(0.5)
        return None

    def get_rows(self) -> list[NoteRow]:
        return parse_rows_from_xml(self.dump_xml())

    def get_open_time(self) -> str | None:
        return find_open_time(self.dump_xml())

    def is_on_list(self) -> bool:
        try:
            return is_on_notes_list(self.dump_xml())
        except Exception:
            return False


class NotesExporter:
    """Main orchestrator: iterate notes list, export handwritten ones to PDF."""

    def __init__(self, adb: AdbController, reader: ScreenReader, device, screen_bottom: int = 1700):
        self.adb = adb
        self.reader = reader
        self.device = device
        self.screen_bottom = screen_bottom
        self.seen: set[str] = set()
        self.manifest: list[tuple[int, str, str]] = []
        self.stats = {"handwritten": 0, "text": 0, "skipped_dup": 0, "errors": 0}

    # --- Navigation ---

    def back_to_list(self, max_attempts: int = 8):
        for _ in range(max_attempts):
            pkg = self.adb.current_package()
            if NOTES_PKG not in pkg:
                log.info("Outside Notes app, restarting list")
                self.adb.start_notes()
                time.sleep(2)
                return
            if self.reader.is_on_list():
                return
            self.adb.back()
            time.sleep(0.8)
        log.warning("Could not return to list, force-starting Notes")
        self.adb.start_notes()
        time.sleep(2)

    def goto_top(self):
        self.adb.start_notes()
        time.sleep(3.0)
        prev_rows = self.reader.get_rows()
        for _ in range(1):
            self.adb.swipe_up()
            cur_rows = self.reader.get_rows()
            if (cur_rows and prev_rows
                    and cur_rows[0].title == prev_rows[0].title
                    and cur_rows[0].cy == prev_rows[0].cy):
                break
            prev_rows = cur_rows

    def tap_and_wait_open(self, x: int, y: int, timeout: float = 6.0) -> str | None:
        self.adb.tap(x, y)
        deadline = time.time() + timeout
        while time.time() < deadline:
            t = self.reader.get_open_time()
            if t:
                return t
            time.sleep(0.4)
        return None

    # --- Export chain ---

    def _tap_image_to_pdf(self):
        deadline = time.time() + 25
        while time.time() < deadline:
            if self.device(resourceId=RID_CHOOSER_RV).exists:
                break
            time.sleep(0.4)
        else:
            raise RuntimeError("Share chooser did not appear")
        time.sleep(0.8)
        for _ in range(6):
            matches = self.device(text="Image to PDF")
            if matches.exists:
                info = matches.info if hasattr(matches, 'info') else None
                try:
                    all_matches = self.device(text="Image to PDF")
                    count = all_matches.count
                    if count >= 2:
                        all_matches[1].click()
                    else:
                        all_matches[0].click()
                except Exception:
                    matches.click()
                return
            self.device(resourceId=RID_CHOOSER_RV).swipe("left", steps=20)
            time.sleep(0.5)
        raise RuntimeError("'Image to PDF' not found in chooser")

    def _adb_tap_element(self, resource_id: str, timeout: float = 15):
        """Find element via XML dump, tap via adb. Works reliably across apps."""
        pos = self.reader.wait_for_element(resource_id, timeout=timeout)
        if not pos:
            raise RuntimeError(f"Element {resource_id} not found within {timeout}s")
        self.adb.tap(pos[0], pos[1])
        time.sleep(0.5)

    def export_one(self, filename: str):
        # Share button (still in Notes app, u2 works here)
        self._adb_tap_element(RID_SHARE, timeout=10)
        self._tap_image_to_pdf()
        time.sleep(5.0)
        # KMO filter screen → Save (adb tap, u2 clicks don't work in kmo)
        self._adb_tap_element(RID_KMO_SAVE_1, timeout=20)
        time.sleep(1.0)
        # KMO save screen → set filename
        pos = self.reader.wait_for_element(RID_KMO_NAME, timeout=15)
        if not pos:
            raise RuntimeError("File name field not found")
        self.adb.tap(pos[0], pos[1])
        time.sleep(0.3)
        # Select all + delete
        self.adb.shell("input keyevent 29 --longpress")  # long-press A (doesn't work as select-all)
        self.adb.shell("input keyevent 277")  # KEYCODE_CUT (fallback)
        time.sleep(0.1)
        self.adb.shell("input keyevent 67 " * 20)
        time.sleep(0.2)
        # Clipboard paste: supports Cyrillic and spaces unlike input text
        escaped = filename.replace("'", "'\\''")
        self.adb.shell(f"am broadcast -a clipper.set -e text '{escaped}' 2>/dev/null; "
                        f"input keyevent 279")  # KEYCODE_PASTE
        time.sleep(0.1)
        # Fallback: use u2 set_text if paste didn't work
        try:
            field = self.device(resourceId=RID_KMO_NAME)
            if field.exists:
                current = (field.get_text() or "").strip()
                if not current or current == "Untitled":
                    field.set_text(filename)
        except Exception:
            pass
        time.sleep(0.3)
        # Final Save
        self._adb_tap_element(RID_KMO_SAVE_2, timeout=10)
        time.sleep(2)
        self.back_to_list()

    # --- Main loop ---

    def run(self, dry_run: bool = True, limit: int | None = None,
            manifest_path: str = "notes_manifest.csv"):
        log.info("Starting run (dry_run=%s, limit=%s)", dry_run, limit)
        self.goto_top()

        count = 0
        stuck = 0
        last_top_title = None
        last_top_cy = None

        while stuck < 3:
            rows = self.reader.get_rows()
            if not rows:
                self.adb.swipe_down()
                stuck += 1
                continue

            top = rows[0]
            if top.title == last_top_title and top.cy == last_top_cy:
                stuck += 1
            else:
                stuck = 0
            last_top_title = top.title
            last_top_cy = top.cy

            visible = [r for r in rows if r.y_bottom <= self.screen_bottom]

            for row in visible:
                created = self.tap_and_wait_open(row.cx, row.cy)
                if not created:
                    log.warning("Failed to open note '%s' at (%d,%d)", row.title, row.cx, row.cy)
                    self.back_to_list()
                    continue

                if created in self.seen:
                    self.stats["skipped_dup"] += 1
                    self.back_to_list()
                    continue
                self.seen.add(created)

                if not row.is_handwritten:
                    self.stats["text"] += 1
                    log.debug("Text note: '%s'", row.title)
                    self.back_to_list()
                    continue

                count += 1
                self.stats["handwritten"] += 1
                fn = make_filename(row.title, created)
                log.info("[%3d] %-30s %s -> %s", count, row.title, created, fn)

                if not dry_run:
                    try:
                        self.export_one(fn)
                        self.manifest.append((count, created, fn))
                    except Exception as e:
                        self.stats["errors"] += 1
                        log.error("Export failed for '%s': %s", row.title, e)
                        self.back_to_list()
                else:
                    self.back_to_list()

                if limit and count >= limit:
                    break

            if limit and count >= limit:
                break
            self.adb.swipe_down()

        if self.manifest:
            p = Path(manifest_path)
            with p.open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["idx", "created", "file"])
                w.writerows(self.manifest)
            log.info("Manifest saved to %s", p)

        log.info(
            "Done. handwritten=%d, text=%d, dups=%d, errors=%d, total_seen=%d",
            self.stats["handwritten"], self.stats["text"],
            self.stats["skipped_dup"], self.stats["errors"], len(self.seen),
        )
        return self.stats


def connect_and_run(dry_run=True, limit=None):
    """Entry point: connect device and run."""
    if u2 is None:
        raise ImportError("uiautomator2 is required: pip install uiautomator2 lxml")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    device = u2.connect()
    device.implicitly_wait(0)
    reader = ScreenReader(device)
    orientation = detect_orientation(reader.dump_xml())
    profile = PROFILES[orientation]
    adb = AdbController(profile=profile)
    exporter = NotesExporter(adb, reader, device, screen_bottom=profile["screen_bottom"])
    return exporter.run(dry_run=dry_run, limit=limit)


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="Export Xiaomi Notes handwritten notes to PDF")
    p.add_argument("--dry-run", action="store_true", default=False,
                   help="Scan notes without exporting")
    p.add_argument("--limit", type=int, default=None,
                   help="Max notes to export")
    p.add_argument("--manifest", default="notes_manifest.csv",
                   help="Path for manifest CSV")
    args = p.parse_args()

    if u2 is None:
        raise ImportError("uiautomator2 is required: pip install uiautomator2 lxml")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    device = u2.connect()
    device.implicitly_wait(0)
    reader = ScreenReader(device)
    orientation = detect_orientation(reader.dump_xml())
    profile = PROFILES[orientation]
    log.info("Detected orientation: %s (screen_bottom=%d)", orientation, profile["screen_bottom"])
    adb = AdbController(profile=profile)
    exporter = NotesExporter(adb, reader, device, screen_bottom=profile["screen_bottom"])
    exporter.run(dry_run=args.dry_run, limit=args.limit, manifest_path=args.manifest)
