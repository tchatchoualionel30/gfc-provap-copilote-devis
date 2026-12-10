from decimal import Decimal
from io import BytesIO

from docx import Document
from docx.shared import Inches, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill


def euros(cents: int) -> str:
    return f"{Decimal(cents) / 100:,.2f}".replace(",", " ").replace(".", ",") + " €"


def quote_docx(record: dict) -> bytes:
    lines = record["lines"]
    word = Document()
    section = word.sections[0]
    section.top_margin = Inches(.7)
    section.bottom_margin = Inches(.7)
    style = word.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)
    style.font.color.rgb = RGBColor.from_string("102B3C")
    kind = "Commande" if record.get("kind") == "commande" else "Devis"
    word.add_heading(f"{kind} B2B · {record['dossier_id']}", 0)
    word.add_paragraph("Démonstration avec un catalogue, des tarifs et des stocks fictifs.")
    word.add_paragraph(f"Revendeur · {record.get('customer', '')}")
    word.add_paragraph(f"Bon de commande · {record.get('order_ref', '')}")
    table = word.add_table(rows=1, cols=5)
    table.style = "Light Shading Accent 1"
    for cell, label in zip(table.rows[0].cells, ("Référence", "Article", "Quantité", "Unitaire HT", "Montant HT")):
        cell.text = label
    for line in lines:
        price = line.get("unit_price_cents", line.get("price_cents", 0))
        units = line["units"]
        values = (line["sku"], line.get("label", line["sku"]), units, euros(price), euros(units * price))
        for cell, value in zip(table.add_row().cells, values):
            cell.text = str(value)
    word.add_heading(f"Total HT · {euros(record['total_cents'])}", 2)
    for line in lines:
        if line.get("requested_units") is not None and line["requested_units"] != line["units"]:
            word.add_paragraph(f"Quantité ajustée · {line['sku']} · {line['requested_units']} demandées, {line['units']} retenues.")
    if note := record.get("note"):
        word.add_paragraph(note)
    word.add_paragraph(f"Revue · {record['reviewer']} · {record['created_at']}")
    if pending := record.get("omitted_lines"):
        word.add_heading("Lignes en attente", 2)
        for line in pending:
            word.add_paragraph(f"{line['source']} · {line['text']}", style="List Bullet")
    output = BytesIO()
    word.save(output)
    return output.getvalue()


def _sheet(workbook, name, headers, rows, widths):
    sheet = workbook.create_sheet(name)
    sheet.append(headers)
    for row in rows:
        sheet.append(list(row))
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            cell.alignment = Alignment(vertical="center", wrap_text=True)
    for cell, width in zip(sheet[1], widths):
        cell.fill = PatternFill("solid", fgColor="102B3C")
        cell.font = Font(bold=True, color="FFFFFF")
        sheet.column_dimensions[cell.column_letter].width = width
    sheet.row_dimensions[1].height = 23
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    return sheet


def register_xlsx(record: dict) -> bytes:
    lines = record["lines"]
    workbook = Workbook()
    workbook.remove(workbook.active)
    rows = []
    for line in lines:
        price = line.get("unit_price_cents", line.get("price_cents", 0))
        rows.append((line["sku"], line.get("label", line["sku"]), line["units"],
                     price / 100, price * line["units"] / 100, line.get("requested_units"),
                     str(line.get("source", ""))))
    sheet = _sheet(
        workbook, "Lignes validées",
        ("Référence", "Article", "Unités retenues", "Prix unitaire HT", "Montant HT", "Unités demandées", "Origine"),
        rows, (23, 36, 19, 19, 19, 22, 32),
    )
    for row in sheet.iter_rows(min_row=2):
        for column in (3, 4):
            row[column].number_format = '#,##0.00 "€"'
    _sheet(
        workbook, "Dossier", ("Champ", "Valeur"),
        [("Dossier", record["dossier_id"]), ("Type", record.get("kind", "devis")),
         ("Revendeur", record.get("customer", "")), ("Bon de commande", record.get("order_ref", "")),
         ("Total HT", record["total_cents"] / 100), ("Validé par", record["reviewer"]),
         ("Date", record["created_at"]), ("Note", record.get("note", "")),
         ("Contexte", "Portfolio · Données fictives")],
        (25, 68),
    )
    if pending := record.get("omitted_lines"):
        _sheet(
            workbook, "Lignes en attente", ("Ligne", "Origine", "Texte"),
            [(line["line_index"] + 1, line["source"], line["text"]) for line in pending],
            (12, 31, 74),
        )
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def email_draft(record: dict, language: str) -> str:
    lines = record["lines"]
    reference = record.get("order_ref", "") or record["dossier_id"]
    def item_text(line):
        requested = line.get("requested_units")
        if requested is None or requested == line["units"]:
            return f"• {line['sku']} · {line['units']}"
        if language.lower().startswith("en"):
            return f"• {line['sku']} · {line['units']} of {requested} units requested"
        return f"• {line['sku']} · {line['units']} sur {requested} unités demandées"

    items = "\n".join(item_text(line) for line in lines)
    pending = len(record.get("omitted_lines", ()))
    if language.lower().startswith("en"):
        follow_up = f"We still need to review {pending} line(s) from your request.\n\n" if pending else ""
        return (
            f"Subject: Review of order request {reference}\n\n"
            f"Hello,\n\nPlease find the lines confirmed during our review.\n\n{items}\n\n"
            f"Total excluding VAT: EUR {Decimal(record['total_cents']) / 100:.2f}.\n\n"
            f"{follow_up}"
            "Please let us know if this matches your request.\n\nKind regards,"
        )
    follow_up = f"Nous devons encore vérifier {pending} ligne(s) de votre demande.\n\n" if pending else ""
    return (
        f"Objet · Retour sur votre demande {reference}\n\n"
        f"Bonjour,\n\nVoici les lignes retenues après vérification.\n\n{items}\n\n"
        f"Total HT · {euros(record['total_cents'])}.\n\n"
        f"{follow_up}"
        "Merci de nous confirmer si ce récapitulatif correspond à votre demande.\n\nCordialement,"
    )
