"""
Tests for XML parsing, dedup, filename generation, and navigation logic.
No device required — all pure functions tested with synthetic XML.
"""

import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from export_notes import (
    parse_rows_from_xml,
    find_open_time,
    has_recycler,
    is_on_notes_list,
    make_filename,
    parse_bounds,
    bounds_center,
    NoteRow,
    RID_NOTE_GROUP,
    RID_ROW_TITLE,
    RID_HW_ICON,
    RID_TITLE_TIME_MULTI,
    RID_TITLE_TIME_SINGLE,
    RID_DATE,
    RID_OPEN_MARKERS,
    RID_RECYCLER,
    PROFILES,
    detect_orientation,
)


def _note_group_xml(title, y_top, y_bot, handwritten=True, title_x1=100, title_x2=400):
    """Generate XML for a single note_group node."""
    hw = ""
    if handwritten:
        hw = f'<node resource-id="{RID_HW_ICON}" bounds="[50,{y_top}][80,{y_bot}]" />'
    return f"""
    <node resource-id="{RID_NOTE_GROUP}" bounds="[0,{y_top}][800,{y_bot}]">
        <node resource-id="{RID_ROW_TITLE}" text="{title}"
              bounds="[{title_x1},{y_top+10}][{title_x2},{y_bot-10}]" />
        {hw}
    </node>"""


def _list_xml(*note_groups, recycler=True, open_time=None):
    """Build a complete hierarchy XML with note groups."""
    recycler_node = ""
    if recycler:
        recycler_node = f'<node resource-id="{RID_RECYCLER}" bounds="[0,0][800,1800]">'
        recycler_node += "".join(note_groups)
        recycler_node += "</node>"
    else:
        recycler_node = "".join(note_groups)

    time_node = ""
    if open_time:
        time_node = f'<node resource-id="{RID_TITLE_TIME_MULTI}" text="{open_time}" bounds="[0,0][100,30]" />'

    return f'<hierarchy rotation="0">{recycler_node}{time_node}</hierarchy>'


# --- parse_rows_from_xml ---

class TestParseRows:
    def test_empty_hierarchy(self):
        xml = '<hierarchy rotation="0"></hierarchy>'
        assert parse_rows_from_xml(xml) == []

    def test_single_handwritten(self):
        xml = _list_xml(_note_group_xml("Note 1", 100, 356))
        rows = parse_rows_from_xml(xml)
        assert len(rows) == 1
        assert rows[0].title == "Note 1"
        assert rows[0].is_handwritten is True
        assert rows[0].y_bottom == 356

    def test_single_text_note(self):
        xml = _list_xml(_note_group_xml("Text note", 100, 356, handwritten=False))
        rows = parse_rows_from_xml(xml)
        assert len(rows) == 1
        assert rows[0].is_handwritten is False

    def test_multiple_sorted_by_y(self):
        xml = _list_xml(
            _note_group_xml("Bottom", 600, 856),
            _note_group_xml("Top", 100, 356),
            _note_group_xml("Middle", 350, 606),
        )
        rows = parse_rows_from_xml(xml)
        assert [r.title for r in rows] == ["Top", "Middle", "Bottom"]

    def test_center_coordinates(self):
        xml = _list_xml(_note_group_xml("A", 100, 356, title_x1=100, title_x2=400))
        rows = parse_rows_from_xml(xml)
        assert rows[0].cx == 250
        assert rows[0].cy == (110 + 346) // 2

    def test_no_title_node_skipped(self):
        xml = _list_xml(
            f'<node resource-id="{RID_NOTE_GROUP}" bounds="[0,100][800,356]">'
            f'<node resource-id="{RID_HW_ICON}" bounds="[0,100][30,130]" />'
            f'</node>'
        )
        assert parse_rows_from_xml(xml) == []

    def test_many_duplicate_titles(self):
        """8 notes all named 'Handwritten note' — all must appear as separate rows."""
        groups = [_note_group_xml("Handwritten note", 100 + i * 256, 356 + i * 256)
                  for i in range(8)]
        xml = _list_xml(*groups)
        rows = parse_rows_from_xml(xml)
        assert len(rows) == 8


# --- Truncated row filtering (screen_bottom) ---

class TestScreenBottomFilter:
    def test_visible_rows_landscape(self):
        sb = PROFILES["landscape"]["screen_bottom"]
        groups = [_note_group_xml(f"N{i}", 100 + i * 256, 356 + i * 256) for i in range(6)]
        xml = _list_xml(*groups)
        rows = parse_rows_from_xml(xml)
        visible = [r for r in rows if r.y_bottom <= sb]
        assert len(visible) == 6

    def test_clipped_row_filtered_landscape(self):
        sb = PROFILES["landscape"]["screen_bottom"]
        xml = _list_xml(
            _note_group_xml("Safe", 100, 356, handwritten=True),
            _note_group_xml("Clipped", 1600, 1856, handwritten=False),
        )
        rows = parse_rows_from_xml(xml)
        visible = [r for r in rows if r.y_bottom <= sb]
        assert len(visible) == 1
        assert visible[0].title == "Safe"

    def test_portrait_allows_taller_rows(self):
        sb = PROFILES["portrait"]["screen_bottom"]
        groups = [_note_group_xml(f"N{i}", 100 + i * 256, 356 + i * 256) for i in range(10)]
        xml = _list_xml(*groups)
        rows = parse_rows_from_xml(xml)
        visible = [r for r in rows if r.y_bottom <= sb]
        assert len(visible) == 10


# --- find_open_time ---

class TestFindOpenTime:
    def test_found(self):
        xml = _list_xml(open_time="03/04/2026 13:43")
        assert find_open_time(xml) == "03/04/2026 13:43"

    def test_not_found(self):
        xml = _list_xml()
        assert find_open_time(xml) is None

    def test_empty_text(self):
        xml = f'<hierarchy rotation="0"><node resource-id="{RID_TITLE_TIME_MULTI}" text="" bounds="[0,0][1,1]" /></hierarchy>'
        assert find_open_time(xml) is None

    def test_single_page_titleTime_with_date_child(self):
        """titleTime is a LinearLayout with text='', date child has the actual text."""
        xml = (
            f'<hierarchy rotation="0">'
            f'<node resource-id="{RID_TITLE_TIME_SINGLE}" text="" bounds="[0,0][100,30]">'
            f'<node resource-id="{RID_DATE}" text="April 4, 2025  12:07" bounds="[0,0][100,30]" />'
            f'</node>'
            f'</hierarchy>'
        )
        assert find_open_time(xml) == "April 4, 2025  12:07"


# --- is_on_notes_list ---

class TestIsOnNotesList:
    def test_list_screen(self):
        xml = _list_xml(_note_group_xml("A", 100, 356))
        assert is_on_notes_list(xml) is True

    def test_note_open_dual_panel(self):
        """In dual-panel landscape, list is visible even with a note open."""
        xml = _list_xml(_note_group_xml("A", 100, 356), open_time="01/01/2026 10:00")
        assert is_on_notes_list(xml) is True

    def test_no_recycler(self):
        xml = _list_xml(_note_group_xml("A", 100, 356), recycler=False)
        assert is_on_notes_list(xml) is False


# --- make_filename ---

class TestMakeFilename:
    def test_title_used(self):
        assert make_filename("Лекция 5", "03/04/2026 13:43") == "Лекция 5"

    def test_title_sanitized(self):
        assert make_filename('a/b:c*d"e', "01/01/2026 00:00") == "a_b_c_d_e"

    def test_handwritten_note_fallback(self):
        assert make_filename("Handwritten note", "03/04/2026 13:43") == "2026-03-04_13-43"

    def test_empty_title_fallback(self):
        assert make_filename("", "12/31/2025 00:00") == "2025-12-31_00-00"

    def test_no_title_no_date(self):
        fn = make_filename("", "garbage")
        assert fn.startswith("note_")


# --- Dedup logic ---

class TestDedup:
    def test_seen_set_dedup(self):
        seen = set()
        times = ["03/04/2026 13:43", "03/04/2026 13:44", "03/04/2026 13:43"]
        processed = []
        for t in times:
            if t in seen:
                continue
            seen.add(t)
            processed.append(t)
        assert len(processed) == 2
        assert processed == ["03/04/2026 13:43", "03/04/2026 13:44"]


# --- parse_bounds / bounds_center ---

class TestBounds:
    def test_parse_bounds(self):
        assert parse_bounds("[10,20][300,400]") == [10, 20, 300, 400]

    def test_bounds_center(self):
        assert bounds_center("[0,0][100,200]") == (50, 100)

    def test_negative_bounds(self):
        assert parse_bounds("[-10,0][100,200]") == [-10, 0, 100, 200]


# --- Orientation detection ---

class TestOrientationDetection:
    def test_landscape(self):
        xml = '<hierarchy rotation="1"></hierarchy>'
        assert detect_orientation(xml) == "landscape"

    def test_portrait_0(self):
        xml = '<hierarchy rotation="0"></hierarchy>'
        assert detect_orientation(xml) == "portrait"

    def test_portrait_2(self):
        xml = '<hierarchy rotation="2"></hierarchy>'
        assert detect_orientation(xml) == "portrait"

    def test_profiles_have_required_keys(self):
        for name, p in PROFILES.items():
            assert "screen_bottom" in p
            assert "swipe_down" in p
            assert "swipe_up" in p


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
