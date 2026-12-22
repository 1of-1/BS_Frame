import json

from frame import ingest
from imgutil import solid, unique_jpeg


def setup_tree(tmp_path):
    src = tmp_path / "src"
    (src / "2019" / "summer").mkdir(parents=True)
    (src / "2019" / "a.jpg").write_bytes(unique_jpeg(1))
    (src / "2019" / "summer" / "b.PNG").write_bytes(solid((1, 2, 3), fmt="PNG"))
    (src / "2019" / "summer" / "copy-of-a.jpeg").write_bytes(unique_jpeg(1))
    (src / "broken.jpg").write_bytes(b"\xff\xd8 nope")
    (src / "notes.txt").write_text("ignored: not an image extension")
    (src / ".hidden.jpg").write_bytes(unique_jpeg(5))
    return src


def test_ingest_counts_and_imports(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FRAME_DIR", str(tmp_path))
    src = setup_tree(tmp_path)
    assert ingest.main([str(src), "--from", "Grant"]) == 0
    out = capsys.readouterr()
    assert "Added 2, skipped 1 duplicate(s), 1 failed." in out.out
    assert "broken.jpg" in out.err
    doc = json.loads((tmp_path / "www" / "photos.json").read_text())
    assert doc["count"] == 2 and {p["from"] for p in doc["photos"]} == {"Grant"}

    assert ingest.main([str(src / "2019")]) == 0  # second run: all duplicates
    assert "Added 0, skipped 3 duplicate(s), 0 failed." in capsys.readouterr().out


def test_ingest_dry_run_changes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FRAME_DIR", str(tmp_path))
    src = setup_tree(tmp_path)
    assert ingest.main(["--dry-run", str(src)]) == 0
    assert "Dry run: would have added 2, skipped 1 duplicate(s), 1 failed." in capsys.readouterr().out
    assert not (tmp_path / "www" / "photos.json").exists()
    assert not list((tmp_path / "www").rglob("*.jpg")) if (tmp_path / "www").exists() else True


def test_ingest_single_file_and_missing_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FRAME_DIR", str(tmp_path))
    f = tmp_path / "one.jpg"
    f.write_bytes(unique_jpeg(3))
    assert ingest.main([str(f), str(tmp_path / "nope.jpg")]) == 0
    assert "Added 1, skipped 0 duplicate(s), 1 failed." in capsys.readouterr().out
