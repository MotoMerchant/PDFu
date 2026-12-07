"""
Digital signatures: find them, and flatten them into plain page content.

A signed PDF isn't encrypted, but PDF viewers block editing and page
assembly on it, because any change would break the signature. Flattening
removes that block without changing how the pages look:

* Each signed signature field's visible appearance (the signature graphic
  you see on the sheet) is painted onto its page as ordinary page content, in
  exactly the place, size and rotation the viewer drew it.
* Page content is drawn under every annotation. So if a markup sits under the
  signature (a PE seal placed as an image markup, say), or the signature is
  set to show on screen but not print, painting it into the page would change
  how the sheet looks. Then the same appearance is kept instead as a locked,
  read-only stamp annotation in the signature's place in the stacking order.
* The signature field, its signature data, the certification (DocMDP) and
  usage-rights (UR3) entries, the document security store (DSS) and the
  "signed / append only" flags are removed.

Empty (unsigned) signature fields are left alone, so a copy can still be
signed. Every other annotation and form field is left exactly as it was.
Nothing is re-rendered: the appearance is the original vector/image content,
drawn with the same transform the PDF specification gives viewers
(ISO 32000-1, 12.5.5).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pikepdf
from pikepdf import Array, Dictionary, Name

_MAX_DEPTH = 32         # guards against loops in broken /Parent and /Kids chains
_HIDDEN = 2             # annotation flags (ISO 32000-1, 12.5.3)
_PRINT = 4
_NOVIEW = 32
_READONLY = 64
_LOCKED = 128
_LOCKED_CONTENTS = 512


@dataclass
class SignatureReport:
    signatures: int = 0                     # signed signature fields
    signers: list[str] = field(default_factory=list)
    certified: bool = False                 # has a certification (DocMDP) signature

    @property
    def signed(self) -> bool:
        return self.signatures > 0 or self.certified


@dataclass
class _SigField:
    field: pikepdf.Object                   # the terminal field dictionary
    widgets: list[pikepdf.Object]           # its widget annotations
    value: pikepdf.Object | None            # the /V signature dictionary (None = unsigned)


def _inherited(obj: pikepdf.Object, key: str):
    node, depth = obj, 0
    while node is not None and depth < _MAX_DEPTH:
        if key in node:
            return node[key]
        node = node.get("/Parent")
        depth += 1
    return None


def _is_widget(obj: pikepdf.Object) -> bool:
    return obj.get("/Subtype") == Name.Widget or ("/Rect" in obj and "/T" not in obj)


def _terminal_fields(acro: pikepdf.Object):
    """Yield every terminal field in the AcroForm tree, each once."""
    seen: set[tuple[int, int]] = set()
    stack = [(f, 0) for f in acro.get("/Fields", [])]
    while stack:
        node, depth = stack.pop()
        if not isinstance(node, Dictionary) or depth > _MAX_DEPTH:
            continue
        key = node.objgen
        if key != (0, 0):
            if key in seen:
                continue
            seen.add(key)
        kids = [k for k in node.get("/Kids", []) if isinstance(k, Dictionary)]
        child_fields = [k for k in kids if "/T" in k or "/Kids" in k]
        if child_fields:
            stack.extend((k, depth + 1) for k in child_fields)
        else:
            yield node


def _signature_fields(pdf: pikepdf.Pdf) -> list[_SigField]:
    found: list[_SigField] = []
    known: set[tuple[int, int]] = set()
    acro = pdf.Root.get("/AcroForm")
    if isinstance(acro, Dictionary):
        for node in _terminal_fields(acro):
            if _inherited(node, "/FT") != Name.Sig:
                continue
            widgets = [k for k in node.get("/Kids", []) if isinstance(k, Dictionary)]
            if not widgets and _is_widget(node):
                widgets = [node]
            value = _inherited(node, "/V")
            found.append(_SigField(node, widgets, value if isinstance(value, Dictionary) else None))
            known.update(w.objgen for w in widgets)
            known.add(node.objgen)
    # Signature widgets that sit on a page but are missing from the form tree.
    for page in pdf.pages:
        for annot in page.obj.get("/Annots", []):
            if (isinstance(annot, Dictionary) and annot.objgen not in known
                    and annot.get("/Subtype") == Name.Widget and _inherited(annot, "/FT") == Name.Sig):
                value = _inherited(annot, "/V")
                found.append(_SigField(annot, [annot], value if isinstance(value, Dictionary) else None))
                known.add(annot.objgen)
    return found


def _has_docmdp(pdf: pikepdf.Pdf, fields: list[_SigField]) -> bool:
    perms = pdf.Root.get("/Perms")
    if isinstance(perms, Dictionary) and "/DocMDP" in perms:
        return True
    for f in fields:
        for ref in (f.value.get("/Reference", []) if f.value is not None else []):
            if isinstance(ref, Dictionary) and ref.get("/TransformMethod") == Name.DocMDP:
                return True
    return False


def inspect_signatures(pdf: pikepdf.Pdf) -> SignatureReport:
    """Report the document's digital signatures. Never raises on odd structures."""
    try:
        fields = _signature_fields(pdf)
        signed = [f for f in fields if f.value is not None]
        signers = []
        for f in signed:
            name = str(f.value.get("/Name", "")).strip()
            if name and name not in signers:
                signers.append(name)
        return SignatureReport(len(signed), signers, _has_docmdp(pdf, fields))
    except Exception:  # malformed form trees: report "not signed" rather than fail the load
        return SignatureReport()


# --------------------------------------------------------------- flattening
def _apply(m: list[float], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _appearance(widget: pikepdf.Object) -> pikepdf.Object | None:
    ap = widget.get("/AP")
    if not isinstance(ap, Dictionary):
        return None
    normal = ap.get("/N")
    if isinstance(normal, Dictionary) and not isinstance(normal, pikepdf.Stream):
        normal = normal.get(widget.get("/AS", Name.Off))       # appearance states
    return normal if isinstance(normal, pikepdf.Stream) else None


def _placement(widget: pikepdf.Object, form: pikepdf.Stream) -> list[float] | None:
    """The cm matrix that puts the form where a viewer draws the widget (12.5.5)."""
    try:
        bbox = [float(v) for v in form.BBox]
        rect = [float(v) for v in widget.Rect]
        matrix = [float(v) for v in form.get("/Matrix", [1, 0, 0, 1, 0, 0])]
    except Exception:
        return None
    corners = [_apply(matrix, x, y) for x in (bbox[0], bbox[2]) for y in (bbox[1], bbox[3])]
    tx0, tx1 = min(p[0] for p in corners), max(p[0] for p in corners)
    ty0, ty1 = min(p[1] for p in corners), max(p[1] for p in corners)
    rx0, rx1 = sorted((rect[0], rect[2]))
    ry0, ry1 = sorted((rect[1], rect[3]))
    if tx1 - tx0 <= 0 or ty1 - ty0 <= 0 or rx1 - rx0 <= 0 or ry1 - ry0 <= 0:
        return None                                              # invisible signature
    sx, sy = (rx1 - rx0) / (tx1 - tx0), (ry1 - ry0) / (ty1 - ty0)
    return [sx, 0, 0, sy, rx0 - tx0 * sx, ry0 - ty0 * sy]


def _rect(annot: pikepdf.Object) -> tuple[float, float, float, float] | None:
    try:
        x0, y0, x1, y1 = (float(v) for v in annot.Rect)
    except Exception:
        return None
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _overlaps(a, b) -> bool:
    return a is not None and b is not None and a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _drawn(annot: pikepdf.Object) -> bool:
    """Could this annotation put pixels on the page?"""
    return (annot.get("/Subtype") != Name.Popup
            and not int(annot.get("/F", 0)) & (_HIDDEN | _NOVIEW))


def _stamp(pdf: pikepdf.Pdf, page: pikepdf.Page, widget: pikepdf.Object, form: pikepdf.Stream) -> pikepdf.Object:
    """A locked, read-only stamp that draws exactly what the signature widget drew."""
    flags = (int(widget.get("/F", 0)) & _PRINT) | _READONLY | _LOCKED | _LOCKED_CONTENTS
    stamp = Dictionary(
        Type=Name.Annot, Subtype=Name.Stamp, Rect=widget.Rect, F=flags,
        AP=Dictionary(N=form), P=page.obj, NM=pikepdf.String("PDFu flattened signature"),
    )
    if "/OC" in widget:
        stamp.OC = widget.OC                         # stays on the same layer
    return pdf.make_indirect(stamp)


def _own_xobjects(page: pikepdf.Page) -> pikepdf.Object:
    """The page's own /Resources /XObject dict, safe to add to without touching other pages."""
    obj = page.obj
    res = obj.get("/Resources")
    if res is None:
        res = _inherited(obj, "/Resources")          # inherited from the page tree
    res = Dictionary({k: v for k, v in res.items()}) if isinstance(res, Dictionary) else Dictionary()
    obj.Resources = res
    xobj = res.get("/XObject")
    res.XObject = Dictionary({k: v for k, v in xobj.items()}) if isinstance(xobj, Dictionary) else Dictionary()
    return res.XObject


def _prune(fields: pikepdf.Object, drop: set[tuple[int, int]], depth: int = 0) -> Array:
    kept = Array()
    for f in fields:
        if not isinstance(f, Dictionary):
            kept.append(f)
            continue
        if f.objgen in drop and f.objgen != (0, 0):
            continue
        if "/Kids" in f and depth < _MAX_DEPTH:
            kids = _prune(f.Kids, drop, depth + 1)
            if len(kids) == 0 and len(f.Kids) > 0:
                continue                             # every child was removed
            f.Kids = kids
        kept.append(f)
    return kept


def flatten_signatures(pdf: pikepdf.Pdf) -> int:
    """
    Flatten every signed signature: its appearance becomes plain page content,
    or a locked stamp annotation where page content would draw it differently
    (a markup underneath, screen-only, or tied to a layer). Returns how many
    signatures were flattened. Only edits ``pdf`` in memory; the caller saves it.
    """
    fields = _signature_fields(pdf)
    signed = [f for f in fields if f.value is not None]
    widget_ids = {w.objgen for f in signed for w in f.widgets}

    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        draws: list[bytes] = []
        kept = Array()
        below: list = []        # rects of earlier annotations that stay annotations
        xobjects = None
        changed = False
        for annot in annots:
            if not isinstance(annot, Dictionary) or annot.objgen not in widget_ids:
                kept.append(annot)
                if isinstance(annot, Dictionary) and _drawn(annot):
                    below.append(_rect(annot))
                continue
            changed = True                           # this widget leaves the page either way
            if not _drawn(annot):
                continue
            form = _appearance(annot)
            cm = _placement(annot, form) if form is not None else None
            if cm is None:
                continue
            if "/Subtype" not in form:
                form.Type, form.Subtype = Name.XObject, Name.Form
            rect = _rect(annot)
            if (not int(annot.get("/F", 0)) & _PRINT or "/OC" in annot
                    or any(_overlaps(rect, r) for r in below)):
                kept.append(_stamp(pdf, page, annot, form))   # keeps its place in the stacking order
                below.append(rect)
                continue
            if xobjects is None:
                xobjects = _own_xobjects(page)
            n = len(draws)
            name = f"/PDFuSig{n}"
            while name in xobjects:
                n += 1
                name = f"/PDFuSig{n}"
            xobjects[name] = form
            draws.append(("q %s cm %s Do Q\n" % (" ".join(f"{v:.6f}" for v in cm), name)).encode())
        if changed:
            if len(kept):
                page.obj.Annots = kept
            else:
                del page.obj["/Annots"]
        if draws:
            # Wrap the existing content so its graphics state can't leak into ours.
            page.contents_add(pdf.make_stream(b"q\n"), prepend=True)
            page.contents_add(pdf.make_stream(b"\nQ\n" + b"".join(draws)))

    acro = pdf.Root.get("/AcroForm")
    if isinstance(acro, Dictionary):
        drop = widget_ids | {f.field.objgen for f in signed}
        if "/Fields" in acro:
            acro.Fields = _prune(acro.Fields, drop)
        unsigned_left = any(f.value is None for f in fields)
        if unsigned_left:
            acro.SigFlags = 1                        # SignaturesExist, no AppendOnly
        elif "/SigFlags" in acro:
            del acro["/SigFlags"]

    perms = pdf.Root.get("/Perms")
    if isinstance(perms, Dictionary):
        for key in ("/DocMDP", "/UR3", "/UR"):
            if key in perms:
                del perms[key]
        if len(perms.keys()) == 0:
            del pdf.Root["/Perms"]
    if "/DSS" in pdf.Root:                           # validation data for the removed signatures
        del pdf.Root["/DSS"]
    return len(signed)


def drop_usage_rights(pdf: pikepdf.Pdf) -> None:
    """Remove Adobe Reader usage rights (UR3). Any rewrite invalidates them, and
    Reader then warns that the document was changed."""
    perms = pdf.Root.get("/Perms")
    if isinstance(perms, Dictionary):
        for key in ("/UR3", "/UR"):
            if key in perms:
                del perms[key]
        if len(perms.keys()) == 0:
            del pdf.Root["/Perms"]
