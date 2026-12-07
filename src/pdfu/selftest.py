"""
``PDFu.exe --selftest REPORT`` checks a finished build without showing a window.

build.bat runs it right after packaging. It proves that the bundled qpdf
engine really unlocks a PDF, that the UI files were packaged, and (on Windows)
that pywebview's .NET bridge loads. The report's first line is ``OK`` or
``FAIL``; details follow.
"""

from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path


def _check_engine(lines: list[str]) -> None:
    import pikepdf

    from . import engine

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "Selftest Drawing.pdf"
        pdf = pikepdf.new()
        pdf.add_blank_page(page_size=(612, 792))
        locked = pikepdf.Permissions(extract=False, modify_other=False, print_highres=False, print_lowres=False)
        pdf.save(src, encryption=pikepdf.Encryption(owner="selftest-owner", user="", allow=locked))
        before = src.read_bytes()

        info, _ = engine.inspect_pdf(src)
        assert info.status == engine.LOCKED and not info.can_print, "inspect did not see the restrictions"
        result = engine.unlock_pdf(src)
        assert result.outcome == engine.UNLOCKED and result.output is not None, "no copy written"
        assert result.output.name == "Selftest Drawing_Unlocked.pdf", result.output.name
        with pikepdf.open(result.output) as out:
            assert not out.is_encrypted, "copy is still encrypted"
            assert len(out.pages) == 1, "page count changed"
        assert src.read_bytes() == before, "original was modified"

        # A signed (not encrypted) drawing: counts as locked, and unlocking flattens the signature.
        signed = Path(tmp) / "Selftest Signed.pdf"
        pdf = pikepdf.new()
        pdf.add_blank_page(page_size=(612, 792))
        page = pdf.pages[0]
        look = pdf.make_stream(b"0 0 0 RG 2 w 5 5 m 95 35 l S")
        look.Type, look.Subtype, look.BBox = pikepdf.Name.XObject, pikepdf.Name.Form, [0, 0, 100, 40]
        value = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Sig, Name=pikepdf.String("Selftest")))
        widget = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget, FT=pikepdf.Name.Sig, T=pikepdf.String("Sig"),
            Rect=[400, 80, 500, 120], F=4, P=page.obj, V=value, AP=pikepdf.Dictionary(N=look)))
        page.obj.Annots = pikepdf.Array([widget])
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([widget]), SigFlags=3)
        pdf.save(signed)

        info, _ = engine.inspect_pdf(signed)
        assert info.status == engine.LOCKED and info.signed and not info.encrypted, "signature not detected"
        result = engine.unlock_pdf(signed)
        assert result.signatures_removed == 1, "signature not flattened"
        with pikepdf.open(result.output) as out:
            assert "/SigFlags" not in out.Root.AcroForm and "/Annots" not in out.pages[0].obj, "signature left behind"
    lines.append(f"engine: pikepdf {engine.pikepdf_version()}, qpdf {engine.qpdf_version()} - unlock + flatten OK")


def _check_ui(lines: list[str]) -> None:
    from .app import resource_dir

    ui = resource_dir() / "ui"
    needed = ["index.html", "css/pdfu.css", "js/app.js", "js/drive.js", "js/screens.js", "js/bridge.js",
              "fonts/permanent-marker-latin-400-normal.woff2"]
    missing = [n for n in needed if not (ui / n).is_file()]
    assert not missing, f"UI files missing from the build: {missing}"
    lines.append(f"ui: {len(needed)} key files present")


def _check_webview(lines: list[str]) -> None:
    import webview  # noqa: F401

    lines.append(f"pywebview: {getattr(webview, '__version__', 'imported')}")
    if sys.platform.startswith("win"):
        import clr  # noqa: F401  - pythonnet, the .NET bridge WinForms/WebView2 needs

        from webview.platforms import winforms

        lines.append(f"webview renderer on this PC: {winforms.renderer}")


def run(report_path: str) -> int:
    lines: list[str] = []
    ok = True
    for check in (_check_engine, _check_ui, _check_webview):
        try:
            check(lines)
        except Exception:
            ok = False
            lines.append(f"{check.__name__} FAILED:\n{traceback.format_exc()}")
    text = ("OK" if ok else "FAIL") + "\n" + "\n".join(lines) + "\n"
    try:
        Path(report_path).write_text(text, encoding="utf-8")
    except OSError:
        pass
    try:
        print(text)
    except Exception:
        pass
    return 0 if ok else 1
