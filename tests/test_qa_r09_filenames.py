"""Regressions for export file names."""
from app.main import _file_stem


def test_combining_marks_survive_in_the_export_name():
    # Devanagari, Thai and Arabic vowel signs are Mn/Mc, not alnum, so they were dropped.
    assert _file_stem("नमस्ते") == "नमस्ते"
    assert _file_stem("ภาษี") == "ภาษี"
    assert _file_stem("Café") == "Café"          # a decomposed é, as macOS pastes it


def test_emoji_sequences_stay_whole():
    # Dropping ZWJ and VS16 split one family emoji into three people and lost the heart's colour.
    assert _file_stem("👨‍👩‍👧") == "👨‍👩‍👧"
    assert _file_stem("❤️") == "❤️"


def test_spoofing_and_path_characters_still_go():
    assert _file_stem("‮evil") == "evil"
    assert _file_stem("a​b") == "ab"                     # a lone zero-width space still goes
    assert _file_stem("‍x") == "x"                      # ZWJ only kept between two symbols
    assert _file_stem("../../etc/passwd") == "etcpasswd"


def test_a_name_of_only_marks_or_joiners_falls_back():
    assert _file_stem("́") == "tracker"
    assert _file_stem("‍️") == "tracker"
    assert _file_stem("a ‍ b") == "a-b"             # a joiner next to a space is noise

