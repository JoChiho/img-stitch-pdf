# -*- coding: utf-8 -*-
from __future__ import annotations

import sys
from pathlib import Path

import pytest

import main


def test_powershell_unicode_literal_is_ascii_and_roundtrips():
    text = main.SHORTCUT_DESCRIPTION
    expr = main.powershell_unicode_literal(text)
    assert expr.isascii()
    assert "图片" not in expr
    # Reconstruct the string the same way PowerShell would: [char]0xXXXX
    assert expr.startswith("(-join ((")
    assert "| ForEach-Object { [char]$_ }))" in expr
    inner = expr[len("(-join (("):].split(")", 1)[0]
    cps = [int(part.strip(), 16) for part in inner.split(",") if part.strip()]
    assert "".join(chr(c) for c in cps) == text
    for ch in text:
        assert f"0x{ord(ch):04X}" in expr


def test_powershell_unicode_literal_empty():
    assert main.powershell_unicode_literal("") == '""'


def test_shortcut_targets_app_matches_main_py_in_arguments(tmp_path: Path):
    project = tmp_path / "img-stitch-pdf"
    project.mkdir()
    main_py = project / "main.py"
    main_py.write_text("# dummy\n", encoding="utf-8")
    args = f'"{main_py}"'
    assert main.shortcut_targets_app(args, str(project), main_py, project)
    assert main.shortcut_targets_app(
        '"D:\\workspace\\king\\other\\main.py"',
        str(project),
        main_py,
        project,
    ) is False
    # 工作目录对本项目、参数里是相对的 main.py
    assert main.shortcut_targets_app("main.py", str(project), main_py, project)


def test_shortcut_description_is_clean_chinese():
    assert main.SHORTCUT_DESCRIPTION == "图片转 PDF 工具箱"
    assert "\ufffd" not in main.SHORTCUT_DESCRIPTION
    assert "鍥" not in main.SHORTCUT_DESCRIPTION
    assert "鍒" not in main.SHORTCUT_DESCRIPTION


def test_app_icon_path_constant_points_under_project():
    assert main.APP_ICON_PATH == main.PROJECT_DIR / "assets" / "app.ico"
    assert main.APP_USER_MODEL_ID == "JoChiho.ImgStitchPDF"


def test_set_app_user_model_id_does_not_raise():
    main.set_app_user_model_id()
    main.set_app_user_model_id("JoChiho.ImgStitchPDF.Test")


def test_apply_window_icon_missing_file_is_safe(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(main, "APP_ICON_PATH", tmp_path / "no-such.ico")

    class Dummy:
        def iconbitmap(self, *args, **kwargs):
            raise AssertionError("不应在图标文件缺失时调用 iconbitmap")

        def iconphoto(self, *args, **kwargs):
            raise AssertionError("不应在图标文件缺失时调用 iconphoto")

    main.apply_window_icon(Dummy())
    main.apply_window_icon(None)


def test_default_shortcut_name_and_icon_file():
    assert main.DEFAULT_SHORTCUT_NAME.endswith(".lnk")
    assert main.APP_ICON_PATH.is_file(), f"缺少图标文件：{main.APP_ICON_PATH}"
    assert main.APP_ICON_PATH.stat().st_size > 1024


@pytest.mark.skipif(sys.platform != "win32", reason="Windows .lnk only")
def test_write_and_read_shortcut_preserves_chinese_description(tmp_path: Path):
    lnk = tmp_path / "sample.lnk"
    pythonw = main.find_pythonw()
    main_py = main.PROJECT_DIR / "main.py"
    main.write_windows_shortcut(
        lnk,
        target=pythonw,
        arguments=f'"{main_py}"',
        working_directory=main.PROJECT_DIR,
        description=main.SHORTCUT_DESCRIPTION,
        icon_path=main.APP_ICON_PATH if main.APP_ICON_PATH.is_file() else None,
    )
    assert lnk.is_file()
    props = main._read_shortcut_props(lnk)
    assert props["Description"] == main.SHORTCUT_DESCRIPTION
    assert "鍥" not in props["Description"]
    assert "\ufffd" not in props["Description"]
    assert "main.py" in props["Arguments"]
    if main.APP_ICON_PATH.is_file():
        assert "app.ico" in props["IconLocation"].replace("/", "\\")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows .lnk only")
def test_create_desktop_shortcut_updates_existing_without_renaming(tmp_path: Path):
    """用户已改名的快捷方式应就地更新，不要再另建一个新文件。"""
    existing = tmp_path / "PDF.lnk"
    pythonw = main.find_pythonw()
    main_py = main.PROJECT_DIR / "main.py"
    main.write_windows_shortcut(
        existing,
        target=pythonw,
        arguments=f'"{main_py}"',
        working_directory=main.PROJECT_DIR,
        description="old",
        icon_path=None,
    )
    result = main.create_desktop_shortcut(
        main.PROJECT_DIR, desktop_dir=tmp_path, appearance_only=True
    )
    assert result == existing
    assert existing.is_file()
    assert not (tmp_path / main.DEFAULT_SHORTCUT_NAME).exists()
    props = main._read_shortcut_props(existing)
    assert props["Description"] == main.SHORTCUT_DESCRIPTION
    assert existing.name == "PDF.lnk"
