"""Quotation and order-confirmation PDFs (ReportLab).

Output is deterministic (``invariant=1``, no timestamps from the clock), so the same quote, template and branding give
byte-identical PDFs and the stored SHA-256 identifies exactly what the customer received.
"""
from __future__ import annotations

import io
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

STYLES = getSampleStyleSheet()
BODY = ParagraphStyle("body", parent=STYLES["Normal"], fontName="Helvetica", fontSize=9, leading=12)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=7.5, leading=10, textColor=colors.HexColor("#555555"))
RIGHT = ParagraphStyle("right", parent=BODY, alignment=TA_RIGHT)
TITLE = ParagraphStyle("title", parent=BODY, fontName="Helvetica-Bold", fontSize=18, leading=22, alignment=TA_RIGHT)


def _p(text: Any, style=BODY) -> Paragraph:
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)


def render(ctx: dict[str, Any], *, kind: str = "quotation", watermark: str | None = None) -> bytes:
    """``ctx`` is the template context from :func:`forgeai.documents.service.context`."""
    company, quote, customer = ctx["company"], ctx["quote"], ctx["customer"]
    accent = colors.HexColor(company.get("accent") or "#1f4e79")
    order = ctx.get("order")
    title = "ORDER CONFIRMATION" if kind == "order_confirmation" else "QUOTATION"
    number = order["number"] if kind == "order_confirmation" else quote["number"]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=LETTER, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=20 * mm,
                            title=f"{title.title()} {number}", author=company["name"], subject=f"{title.title()} for {customer['name']}",
                            creator="ForgeAI", invariant=1)

    def decorate(canvas, document):
        canvas.saveState()
        canvas.setFillColor(accent)
        canvas.rect(0, LETTER[1] - 6 * mm, LETTER[0], 6 * mm, stroke=0, fill=1)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(18 * mm, 10 * mm, company.get("footer") or company["name"])
        canvas.drawRightString(LETTER[0] - 18 * mm, 10 * mm, f"{number} · page {document.page}")
        if watermark:
            canvas.setFont("Helvetica-Bold", 54)
            canvas.setFillColor(colors.Color(0.85, 0.1, 0.1, alpha=0.18))
            canvas.translate(LETTER[0] / 2, LETTER[1] / 2)
            canvas.rotate(35)
            canvas.drawCentredString(0, 0, watermark)
        canvas.restoreState()

    header = Table([[Paragraph(f"<b>{escape(company['name'])}</b>", BODY), _p(title, TITLE)],
                    [_p("\n".join(x for x in (company.get("address"), company.get("email"), company.get("phone")) if x), SMALL), ""]],
                   colWidths=[95 * mm, 85 * mm])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    meta_rows = [["Customer", f"{customer['name']} ({customer['code']})"], ["Email", customer.get("email") or "—"]]
    if kind == "order_confirmation":
        meta_rows += [["Order number", order["number"]], ["Order date (UTC)", order["date"]], ["Quotation", f"{quote['number']} (v{quote['version']})"]]
    else:
        meta_rows += [["Quotation", quote["number"]], ["Version", str(quote["version"])], ["Date (UTC)", quote["date"]], ["Valid until", quote["valid_until"]]]
    # Requested terms are not a promise of delivery; include only recognized, present fields.
    delivery = ctx.get("delivery") or {}
    for key, label in (("date", "Requested date"), ("location", "Destination"), ("incoterm", "Requested Incoterm")):
        if delivery.get(key):
            meta_rows.append([label, delivery[key]])
    meta = Table([[_p(k, SMALL), _p(v)] for k, v in meta_rows], colWidths=[30 * mm, 150 * mm])
    meta.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 1), ("TOPPADDING", (0, 0), (-1, -1), 1)]))

    rows = [[_p("#", SMALL), _p("SKU", SMALL), _p("Description", SMALL), _p("Quantity", SMALL), _p("Unit price", SMALL), _p("Line total", SMALL)]]
    for line in ctx["lines"]:
        rows.append([_p(line["no"]), _p(line["sku"]), _p(line["name"]), _p(f"{line['quantity']:,} {line['unit']}", RIGHT),
                     _p(line["unit_price"], RIGHT), _p(line["total"], RIGHT)])
    rows.append(["", "", "", "", Paragraph("<b>Total</b>", RIGHT),
                 Paragraph(f"<b>{escape(order['total'] if kind == 'order_confirmation' else quote['total'])}</b>", RIGHT)])
    table = Table(rows, colWidths=[8 * mm, 24 * mm, 72 * mm, 26 * mm, 24 * mm, 26 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, accent),
        ("LINEBELOW", (0, 1), (-1, -2), 0.25, colors.HexColor("#d0d7e2")),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, accent),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story = [header, Spacer(1, 6 * mm), meta, Spacer(1, 6 * mm), table, Spacer(1, 4 * mm),
             _p(f"All amounts in {quote['currency']}.", SMALL)]
    if kind == "quotation":
        story += [Spacer(1, 4 * mm), _p("Terms", SMALL), _p(company.get("terms") or "")]
        if quote.get("approved_by"):
            story += [Spacer(1, 3 * mm), _p(f"Approved by {quote['approved_by']} on {quote['approved_at']} (UTC).", SMALL)]
    else:
        story += [Spacer(1, 4 * mm), _p("Stock for this order is reserved. Thank you for your business.")]
    story += [Spacer(1, 6 * mm), _p(company.get("signature") or "")]
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
    return buf.getvalue()
