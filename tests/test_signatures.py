"""Signed and certified PDFs: treated as locked, flattened on unlock, and the copy looks the same."""

import hashlib

import pikepdf
import pytest

from pdfu import engine
from pdfu.signatures import inspect_signatures

READONLY, LOCKED, PRINT = 64, 128, 4


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sig_objects(pdf):
    return [o for o in pdf.objects if isinstance(o, pikepdf.Dictionary) and o.get("/Type") == "/Sig"]


def steps_of(src, **kw):
    seen = []
    engine.unlock_pdf(src, progress=lambda pct, step: seen.append(step) if not seen or seen[-1] != step else None, **kw)
    return seen


def test_signed_pdf_counts_as_locked(pdfs):
    info, _ = engine.inspect_pdf(pdfs["signed"])
    assert info.status == engine.LOCKED and not info.encrypted
    assert info.signed and not info.certified and info.signatures == 1 and info.signers == ["Jordan Reyes"]
    assert (info.can_print, info.can_copy, info.can_edit) == (True, True, False)


def test_unlock_flattens_signature_and_keeps_everything_else(pdfs):
    src = pdfs["signed"]
    before = sha(src)
    result = engine.unlock_pdf(src)
    assert result.outcome == engine.UNLOCKED and result.signatures_removed == 1 and not result.decrypted
    assert result.output.name == "S-401 Steel Details (signed)_Unlocked.pdf"
    assert sha(src) == before
    with pikepdf.open(result.output) as out:
        assert not sig_objects(out)
        page = out.pages[0]
        assert [str(a.Subtype) for a in page.Annots] == ["/Square"]          # the markup stays a markup
        assert any(str(k).startswith("/PDFuSig") for k in page.Resources.XObject.keys())
        assert b"Sheet S-101" in b"".join(c.read_bytes() for c in page.obj.Contents)
        # the empty "sign here" field on sheet 2 is still there and still signable
        fields = list(out.Root.AcroForm.Fields)
        assert [str(f.T) for f in fields] == ["SignHere"] and "/V" not in fields[0]
        assert int(out.Root.AcroForm.SigFlags) == 1                          # no AppendOnly
    info, _ = engine.inspect_pdf(result.output)
    assert info.status == engine.NOT_ENCRYPTED and info.can_edit and not info.signed


def test_signature_over_a_markup_becomes_a_locked_stamp(pdfs):
    result = engine.unlock_pdf(pdfs["signed_over_markup"])
    with pikepdf.open(result.output) as out:
        annots = list(out.pages[0].Annots)
        assert [str(a.Subtype) for a in annots] == ["/Square", "/Stamp"]     # same stacking order
        flags = int(annots[1].F)
        assert flags & READONLY and flags & LOCKED and flags & PRINT
        assert not sig_objects(out) and "/SigFlags" not in out.Root.AcroForm


def test_certified_and_encrypted_gets_both(pdfs):
    info, _ = engine.inspect_pdf(pdfs["sealed_locked"])
    assert info.status == engine.LOCKED and info.encrypted and info.certified and info.signed
    result = engine.unlock_pdf(pdfs["sealed_locked"])
    assert result.decrypted and result.signatures_removed == 1 and result.certified
    with pikepdf.open(result.output) as out:
        assert not out.is_encrypted and "/Perms" not in out.Root and not sig_objects(out)
        assert len(out.pages) == 2


def test_certified_without_encryption(pdfs):
    info, _ = engine.inspect_pdf(pdfs["sealed"])
    assert info.status == engine.LOCKED and not info.encrypted and info.certified and not info.can_edit
    result = engine.unlock_pdf(pdfs["sealed"])
    with pikepdf.open(result.output) as out:
        assert "/Perms" not in out.Root and not inspect_signatures(out).signed


def test_empty_signature_field_is_not_a_lock(pdfs):
    info, _ = engine.inspect_pdf(pdfs["blank_field"])
    assert info.status == engine.NOT_ENCRYPTED and not info.signed and info.can_edit
    assert engine.unlock_pdf(pdfs["blank_field"]).outcome == engine.NOT_ENCRYPTED


def test_inherited_page_resources_survive(pdfs):
    result = engine.unlock_pdf(pdfs["signed_inherited"])
    with pikepdf.open(result.output) as out:
        res = out.pages[0].Resources
        assert "/F1" in res.Font                                            # text font not lost
        assert any(str(k).startswith("/PDFuSig") for k in res.XObject.keys())


def test_progress_steps_for_signed_files(pdfs):
    assert steps_of(pdfs["signed"]) == ["open", "signed", "signatures", "writing", "done"]
    assert steps_of(pdfs["sealed_locked"]) == ["open", "restrictions", "clearing", "signatures", "writing", "done"]


# ------------------------------------------------------------- looks the same
pdfium = pytest.importorskip("pypdfium2", reason="pypdfium2 renders pages for the pixel checks")


def render(path, scale=2.0):
    doc = pdfium.PdfDocument(str(path))
    doc.init_forms()                          # draw form widgets (signatures) too
    try:
        return [page.render(scale=scale, may_draw_forms=True).to_pil().convert("RGB").tobytes() for page in doc]
    finally:
        doc.close()


@pytest.mark.parametrize("key", ["signed", "signed_over_markup", "signed_inherited", "sealed_locked"])
def test_copy_is_pixel_identical(pdfs, key):
    password_free_original = pdfs[key]
    result = engine.unlock_pdf(password_free_original)
    before, after = render(password_free_original), render(result.output)
    assert len(before) == len(after)
    for i, (a, b) in enumerate(zip(before, after)):
        assert a == b, f"page {i + 1} of {key} renders differently"
