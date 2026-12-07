import sys
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

LOCKED = pikepdf.Permissions(extract=False, modify_other=False, modify_annotation=False,
                             modify_form=False, modify_assembly=False, print_highres=False, print_lowres=False)


def _base(pages: int = 3, rotate: int = 0, inherit_resources: bool = False) -> pikepdf.Pdf:
    pdf = pikepdf.new()
    font = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica)
    for i in range(pages):
        pdf.add_blank_page(page_size=(612, 792))
        page = pdf.pages[-1]
        if inherit_resources:
            if "/Resources" in page.obj:
                del page.obj["/Resources"]
        else:
            page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        page.Contents = pdf.make_stream(f"BT /F1 24 Tf 72 700 Td (Sheet S-{101 + i}) Tj ET".encode())
        if rotate:
            page.Rotate = rotate
    if inherit_resources:
        pdf.Root.Pages.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    return pdf


def _form(pdf: pikepdf.Pdf, bbox, content: bytes, matrix=None, resources=None) -> pikepdf.Stream:
    form = pdf.make_stream(content)
    form.Type, form.Subtype, form.BBox = Name.XObject, Name.Form, Array(bbox)
    if matrix:
        form.Matrix = Array(matrix)
    form.Resources = resources or Dictionary()
    return form


def _acroform(pdf: pikepdf.Pdf) -> pikepdf.Object:
    if "/AcroForm" not in pdf.Root:
        pdf.Root.AcroForm = Dictionary(Fields=Array(), SigFlags=3)
    return pdf.Root.AcroForm


def _sign(pdf: pikepdf.Pdf, page_index: int, rect, signer: str = "Jordan Reyes",
          rotated: bool = False, certify: bool = False, flags: int = 132) -> pikepdf.Object:
    """Add a signed signature field shaped like the ones real signing tools write.
    The cryptography is a placeholder: PDFu never checks it, only finds and flattens it."""
    page = pdf.pages[page_index]
    value = Dictionary(
        Type=Name.Sig, Filter=Name("/Adobe.PPKLite"), SubFilter=Name("/adbe.pkcs7.detached"),
        Name=pikepdf.String(signer), M=pikepdf.String("D:20261113091232-06'00'"),
        ByteRange=Array([0, 100, 200, 100]), Contents=pikepdf.String(b"\x30\x82" + b"\x00" * 62),
    )
    if certify:
        value.Reference = Array([Dictionary(Type=Name.SigRef, TransformMethod=Name.DocMDP,
                                            TransformParams=Dictionary(Type=Name.TransformParams, P=2))])
    value = pdf.make_indirect(value)
    widget = Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Sig, T=pikepdf.String(f"Signature{page_index}"),
                        Rect=Array(rect), F=flags, P=page.obj, V=value)
    w, h = abs(rect[2] - rect[0]), abs(rect[3] - rect[1])
    if w and h:
        # A signature stroke, drawn in the appearance's own space; rotated like
        # the appearance on a page with /Rotate 270 when asked.
        bw, bh = (h, w) if rotated else (w, h)
        stroke = (f"0 0 0 RG 3 w 1 J 4 {bh * 0.2:.1f} m {bw * 0.3:.1f} {bh * 1.1:.1f} "
                  f"{bw * 0.6:.1f} {-bh * 0.2:.1f} {bw - 4:.1f} {bh * 0.8:.1f} c S "
                  f"0 0 1 rg {bw * 0.1:.1f} {bh * 0.1:.1f} {bw * 0.2:.1f} {bh * 0.15:.1f} re f").encode()
        widget.AP = Dictionary(N=_form(pdf, [0, 0, bw, bh], stroke, [0, -1, 1, 0, 0, 0] if rotated else None))
    widget = pdf.make_indirect(widget)
    page.obj.Annots = Array(list(page.obj.get("/Annots", [])) + [widget])
    _acroform(pdf).Fields.append(widget)
    if certify:
        pdf.Root.Perms = Dictionary(DocMDP=value)
    return widget


def _blank_signature_field(pdf: pikepdf.Pdf, page_index: int, rect) -> None:
    page = pdf.pages[page_index]
    widget = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Sig, T=pikepdf.String("SignHere"),
                                          Rect=Array(rect), F=4, P=page.obj))
    page.obj.Annots = Array(list(page.obj.get("/Annots", [])) + [widget])
    acro = _acroform(pdf)
    acro.Fields.append(widget)
    acro.SigFlags = 1


def _seal_markup(pdf: pikepdf.Pdf, page_index: int, rect) -> None:
    """A semi-transparent "PE seal" placed as a markup, the way Bluebeam saves image markups."""
    page = pdf.pages[page_index]
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    gs = Dictionary(GS1=Dictionary(Type=Name.ExtGState, ca=0.5, CA=0.5))
    seal = _form(pdf, [0, 0, w, h], f"/GS1 gs 0.8 0 0 rg 0 0 {w} {h} re f".encode(), resources=Dictionary(ExtGState=gs))
    annot = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Square, Rect=Array(rect), F=4,
                                         T=pikepdf.String("reviewer"), AP=Dictionary(N=seal)))
    page.obj.Annots = Array(list(page.obj.get("/Annots", [])) + [annot])


@pytest.fixture
def pdfs(tmp_path: Path) -> dict:
    d = tmp_path / "2026 Warehouse Addition"
    d.mkdir()
    files = {}
    with _base() as p:
        files["locked"] = d / "S-101 Foundation Plan.pdf"
        p.save(files["locked"], encryption=pikepdf.Encryption(owner="x9", user="", allow=LOCKED))
    with _base() as p:
        files["password"] = d / "S-201 Framing Plan.pdf"
        p.save(files["password"], encryption=pikepdf.Encryption(owner="x9", user="steel2026", allow=LOCKED))
    with _base() as p:
        files["password2"] = d / "S-202 Roof Framing Plan.pdf"
        p.save(files["password2"], encryption=pikepdf.Encryption(owner="x9", user="steel2026", allow=LOCKED))
    with _base(1) as p:
        files["clean"] = d / "A-101 Floor Plan.pdf"
        p.save(files["clean"])
    with _base(1) as p:
        _sign(p, 0, [0, 0, 0, 0], certify=True)                     # invisible certification signature
        files["sealed"] = d / "S-001 General Notes (sealed).pdf"
        p.save(files["sealed"])
    with _base(2) as p:
        _sign(p, 0, [0, 0, 0, 0], certify=True)
        files["sealed_locked"] = d / "S-301 Connection Details (sealed).pdf"
        p.save(files["sealed_locked"], encryption=pikepdf.Encryption(owner="x9", user="", allow=LOCKED))
    with _base(2) as p:
        _seal_markup(p, 0, [60, 60, 160, 160])                      # a markup away from the signature
        _sign(p, 0, [400, 80, 540, 140])
        _blank_signature_field(p, 1, [400, 80, 540, 140])            # "sign here" box, still empty
        files["signed"] = d / "S-401 Steel Details (signed).pdf"
        p.save(files["signed"])
    with _base(1, rotate=270) as p:
        _seal_markup(p, 0, [380, 60, 480, 200])                      # seal markup UNDER the signature
        _sign(p, 0, [400, 80, 460, 220], rotated=True)
        files["signed_over_markup"] = d / "C1 Cover Page (signed).pdf"
        p.save(files["signed_over_markup"])
    with _base(1, inherit_resources=True) as p:
        _sign(p, 0, [400, 80, 540, 140])
        files["signed_inherited"] = d / "S-501 Inherited Resources (signed).pdf"
        p.save(files["signed_inherited"])
    with _base(1) as p:
        _blank_signature_field(p, 0, [400, 80, 540, 140])
        files["blank_field"] = d / "A-201 Unsigned Form.pdf"
        p.save(files["blank_field"])
    files["broken"] = d / "Bad download.pdf"
    files["broken"].write_bytes(b"<html>Session expired</html>")
    files["text"] = d / "Transmittal.txt"
    files["text"].write_text("not a pdf")
    files["dir"] = d
    return files
