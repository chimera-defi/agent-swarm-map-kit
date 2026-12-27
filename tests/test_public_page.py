"""The engine can ship data before page assets are installed."""
from unittest.mock import patch

import public_page


def test_page_assets_are_optional(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    out = tmp_path / "out"
    with patch.object(public_page, "ROOT", str(source)), patch.object(public_page.export_public, "export") as export:
        assert public_page.build(out) == 0
        export.assert_called_once()
        (source / "index.html").write_text('<script src="data/places.js"></script>\nMap')
        assert public_page.build(out) == 0
        assert (out / "index.html").read_text() == "Map"


def test_page_leaks_fail_build(tmp_path, capsys):
    (tmp_path / "index.html").write_text("person@example.test")
    with patch.object(public_page, "ROOT", str(tmp_path)), patch.object(public_page.export_public, "export"):
        assert public_page.build(tmp_path / "out") == 1
    assert "index.html:1: email" in capsys.readouterr().out
