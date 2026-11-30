"""exp/html-structure: what the record keeps of row groups, a value's own
headers and a table's footer notes, beside the outputs
``test_html_structure_parity.py`` compares with MRAG Plus.

Ported from MRAG Plus's converter tests (TODO-M15-146 there).
"""

from __future__ import annotations

import unicodedata

import pytest

pytest.importorskip("html5lib")

from mrag.core.html_structure import (  # noqa: E402
    chunk_criteria,
    rendered_rows,
    structured_content,
    whole_document,
)
from mrag.extractors.html_structure import convert_html, escape_list_start, ordinal  # noqa: E402


def _convert(html: str):
    markdown, record, _warnings = convert_html(html.encode("utf-8"))
    return markdown, record


def _structured(markdown: str, record: dict) -> str | None:
    return structured_content(record, whole_document(unicodedata.normalize("NFKC", markdown)))


ROW_GROUPS = """<table id="sowing"><caption>Sowing</caption>
<thead><tr><th>Crop</th><th>Sown</th></tr></thead>
<tbody>
<tr><th scope="rowgroup" colspan="2">Spring</th></tr>
<tr><td>beans</td><td>March</td></tr>
<tr><td>peas</td><td>April</td></tr>
</tbody>
<tbody>
<tr><th scope="rowgroup" colspan="2">Autumn</th></tr>
<tr><td>kale</td><td>September</td></tr>
</tbody>
<tbody>
<tr><td>chard</td><td>August</td></tr>
</tbody>
</table>"""


def test_a_row_groups_header_heads_the_rest_of_its_group_and_is_not_a_row():
    markdown, record = _convert(ROW_GROUPS)
    table = record["tables"][0]
    assert table["row_group_headers"] == [
        {"cell": 2, "first_row": 1, "last_row": 3},
        {"cell": 7, "first_row": 4, "last_row": 5},
    ]
    assert rendered_rows(table) == [
        None,
        None,
        "・Spring: 「Crop」= beans；「Sown」= March",
        "・Spring: 「Crop」= peas；「Sown」= April",
        None,
        "・Autumn: 「Crop」= kale；「Sown」= September",
        "・「Crop」= chard；「Sown」= August",
    ]
    assert _structured(markdown, record) == (
        "Sowing\n\n"
        "・Spring: 「Crop」= beans；「Sown」= March\n"
        "・Spring: 「Crop」= peas；「Sown」= April\n"
        "・Autumn: 「Crop」= kale；「Sown」= September\n"
        "・「Crop」= chard；「Sown」= August"
    )


def test_a_header_row_part_way_down_without_a_scope_is_still_a_row_of_its_own():
    _, record = _convert(
        "<table><thead><tr><th>Crop</th><th>Sown</th></tr></thead><tbody>"
        "<tr><td>beans</td><td>March</td></tr><tr><th colspan=\"2\">Autumn</th></tr>"
        "<tr><td>kale</td><td>September</td></tr></tbody></table>"
    )
    table = record["tables"][0]
    assert "row_group_headers" not in table
    assert rendered_rows(table)[2:] == ["・Autumn: ", "・「Crop」= kale；「Sown」= September"]


PAIRS = """<table><caption>Bed record</caption>
<tr><th id="h-bed">Bed</th><td headers="h-bed">North</td><th id="h-soil">Soil</th><td headers="h-soil">loam</td></tr>
<tr><th id="h-sown">Sown</th><td headers="h-sown missing h-sown">March</td><th>Baskets</th><td>4</td></tr>
</table>"""


def test_a_value_naming_its_headers_is_read_under_them_and_not_under_the_row():
    markdown, record = _convert(PAIRS)
    table = record["tables"][0]
    assert table["rows"][0][1]["headers"] == [0]
    # An identifier no cell carries is left out, and one named twice is said once.
    assert table["rows"][1][1]["headers"] == [4]
    assert "headers" not in table["rows"][1][3]
    assert rendered_rows(table) == [
        "・「Bed」= North；「Soil」= loam",
        "・Baskets: 「Sown」= March；4",
    ]
    assert _structured(markdown, record) == "Bed record\n\n・「Bed」= North；「Soil」= loam\n・Baskets: 「Sown」= March；4"


def test_a_value_is_read_under_the_cells_it_names_and_its_row_groups_header():
    _, record = _convert(
        "<table><thead><tr><th>Crop</th><th>Gap</th><th id=\"p\">Plant</th></tr></thead>"
        "<tbody><tr><th scope=\"rowgroup\" colspan=\"3\">Beans</th></tr>"
        "<tr><td>dwarf</td><td headers=\"p\"><span data-criterion data-unit=\"cm\">10</span></td>"
        "<td><span data-criterion data-unit=\"cm\">12</span></td></tr></tbody></table>"
    )
    found = chunk_criteria(record, range(1, 20))
    assert [(c["value"], c["row_labels"], c["column_labels"]) for c in found] == [
        ("10", ["Beans"], ["Plant"]),
        ("12", ["Beans"], ["Plant"]),
    ]


def test_a_footer_of_one_cell_is_a_note_to_its_table_and_a_footer_row_is_a_row():
    markdown, record = _convert(
        "<table id=\"crop\"><thead><tr><th>Crop</th><th>Baskets</th></tr></thead>"
        "<tbody><tr><td>kale</td><td>5*</td></tr></tbody>"
        "<tfoot><tr><th>Total</th><td>5</td></tr>"
        "<tr><td colspan=\"2\">* weighed after <a href=\"#wash\">washing</a></td></tr></tfoot></table>"
        "<p id=\"wash\">Wash in cold water.</p>"
    )
    table = record["tables"][0]
    assert len(table["rows"]) == 3, "the total is a row; the note is not"
    assert rendered_rows(table)[2] == "・Total: 「Baskets」= 5"
    notes = [block for block in record["blocks"] if block["kind"] == "note"]
    assert len(notes) == 1
    assert notes[0]["table"] == 0
    lines = markdown.split("\n")
    assert lines[notes[0]["lines"][0] - 1] == "\\* weighed after washing"
    assert notes[0]["lines"][0] > table["lines"][1], "the note is written under the table's rows"


def test_a_footer_of_one_cell_in_a_table_of_one_column_stays_a_row():
    _, record = _convert(
        "<table><thead><tr><th>Crop</th></tr></thead><tbody><tr><td>kale</td></tr></tbody>"
        "<tfoot><tr><td>chard</td></tr></tfoot></table>"
    )
    assert len(record["tables"][0]["rows"]) == 3
    assert all(block["kind"] != "note" for block in record["blocks"])


def test_a_footer_before_the_body_is_read_after_it():
    _, record = _convert(
        "<table><thead><tr><th>Crop</th><th>Baskets</th></tr></thead>"
        "<tfoot><tr><th>Total</th><td>5</td></tr></tfoot>"
        "<tbody><tr><td>kale</td><td>5</td></tr></tbody></table>"
    )
    assert rendered_rows(record["tables"][0])[1:] == ["・「Crop」= kale；「Baskets」= 5", "・Total: 「Baskets」= 5"]


def test_an_ordered_list_numbers_its_items_as_its_type_says():
    markdown, _ = _convert(
        '<ol type="a"><li>rake</li><li>sow</li></ol>'
        '<ol type="A" start="26"><li>rake</li><li>sow</li></ol>'
        '<ol type="i" start="3"><li>rake</li><li value="9">sow</li></ol>'
        '<ol type="I" start="0"><li>rake</li><li>sow</li></ol>'
        '<ol type="x"><li>rake</li></ol>'
    )
    # A number a numbering cannot write is written in digits.
    assert [line for line in markdown.split("\n") if line] == [
        "a. rake", "b. sow", "Z. rake", "AA. sow", "iii. rake", "ix. sow", "0. rake", "I. sow", "1. rake",
    ]
    assert ordinal(3999, "I") == "MMMCMXCIX"
    assert ordinal(4000, "I") == "4000"
    assert ordinal(702, "a") == "zz"
    assert ordinal(703, "a") == "aaa"


def test_a_paragraph_beginning_with_a_mark_is_not_an_item_of_a_list():
    markdown, _ = _convert(
        "<p>* weighed wet</p><p>- dry</p><p>+</p><p>*starred</p><p>-5 degrees</p><ul><li>* kept</li></ul>"
    )
    assert [line for line in markdown.split("\n") if line] == [
        "\\* weighed wet", "\\- dry", "\\+", "*starred", "-5 degrees", "- * kept",
    ]
    assert escape_list_start("*\u3000a") == "\\*\u3000a"
    # U+001C is not white space to Plus.
    assert escape_list_start("*\x1ca") == "*\x1ca"


def test_a_title_beginning_with_a_mark_is_held_by_its_escaped_line():
    markdown, record = _convert(
        "<figure><figcaption>- Cellar</figcaption><table><caption>* Stored</caption>"
        "<thead><tr><th>Crop</th><th>Weeks</th></tr></thead>"
        "<tbody><tr><td>beet</td><td>8</td></tr></tbody></table></figure>"
    )
    assert _structured(markdown, record) == "\\- Cellar\n\n\\* Stored\n\n・「Crop」= beet；「Weeks」= 8"
