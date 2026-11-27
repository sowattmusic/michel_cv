"""Fabrique la version Word (.docx) de chaque CV à partir de son HTML.

Usage, depuis la racine du dépôt :
    python3 tools/make_cv_docx.py                 # tous les CV de renders/CV/
    python3 tools/make_cv_docx.py renders/CV/ingeson
Prérequis : pip install python-docx beautifulsoup4 pillow

Le Word reprend la mise en page du HTML : bandeau bleu (photo fondue à droite),
corps en deux colonnes (colonne latérale teintée), pied de page « 1 / 2 ».
Police Arial (Archivo et Inter ne sont pas installées dans Word).
"""
import glob
import os
import sys

from bs4 import BeautifulSoup, NavigableString, Tag
from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_TAB_ALIGNMENT, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from PIL import Image

INK, INK2, MUTED = "15171C", "3A3F4A", "6B7180"
LINE, TINT, RED, HERO = "E3E5EA", "F1F4F9", "E8452C", "1B2B45"
ROLE, CONTACT = "C3CDE0", "E6E7EB"
FONT = "Arial"

PAGE_W, PAGE_H = 210, 297
SIDE_W = 62
MAIN_W = PAGE_W - SIDE_W
FOOT_H = 12            # marge du bas réservée au pied de page (mm)
HERO_H = 52            # bandeau : nom + fonction (mm)
CONTACT_H = 11         # bandeau : ligne de contact (mm)
MINI_H = 17            # bandeau de la page 2 (mm)
PHOTO_W = 78


# ---------------------------------------------------------------- outils XML
def rgb(h):
    return RGBColor.from_string(h)


def set_cell_shading(cell, color):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear"); shd.set(qn("w:color"), "auto"); shd.set(qn("w:fill"), color)
    tcPr.append(shd)


def set_cell_margins(cell, top=0, right=0, bottom=0, left=0):
    tcPr = cell._tc.get_or_add_tcPr()
    mar = OxmlElement("w:tcMar")
    for k, v in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        e = OxmlElement(f"w:{k}"); e.set(qn("w:w"), str(int(v * 56.7))); e.set(qn("w:type"), "dxa")
        mar.append(e)
    tcPr.append(mar)


def set_cell_borders(cell, **sides):
    """sides : top/bottom/left/right = (couleur, épaisseur en 1/8 pt)"""
    tcPr = cell._tc.get_or_add_tcPr()
    b = OxmlElement("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        e = OxmlElement(f"w:{side}")
        if side in sides:
            color, sz = sides[side]
            e.set(qn("w:val"), "single"); e.set(qn("w:sz"), str(sz)); e.set(qn("w:color"), color)
        else:
            e.set(qn("w:val"), "nil")
        b.append(e)
    tcPr.append(b)


def set_cell_width(cell, mm):
    cell.width = Mm(mm)


def table_no_borders(table):
    tblPr = table._tbl.tblPr
    b = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{side}"); e.set(qn("w:val"), "nil"); b.append(e)
    tblPr.append(b)
    # marges de cellule par défaut à 0
    mar = OxmlElement("w:tblCellMar")
    for k in ("top", "left", "bottom", "right"):
        e = OxmlElement(f"w:{k}"); e.set(qn("w:w"), "0"); e.set(qn("w:type"), "dxa"); mar.append(e)
    tblPr.append(mar)


def new_table(container, rows, widths):
    t = container.add_table(rows=rows, cols=len(widths))
    t.alignment = WD_TABLE_ALIGNMENT.LEFT
    t.autofit = False
    table_no_borders(t)
    grid = t._tbl.tblGrid
    for gc, w in zip(grid.findall(qn("w:gridCol")), widths):
        gc.set(qn("w:w"), str(int(w * 56.7)))
    for row in t.rows:
        for c, w in zip(row.cells, widths):
            set_cell_width(c, w)
    tblW = t._tbl.tblPr.find(qn("w:tblW"))
    if tblW is None:
        tblW = OxmlElement("w:tblW"); t._tbl.tblPr.append(tblW)
    tblW.set(qn("w:w"), str(int(sum(widths) * 56.7))); tblW.set(qn("w:type"), "dxa")
    return t


def row_height(row, mm, rule=WD_ROW_HEIGHT_RULE.EXACTLY, cant_split=True):
    row.height = Mm(mm); row.height_rule = rule
    if cant_split:
        trPr = row._tr.get_or_add_trPr()
        cs = OxmlElement("w:cantSplit"); trPr.append(cs)


def para_border(p, side, color, sz, space=0):
    pPr = p._p.get_or_add_pPr()
    bdr = pPr.find(qn("w:pBdr"))
    if bdr is None:
        bdr = OxmlElement("w:pBdr"); pPr.append(bdr)
    e = OxmlElement(f"w:{side}")
    e.set(qn("w:val"), "single"); e.set(qn("w:sz"), str(sz)); e.set(qn("w:space"), str(space)); e.set(qn("w:color"), color)
    bdr.append(e)


def fmt(p, before=0, after=0, line=None, align=None, left=None, hanging=None, keep=False):
    pf = p.paragraph_format
    pf.space_before = Pt(before); pf.space_after = Pt(after)
    if line:
        pf.line_spacing = Pt(line); pf.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
    else:
        pf.line_spacing = 1.0
    if align is not None:
        pf.alignment = align
    if left is not None:
        pf.left_indent = Mm(left)
    if hanging is not None:
        pf.first_line_indent = Mm(-hanging)
    if keep:
        pf.keep_with_next = True
    return p


def run(p, text, size=9, color=INK2, bold=False, italic=False, caps=False, spacing=None):
    r = p.add_run(text)
    f = r.font
    f.name = FONT; f.size = Pt(size); f.color.rgb = rgb(color); f.bold = bold; f.italic = italic
    rPr = r._r.get_or_add_rPr()
    rf = rPr.find(qn("w:rFonts"))
    for a in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rf.set(qn(a), FONT)
    if caps:
        f.all_caps = True
    if spacing:
        sp = OxmlElement("w:spacing"); sp.set(qn("w:val"), str(int(spacing * 20))); rPr.append(sp)
    return r


def run_box(r, fill, border=None):
    rPr = r._r.get_or_add_rPr()
    if border:
        b = OxmlElement("w:bdr")
        b.set(qn("w:val"), "single"); b.set(qn("w:sz"), "4"); b.set(qn("w:space"), "0"); b.set(qn("w:color"), border)
        rPr.append(b)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear"); shd.set(qn("w:color"), "auto"); shd.set(qn("w:fill"), fill)
    rPr.append(shd)


def first_para(cell):
    return cell.paragraphs[0]


def add_para(cell, used):
    """Premier paragraphe de la cellule s'il est encore vide, sinon un nouveau."""
    if not used[0]:
        used[0] = True
        return cell.paragraphs[0]
    return cell.add_paragraph()


def add_field(p, instr, size, color):
    r = run(p, "", size, color)
    fc1 = OxmlElement("w:fldChar"); fc1.set(qn("w:fldCharType"), "begin")
    it = OxmlElement("w:instrText"); it.set(qn("xml:space"), "preserve"); it.text = instr
    fc2 = OxmlElement("w:fldChar"); fc2.set(qn("w:fldCharType"), "separate")
    t = OxmlElement("w:t"); t.text = "1"
    fc3 = OxmlElement("w:fldChar"); fc3.set(qn("w:fldCharType"), "end")
    for e in (fc1, it, fc2, t, fc3):
        r._r.append(e)


# ---------------------------------------------------------------- texte riche
def inline(p, node, size, color, bold=False, strong_color=INK, em_color=None):
    """Ajoute le contenu d'un nœud HTML (texte, <strong>, <b>, <em>, <br>) au paragraphe."""
    for ch in node.children:
        if isinstance(ch, NavigableString):
            t = " ".join(str(ch).split()) if str(ch).strip() else (" " if str(ch) else "")
            if str(ch)[:1].isspace() and t and not t.startswith(" "):
                t = " " + t
            if str(ch)[-1:].isspace() and t and not t.endswith(" "):
                t = t + " "
            if t:
                run(p, t, size, color, bold)
        elif isinstance(ch, Tag):
            if ch.name == "br":
                p.add_run().add_break()
            elif ch.name in ("strong", "b"):
                inline(p, ch, size, strong_color, True, strong_color, em_color)
            elif ch.name == "em":
                inline(p, ch, size, em_color or color, False, strong_color, em_color)
            else:
                inline(p, ch, size, color, bold, strong_color, em_color)


def text_of(node):
    return " ".join(node.get_text(" ").split())


# ---------------------------------------------------------------- blocs
def h2(cell, used, sec_h2, first=False):
    p = add_para(cell, used)
    fmt(p, before=0 if first else 15, after=8, keep=True)
    run(p, "▬▬ ", 6, RED, bold=True)
    for ch in sec_h2.children:
        if isinstance(ch, NavigableString):
            if str(ch).strip():
                run(p, str(ch).strip().upper(), 8, INK, bold=True, spacing=1.3)
        elif ch.name == "span":
            run(p, "  " + text_of(ch).upper(), 8, MUTED, spacing=1.0)


def job(cell, used, j, width, first, compact):
    p0 = add_para(cell, used)  # paragraphe d'ancrage avant le tableau (vide, minuscule)
    fmt(p0, line=None); p0.paragraph_format.line_spacing = Pt(1)
    p0.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    t = new_table(cell, 1, [19 + 4, width - 23])
    c0, c1 = t.rows[0].cells
    pad = 1.6 if compact else 2.8
    for c in (c0, c1):
        set_cell_margins(c, top=0 if first else pad, bottom=pad)
        if not first:
            set_cell_borders(c, top=(LINE, 4))
    set_cell_margins(c0, top=0 if first else pad, bottom=pad, right=4)
    p = first_para(c0); fmt(p)
    run(p, text_of(j.select_one(".when")), 7.8, MUTED, bold=True)
    what = j.select_one(".what")
    p = first_para(c1); fmt(p)
    run(p, text_of(what.h3), 10.2, INK, bold=True)
    if "star" in (j.get("class") or []):
        run(p, " ", 10.2)
        r = run(p, " RÉFÉRENCE INTERNATIONALE ", 6.4, "FFFFFF", bold=True, spacing=0.4)
        run_box(r, RED)
    co = what.select_one(".co")
    if co:
        p = c1.add_paragraph(); fmt(p, before=1 if compact else 1.7, after=2.8 if compact else 4.5)
        inline(p, co, 8.4, RED, bold=True, em_color=MUTED)
        for r in p.runs:  # le texte en <em> n'est pas gras
            if r.font.color.rgb == rgb(MUTED):
                r.font.bold = False
    for li in what.select("ul > li"):
        p = c1.add_paragraph(); fmt(p, after=1.1 if compact else 2.2, left=3.5, hanging=3.5)
        p.paragraph_format.tab_stops.add_tab_stop(Mm(3.5))
        run(p, "–\t", 9, INK2)
        inline(p, li, 9, INK2)
    proj = what.select_one(".proj")
    if proj:
        pp = c1.add_paragraph(); fmt(pp); pp.paragraph_format.line_spacing = Pt(1)
        pp.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        pt = new_table(c1, 1, [width - 23])
        pc = pt.rows[0].cells[0]
        set_cell_shading(pc, TINT); set_cell_margins(pc, 2.4, 3, 2.4, 3)
        set_cell_borders(pc, left=(RED, 12))
        p = first_para(pc); fmt(p, after=4.5)
        run(p, text_of(proj.select_one(".t")).upper(), 6.8, INK, bold=True, spacing=1)
        for li in proj.select("li"):
            p = pc.add_paragraph(); fmt(p, after=3)
            p.paragraph_format.tab_stops.add_tab_stop(Mm(width - 23 - 6), WD_TAB_ALIGNMENT.RIGHT)
            b = li.find("b"); s = li.find("span"); i = li.find("i")
            run(p, text_of(b), 8, INK, bold=True)
            if s:
                run(p, "\t" + text_of(s), 7.6, MUTED)
            if i:
                p.add_run().add_break(); run(p, text_of(i), 8, MUTED)
        # paragraphe obligatoire après un tableau imbriqué : le rendre minuscule
        pe = c1.add_paragraph(); fmt(pe); pe.paragraph_format.line_spacing = Pt(1)
        pe.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY


def stats(cell, used, node, width):
    p0 = add_para(cell, used); fmt(p0, before=6)
    p0.paragraph_format.line_spacing = Pt(1); p0.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    items = node.select(".stat")
    gap = 3
    w = (width - gap * (len(items) - 1)) / len(items)
    widths = []
    for k in range(len(items)):
        widths.append(w);
        if k < len(items) - 1:
            widths.append(gap)
    t = new_table(cell, 1, widths)
    cells = t.rows[0].cells
    for k, it in enumerate(items):
        c = cells[2 * k]
        set_cell_borders(c, left=(RED, 12)); set_cell_margins(c, 1, 0, 1, 3)
        p = first_para(c); fmt(p)
        run(p, text_of(it.select_one(".v")), 17, INK, bold=True)
        p = c.add_paragraph(); fmt(p, before=3)
        run(p, text_of(it.select_one(".l")), 7.4, MUTED)


def tiny_para(cell):
    p = cell.add_paragraph(); fmt(p)
    p.paragraph_format.line_spacing = Pt(1); p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    return p


def fill_main(cell, main, width, compact):
    used = [False]
    for k, sec in enumerate(main.find_all("section", recursive=False)):
        h2(cell, used, sec.h2, first=(k == 0))
        first_job = True
        for el in sec.children:
            if not isinstance(el, Tag) or el.name == "h2":
                continue
            cls = el.get("class") or []
            if el.name == "p" and "motto" in cls:
                p = add_para(cell, used); fmt(p, before=14, left=3.5)
                para_border(p, "left", RED, 12, 8)
                run(p, text_of(el), 11, INK, bold=True)
            elif el.name == "p":
                p = add_para(cell, used); fmt(p, after=6, line=12.8)
                inline(p, el, 9, INK2)
            elif "stats" in cls:
                stats(cell, used, el, width)
                tiny_para(cell)
            elif "job" in cls:
                job(cell, used, el, width, first_job, compact)
                first_job = False
        if first_job is False:
            tiny_para(cell)


def fill_aside(cell, aside, width):
    used = [False]
    for k, sec in enumerate(aside.find_all("section", recursive=False)):
        h2(cell, used, sec.h2, first=(k == 0))
        for el in sec.children:
            if not isinstance(el, Tag) or el.name == "h2":
                continue
            cls = el.get("class") or []
            if "exp" in cls:
                for li in el.find_all("li"):
                    p = add_para(cell, used); fmt(p, before=1.6, after=1.6, left=3.5, hanging=3.5)
                    p.paragraph_format.tab_stops.add_tab_stop(Mm(3.5))
                    run(p, "●\t", 6, RED)
                    run(p, text_of(li), 8.5, INK)
            elif "tags" in cls:
                tags(cell, used, [text_of(x) for x in el.find_all("span")], width)
            elif "list" in cls:
                lis = el.find_all("li", recursive=False)
                for i, li in enumerate(lis):
                    p = add_para(cell, used); fmt(p, before=3.7)
                    run(p, text_of(li.b), 9, INK, bold=True)
                    for sm in li.find_all("small"):
                        p2 = cell.add_paragraph(); fmt(p2, after=0 if sm is not li.find_all("small")[-1] else 3.7)
                        run(p2, text_of(sm), 7.8, MUTED)
                        p = p2
                    if i < len(lis) - 1:
                        para_border(p, "bottom", "DFE5EE", 4, 3)
            elif "clients" in cls:
                p = add_para(cell, used); fmt(p, line=14.3)
                for ch in el.children:
                    if isinstance(ch, NavigableString):
                        if str(ch).strip():
                            run(p, " ".join(str(ch).split()), 8.4, INK)
                    elif ch.name == "i":
                        run(p, "  /  ", 8.4, RED)
            elif "lang" in cls:
                bs = el.find_all("b"); ss = el.find_all("span"); ms = el.select(".meter i")
                for b, s, m in zip(bs, ss, ms):
                    p = add_para(cell, used); fmt(p, after=2.5)
                    p.paragraph_format.tab_stops.add_tab_stop(Mm(width), WD_TAB_ALIGNMENT.RIGHT)
                    run(p, text_of(b), 8.6, INK, bold=True)
                    run(p, "\t" + text_of(s), 8.6, MUTED)
                    pct = int("".join(c for c in m.get("style", "100") if c.isdigit()) or 100)
                    meter(cell, width, pct)


ARIAL = "/System/Library/Fonts/Supplemental/Arial.ttf"


def text_mm(text, size_pt):
    from PIL import ImageFont
    f = ImageFont.truetype(ARIAL, 100)
    return f.getlength(text) / 100 * size_pt * 25.4 / 72


def tags(cell, used, labels, width):
    """Pastilles : une rangée de cellules encadrées par ligne, réparties comme dans le HTML."""
    PAD, GAP, SIZE = 2.2, 1.6, 7.8
    rows, cur, cur_w = [], [], 0
    for lab in labels:
        w = text_mm(lab, SIZE) + 2 * PAD + 0.6
        need = w + (GAP if cur else 0)
        if cur and cur_w + need > width:
            rows.append(cur); cur, cur_w = [], 0; need = w
        cur.append((lab, w)); cur_w += need
    if cur:
        rows.append(cur)
    p0 = add_para(cell, used); fmt(p0)
    p0.paragraph_format.line_spacing = Pt(1); p0.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    for k, row in enumerate(rows):
        widths = []
        for i, (lab, w) in enumerate(row):
            if i:
                widths.append(GAP)
            widths.append(w)
        t = new_table(cell, 1, widths)
        cells = t.rows[0].cells
        for i, (lab, w) in enumerate(row):
            c = cells[2 * i]
            set_cell_shading(c, "FFFFFF")
            set_cell_borders(c, top=(LINE, 4), bottom=(LINE, 4), left=(LINE, 4), right=(LINE, 4))
            set_cell_margins(c, 0.9, PAD, 0.7, PAD)
            p = first_para(c); fmt(p)
            run(p, lab, SIZE, INK)
        # espace entre les rangées
        sp = cell.add_paragraph(); fmt(sp)
        sp.paragraph_format.line_spacing = Pt(GAP * 2.835); sp.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY


def meter(cell, width, pct):
    on = max(width * pct / 100, 1)
    widths = [on] + ([width - on] if pct < 100 else [])
    t = new_table(cell, 1, widths)
    row_height(t.rows[0], 1)
    set_cell_shading(t.rows[0].cells[0], RED)
    if pct < 100:
        set_cell_shading(t.rows[0].cells[1], "DBE2EC")
    for c in t.rows[0].cells:
        p = first_para(c); fmt(p); p.paragraph_format.line_spacing = Pt(1)
        p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        run(p, "", 1)
    p = cell.add_paragraph(); fmt(p, after=4); p.paragraph_format.line_spacing = Pt(1)
    p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY



# ordre des éléments imposé par le schéma Word
ORDER = {
    "tblPr": "tblStyle tblpPr tblOverlap bidiVisual tblStyleRowBandSize tblStyleColBandSize tblW jc tblCellSpacing tblInd tblBorders shd tblLayout tblCellMar tblLook",
    "tcPr": "cnfStyle tcW gridSpan hMerge vMerge tcBorders shd noWrap tcMar textDirection tcFitText vAlign hideMark",
    "trPr": "cnfStyle divId gridBefore gridAfter wBefore wAfter cantSplit trHeight tblHeader tblCellSpacing jc hidden",
    "pPr": "pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers pBdr shd tabs suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi adjustRightInd snapToGrid spacing ind contextualSpacing mirrorIndents suppressOverlap jc textDirection textAlignment textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange",
    "rPr": "rStyle rFonts b bCs i iCs caps smallCaps strike dstrike outline shadow emboss imprint noProof snapToGrid vanish webHidden color spacing w kern position sz szCs highlight u effect bdr shd fitText vertAlign rtl cs em lang eastAsianLayout specVanish oMath",
}
ORDER = {k: {n: i for i, n in enumerate(v.split())} for k, v in ORDER.items()}


def fix_order(root):
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for tag, rank in ORDER.items():
        for el in root.iter(W + tag):
            kids = list(el)
            kids.sort(key=lambda e: rank.get(e.tag.replace(W, ""), 999))
            for k in kids:
                el.remove(k)
            for k in kids:
                el.append(k)


def shrink_after_tables(root):
    """Les paragraphes vides qui suivent un tableau imbriqué ne prennent pas de place."""
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for tc in root.iter(W + "tc"):
        kids = list(tc)
        for a, b in zip(kids, kids[1:]):
            if a.tag == W + "tbl" and b.tag == W + "p" and not b.findall(".//" + W + "t"):
                pPr = b.find(W + "pPr")
                if pPr is None:
                    pPr = OxmlElement("w:pPr"); b.insert(0, pPr)
                for old in pPr.findall(W + "spacing"):
                    pPr.remove(old)
                sp = OxmlElement("w:spacing")
                sp.set(qn("w:before"), "0"); sp.set(qn("w:after"), "0")
                sp.set(qn("w:line"), "20"); sp.set(qn("w:lineRule"), "exact")
                pPr.append(sp)


# ---------------------------------------------------------------- photo
def bake_portrait(src, dst, w_mm, h_mm):
    """Recadre la photo et la fond dans le bleu du bandeau, comme le masque CSS."""
    im = Image.open(src).convert("RGB")
    W = 900; H = int(W * h_mm / w_mm)
    sw, sh = im.size
    scale = max(W / sw, H / sh)
    im = im.resize((int(sw * scale + .5), int(sh * scale + .5)), Image.LANCZOS)
    x = (im.width - W) // 2
    y = int((im.height - H) * 0.12)
    im = im.crop((x, y, x + W, y + H))
    navy = Image.new("RGB", (W, H), tuple(int(HERO[i:i + 2], 16) for i in (0, 2, 4)))
    mask = Image.new("L", (W, H))
    px = mask.load()
    for xx in range(W):
        fx = xx / W
        if fx < .22:
            a = .55 * fx / .22
        elif fx < .48:
            a = .55 + .45 * (fx - .22) / .26
        else:
            a = 1
        for yy in range(H):
            fy = (H - yy) / H  # 0 en bas
            b = min(fy / .30, 1)
            px[xx, yy] = int(255 * a * b)
    out = Image.composite(im, navy, mask)
    out.save(dst, quality=92)


# ---------------------------------------------------------------- document
def build(html_path):
    d = os.path.dirname(html_path)
    soup = BeautifulSoup(open(html_path, encoding="utf-8").read(), "html.parser")
    pages = soup.select("div.page")
    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = FONT; st.font.size = Pt(9)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    st.paragraph_format.space_after = Pt(0)

    sec = doc.sections[0]
    sec.page_width = Mm(PAGE_W); sec.page_height = Mm(PAGE_H)
    sec.top_margin = Mm(0); sec.left_margin = Mm(0); sec.right_margin = Mm(0)
    sec.bottom_margin = Mm(FOOT_H); sec.footer_distance = Mm(0); sec.header_distance = Mm(0)

    # pied de page : « Michel Gallone · michelgallone.ch          1 / 2 »
    fp = sec.footer.paragraphs[0]
    fp.style = doc.styles["Normal"]  # le style Pied de page a ses propres tabulations
    fmt(fp, before=0, after=0)
    fp.paragraph_format.left_indent = Mm(14); fp.paragraph_format.right_indent = Mm(14)
    fp.paragraph_format.tab_stops.add_tab_stop(Mm(PAGE_W - 14), WD_TAB_ALIGNMENT.RIGHT)
    para_border(fp, "top", LINE, 4, 8)
    ft = pages[0].select_one("footer span")
    run(fp, text_of(ft) + "\t", 7.4, MUTED)
    add_field(fp, "PAGE", 7.4, MUTED); run(fp, " / ", 7.4, MUTED); add_field(fp, "NUMPAGES", 7.4, MUTED)
    p_after = sec.footer.add_paragraph(); fmt(p_after); p_after.paragraph_format.line_spacing = Pt(10)
    p_after.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY

    body_h = PAGE_H - FOOT_H - 2

    for n, page in enumerate(pages):
        hero = page.select_one("header.hero")
        mini = page.select_one("header.mini")
        main = page.select_one("main"); aside = page.select_one("aside")
        if hero:
            portrait = hero.select_one(".portrait img")
            t = new_table(doc, 3, [MAIN_W, SIDE_W])
            # rangée 1 : nom + fonction (+ photo à droite)
            onair = hero.select_one(".onair")
            hero_h = HERO_H + (8 if onair else 0)
            r1 = t.rows[0]; row_height(r1, hero_h)
            a, b = r1.cells
            if not portrait:
                a = a.merge(b)  # sans photo, le bandeau prend toute la largeur
            for c in r1.cells:
                set_cell_shading(c, HERO)
            set_cell_margins(a, 10, 0, 0, 14)
            if onair:
                # badge rouge au-dessus du nom (« Live · Broadcast · Studio »)
                p = first_para(a); fmt(p, after=11)
                r = run(p, "\u00a0● " + text_of(onair).upper() + "\u00a0", 7, RED, bold=True, spacing=1.2)
                run_box(r, HERO, RED)
                p = a.add_paragraph(); fmt(p)
            else:
                p = first_para(a); fmt(p)
            p.paragraph_format.line_spacing = Pt(32); p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
            inline(p, hero.h1, 34, "FFFFFF", bold=True, strong_color="FFFFFF")
            for r in p.runs:
                r.font.bold = True
            p = a.add_paragraph(); fmt(p, before=11)
            p.paragraph_format.line_spacing = Pt(15.5); p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
            inline(p, hero.select_one(".role"), 11.5, ROLE)
            # rangée 2 : contact sur toute la largeur
            r2 = t.rows[1]; row_height(r2, CONTACT_H)
            c = r2.cells[0].merge(r2.cells[1])
            set_cell_shading(c, HERO); set_cell_margins(c, 0, 14, 0, 14)
            c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            p = first_para(c); fmt(p, before=0)
            para_border(p, "top", "3A4860", 4, 9)
            items = hero.select(".contact > div")
            for i, it in enumerate(items):
                run(p, it.b.get_text() + " ", 8.6, RED, bold=True)
                run(p, it.get_text().replace(it.b.get_text(), "", 1).strip(), 8.6, CONTACT)
                if i < len(items) - 1:
                    run(p, "  ", 8.6, CONTACT)
            r3 = t.rows[2]
            top_h = hero_h + CONTACT_H
        else:
            t = new_table(doc, 2, [MAIN_W, SIDE_W])
            r1 = t.rows[0]; row_height(r1, MINI_H)
            c = r1.cells[0].merge(r1.cells[1])
            set_cell_shading(c, HERO); set_cell_margins(c, 0, 14, 0, 14)
            c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            p = first_para(c); fmt(p)
            p.paragraph_format.tab_stops.add_tab_stop(Mm(PAGE_W - 28), WD_TAB_ALIGNMENT.RIGHT)
            run(p, text_of(mini.select_one(".n")), 14, "FFFFFF", bold=True)
            run(p, "\t" + text_of(mini.select_one(".r")), 8, ROLE)
            r3 = t.rows[1]
            top_h = MINI_H
        if n > 0:
            # saut de page avant le tableau de la page 2
            first_para(t.rows[0].cells[0]).paragraph_format.page_break_before = True

        compact = n > 0
        pad_top, pad_bot = (5 if compact else 8), 3
        # Word ajoute les marges de cellule à la hauteur de rangée
        row_height(r3, body_h - top_h - pad_top - pad_bot, WD_ROW_HEIGHT_RULE.AT_LEAST, cant_split=False)
        m, s = r3.cells
        set_cell_shading(s, TINT)
        set_cell_margins(m, 5 if compact else 8, 9, 3, 14)
        set_cell_margins(s, 5 if compact else 8, 10, 3, 8)
        fill_main(m, main, MAIN_W - 23, compact)
        fill_aside(s, aside, SIDE_W - 18)

        if hero and hero.select_one(".portrait img"):
            # photo dans la 2e cellule du bandeau, collée au bord droit
            img_src = os.path.join(d, hero.select_one(".portrait img")["src"])
            baked = os.path.join(d, ".portrait_word.jpg")
            bake_portrait(img_src, baked, SIDE_W, hero_h)
            b = t.rows[0].cells[1]
            set_cell_margins(b, 0, 0, 0, 0)
            p = first_para(b); fmt(p)
            p.paragraph_format.line_spacing = Pt(hero_h * 2.835); p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
            p.add_run().add_picture(baked, width=Mm(SIDE_W), height=Mm(hero_h))
            os.remove(baked)

        # paragraphe obligatoire après le tableau : minuscule
        p = doc.add_paragraph(); fmt(p)
        p.paragraph_format.line_spacing = Pt(1); p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        run(p, "", 1)

    # supprimer le paragraphe vide initial du document
    body = doc.element.body
    first = body[0]
    if first.tag == qn("w:p") and not first.xpath(".//w:t"):
        body.remove(first)

    # mode Word 2013+ : les tableaux ne débordent pas à gauche de la marge
    for cs in doc.settings.element.iter(qn("w:compatSetting")):
        if cs.get(qn("w:name")) == "compatibilityMode":
            cs.set(qn("w:val"), "15")
    shrink_after_tables(doc.element.body)
    fix_order(doc.element.body)
    fix_order(sec.footer._element)
    out = html_path[:-5] + ".docx"
    doc.save(out)
    return out


if __name__ == "__main__":
    racine = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    dirs = sys.argv[1:] or sorted(glob.glob(os.path.join(racine, "renders/CV/*/")))
    for dd in dirs:
        for h in glob.glob(os.path.join(dd, "CV_*.html")):
            print(build(h))
