"""Ingestion, rapprochement et validation des commandes du prototype B2B."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unicodedata
import zipfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from email import policy
from email.parser import BytesParser
from pathlib import Path
from threading import RLock


DATA = Path(__file__).with_name("data")
MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 500
MAX_PAGES = 20
MAX_UNITS = 100_000
TEXT_FORMATS = {".txt", ".csv", ".xlsx", ".pdf", ".eml"}
META_LABELS = {
    "client": "customer", "acheteur": "customer", "customer": "customer",
    "reference": "order_ref", "reference commande": "order_ref",
    "bon de commande": "order_ref", "n° commande": "order_ref",
    "order": "order_ref", "order reference": "order_ref", "po": "order_ref",
    "langue": "language", "language": "language",
}
UNITS = r"cartons?|cases?|bo[iî]tes?|box(?:es)?|packs?|unit[ée]s?|units?|pi[eè]ces?|pcs?|ea"
QTY_PREFIX = re.compile(
    rf"^\s*[-•]?\s*(\d+)(?:\s+({UNITS})(?:\s+(?:de|d['’]|of))?\s+|\s*[x×]\s*)(.+)$",
    re.IGNORECASE,
)
QTY_SUFFIX = re.compile(
    rf"^(.+?)\s*(?:\s+[x×]\s*|\s[–-]\s+|\s*[:=]\s*)(\d+)\s*({UNITS})?\s*$",
    re.IGNORECASE,
)
QTY_ONLY = re.compile(rf"^\s*(\d+)\s*({UNITS})?\s*$", re.IGNORECASE)
META_LINE = re.compile(r"^([^:;=]{1,28})\s*[:;=]\s*(.+)$")
CODE_TOKEN = re.compile(r"[^\w-]", re.UNICODE)
BOX_WORDS = {"boite", "boites", "box", "boxes", "pack", "packs"}
CARTON_WORDS = {"carton", "cartons", "case", "cases"}


class ValidationError(ValueError):
    """Un dossier requiert une correction avant son traitement."""


@dataclass(frozen=True)
class DraftLine:
    text: str
    source: str


@dataclass(frozen=True)
class Document:
    name: str
    customer: str
    order_ref: str
    language: str
    lines: tuple[DraftLine, ...]
    fingerprint: str
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Product:
    sku: str
    label: str
    ean: str
    carton_units: int
    price_cents: int
    stock: int
    aliases: tuple[str, ...]
    variant: str


@dataclass(frozen=True)
class Assessment:
    line_index: int
    text: str
    source: str
    requested_qty: int | None
    requested_unit: str
    candidates: tuple[Product, ...]
    sku: str | None
    units: int | None
    unit_price_cents: int | None
    stock: int | None
    status: str
    reason: str


def normalize(value: str) -> str:
    value = value.casefold().replace("ω", " ohm ").replace("×", " x ")
    value = re.sub(r"(?<=\d),(?=\d)", ".", value)
    value = "".join(
        char for char in unicodedata.normalize("NFKD", value) if not unicodedata.combining(char)
    )
    value = re.sub(r"(?<=\d)(?=(?:mg|ohm)\b)", " ", value)
    value = re.sub(r"[^a-z0-9.\s]", " ", value)
    value = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", value)
    return " ".join(value.split())


def _decoded(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def _text_rows(content: str, prefix: str = "Ligne") -> list[DraftLine]:
    return [
        DraftLine(line.strip(), f"{prefix} {i}")
        for i, line in enumerate(content.splitlines(), start=1)
        if line.strip()
    ]


def _row_text(row: list) -> str:
    populated = ["" if val is None else str(val).strip() for val in row]
    while populated and not populated[-1]:
        populated.pop()
    return " ; ".join(populated)


def _csv_rows(content: bytes) -> list[DraftLine]:
    spreadsheet = _decoded(content)
    try:
        dialect = csv.Sniffer().sniff(spreadsheet[:4096], delimiters=";,\t")
        rows = csv.reader(io.StringIO(spreadsheet), dialect)
    except csv.Error:
        delimiter = ";" if ";" in spreadsheet else "\t" if "\t" in spreadsheet else ","
        rows = csv.reader(io.StringIO(spreadsheet), delimiter=delimiter)
    result = []
    for row in rows:
        if len(result) >= MAX_ROWS:
            raise ValidationError(f"Le fichier dépasse {MAX_ROWS} lignes.")
        if text := _row_text(row):
            result.append(DraftLine(text, f"CSV · ligne {rows.line_num}"))
    return result


def _excel_rows(content: bytes) -> list[DraftLine]:
    from openpyxl import load_workbook

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > 400 or sum(entry.file_size for entry in entries) > 40 * MAX_BYTES:
                raise ValidationError("Le classeur est trop volumineux une fois décompressé.")
        workbook = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise ValidationError("Le fichier Excel n’est pas lisible.") from exc
    result = []
    try:
        for sheet in workbook.worksheets:
            if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > 60:
                raise ValidationError("Les dimensions du classeur dépassent 500 lignes ou 60 colonnes.")
            for number, row in enumerate(sheet.iter_rows(max_col=60, values_only=True), start=1):
                if number > MAX_ROWS or len(result) >= MAX_ROWS:
                    raise ValidationError(f"Le classeur dépasse {MAX_ROWS} lignes.")
                if text := _row_text(row):
                    result.append(DraftLine(text, f"{sheet.title} · ligne {number}"))
    finally:
        workbook.close()
    return result


def _ocr_page(content: bytes, index: int) -> str:
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return _ocr_windows(content, index)
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return _ocr_windows(content, index)
    pdf = pdfium.PdfDocument(content)
    try:
        page = pdf[index]
        try:
            width, height = page.get_size()
            scale = min(3.0, 2500 / max(width, height))
            with tempfile.TemporaryDirectory() as working:
                image_path = Path(working) / "page.png"
                bitmap = page.render(scale=scale)
                try:
                    bitmap.to_pil().save(image_path)
                finally:
                    bitmap.close()
                run = subprocess.run(
                    [tesseract, str(image_path), "stdout", "-l", "eng", "--psm", "6"],
                    capture_output=True, timeout=18, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return _decoded(run.stdout) if run.returncode == 0 else ""
        finally:
            page.close()
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return ""
    finally:
        pdf.close()


def _ocr_windows(content: bytes, index: int) -> str:
    powershell = shutil.which("powershell.exe") if os.name == "nt" else None
    if not powershell:
        return ""
    try:
        with tempfile.TemporaryDirectory() as working:
            path = Path(working) / "document.pdf"
            path.write_bytes(content)
            run = subprocess.run(
                [powershell, "-NoProfile", "-NonInteractive", "-File", str(DATA / "ocr_windows.ps1"),
                 "-PdfPath", str(path.resolve()), "-PageIndex", str(index)],
                capture_output=True, timeout=18, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return _decoded(run.stdout) if run.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _pdf_rows(content: bytes) -> tuple[list[DraftLine], list[str]]:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as exc:
        raise ValidationError("Installer pypdf pour lire les documents PDF.") from exc
    result = []
    warnings = []
    try:
        pdf = PdfReader(io.BytesIO(content))
        if pdf.is_encrypted:
            raise ValidationError("Le PDF est protégé. Sélectionner une copie lisible.")
        if len(pdf.pages) > MAX_PAGES:
            raise ValidationError(f"Le PDF dépasse {MAX_PAGES} pages.")
        for number, page in enumerate(pdf.pages, start=1):
            body = page.extract_text(extraction_mode="layout") or ""
            prefix = f"PDF · page {number} · ligne"
            if not body.strip():
                body = _ocr_page(content, number - 1)
                prefix = f"OCR · page {number} · ligne"
                if body.strip():
                    warnings.append(f"Page {number} lue par OCR. Vérifier les références et les quantités.")
                else:
                    warnings.append(
                        f"Page {number} sans texte exploitable. Vérifier la disponibilité de "
                        "l’OCR Windows ou de Tesseract avec pypdfium2, ou fournir une transcription."
                    )
            result.extend(_text_rows(body, prefix))
    except (PdfReadError, OSError) as exc:
        raise ValidationError("Le document PDF n’est pas lisible.") from exc
    return result, warnings


def _mail_rows(content: bytes) -> tuple[list[DraftLine], list[str]]:
    message = BytesParser(policy=policy.default).parsebytes(content)
    result = []
    warnings = []
    body = message.get_body(preferencelist=("plain",))
    if body is not None:
        result.extend(_text_rows(body.get_content(), "E-mail · ligne"))
    elif message.get_body(preferencelist=("html",)) is not None:
        warnings.append("Corps HTML ignoré. Fournir l’e-mail au format texte si nécessaire.")
    seen = set()
    for item in message.iter_attachments():
        name = Path(item.get_filename() or "pièce jointe").name
        extension = Path(name).suffix.lower()
        if extension not in TEXT_FORMATS - {".eml"}:
            warnings.append(f"Pièce jointe non traitée · {name}.")
            continue
        payload = item.get_payload(decode=True) or b""
        digest = hashlib.sha256(payload).hexdigest()
        if digest in seen:
            warnings.append(f"Pièce jointe identique ignorée · {name}.")
            continue
        seen.add(digest)
        try:
            rows, notices = _read_rows(extension, payload)
        except ValidationError as exc:
            warnings.append(f"{name} · {exc}")
            continue
        result.extend(DraftLine(row.text, f"{name} · {row.source}") for row in rows)
        warnings.extend(f"{name} · {notice}" for notice in notices)
    return result, warnings


def _read_rows(extension: str, content: bytes) -> tuple[list[DraftLine], list[str]]:
    if extension == ".pdf":
        return _pdf_rows(content)
    if extension == ".eml":
        return _mail_rows(content)
    if extension == ".xlsx":
        return _excel_rows(content), []
    if extension == ".csv":
        return _csv_rows(content), []
    return _text_rows(_decoded(content)), []


def _is_heading(line: str) -> bool:
    text = normalize(line)
    return (
        not text
        or text in {
            "bonjour", "hello", "bonsoir", "hi", "merci", "thanks", "bien cordialement",
            "cordialement", "kind regards", "best regards", "articles", "lignes", "devis", "devis b2b",
            "references", "commande", "bon de commande", "order", "purchase order",
        }
        or text.startswith(("merci de nous ", "merci de proposer ", "please quote ", "please find "))
        or bool(re.fullmatch(r"(produit|article|description|sku|reference|product)( quantite| qty| quantity)( unite| conditionnement| unit)?", text))
    )


def read_document(name: str, content: bytes) -> Document:
    """Lire le fichier en conservant les coordonnées originales de chaque ligne."""
    extension = Path(name).suffix.lower()
    if extension not in TEXT_FORMATS:
        raise ValidationError("Formats pris en charge : EML, PDF, XLSX, CSV et TXT.")
    if not content or len(content) > MAX_BYTES:
        raise ValidationError("Sélectionner un fichier non vide de 10 Mo maximum.")
    rows, warnings = _read_rows(extension, content)
    if len(rows) > MAX_ROWS:
        raise ValidationError(f"Le document dépasse {MAX_ROWS} lignes.")
    metadata = {}
    lines = []
    for row in rows:
        if len(row.text) > 2500:
            warnings.append(f"{row.source} dépasse 2 500 caractères et nécessite une vérification.")
            row = DraftLine(row.text[:2500], row.source)
        if ":" in row.text or ";" in row.text or "=" in row.text:
            match = META_LINE.fullmatch(row.text)
            if match and (key := META_LABELS.get(normalize(match[1]))):
                value = match[2].strip(" ;")
                if value and metadata.get(key, value) != value:
                    warnings.append(f"{row.source} · valeurs contradictoires pour {match[1].strip()}.")
                metadata.setdefault(key, value[:160])
                continue
        if not _is_heading(row.text):
            lines.append(row)
    if not lines:
        warnings.append("Aucune ligne article exploitable n’a été identifiée.")
    language = "EN" if normalize(metadata.get("language", "")) in {"en", "english", "anglais"} else "FR"
    return Document(
        name=Path(name).name, customer=metadata.get("customer", ""),
        order_ref=metadata.get("order_ref", ""), language=language, lines=tuple(lines),
        fingerprint=hashlib.sha256(content).hexdigest(), warnings=tuple(warnings),
    )


def demo_document(case: str = "principal") -> Document:
    choices = {
        "principal": "devis-principal.txt", "simple": "devis-simple.csv",
        "ambigu": "devis-ambigu.txt", "doublon": "devis-principal.txt",
        "email": "devis-email.eml", "tableur": "devis-tableur.xlsx",
        "pdf": "devis-lisible.pdf", "scan": "devis-scan.pdf",
    }
    if case not in choices:
        raise ValidationError("Scénario de démonstration inconnu.")
    name = choices[case]
    return read_document(name, (DATA / name).read_bytes())


def _parse_quantity(text: str) -> tuple[str, int | None, str]:
    cells = [part.strip() for part in text.split(";")]
    if 2 <= len(cells) <= 3:
        match = QTY_ONLY.fullmatch(" ".join(cells[1:]))
        if match:
            if len(cells) == 3 and not cells[2]:
                return cells[0], int(match[1]), ""
            return cells[0], int(match[1]), normalize(match[2] or "unités")
    if match := QTY_PREFIX.fullmatch(text):
        return match[3].strip(), int(match[1]), normalize(match[2] or "unités")
    if match := QTY_SUFFIX.fullmatch(text):
        return match[1].strip(), int(match[2]), normalize(match[3] or "unités")
    # PDF tabular layouts preserve columns with runs of spaces.
    if columns := re.split(r" {2,}", text):
        if 2 <= len(columns) <= 3 and (match := QTY_ONLY.fullmatch(" ".join(columns[1:]))):
            return columns[0], int(match[1]), normalize(match[2] or "unités")
    return text, None, ""


def _variant_tokens(phrase: str) -> set[str]:
    colors = {"black": "noir", "blue": "bleu", "noir": "noir", "bleu": "bleu"}
    tokens = {colors[word] for word in phrase.split() if word in colors}
    tokens.update(re.findall(r"\b\d+(?:\.\d+)? (?:ohm|mg)\b", phrase))
    if "ohm" not in phrase:
        tokens.update(f"{value} ohm" for value in re.findall(r"\b(?:0\.[68]|1\.2)\b", phrase))
    return tokens


def _similarity(left: str, right: str) -> float:
    left_words = set(left.split())
    right_words = set(right.split())
    if not left_words or not right_words:
        return 0.0
    jaccard = len(left_words & right_words) / len(left_words | right_words)
    orderless = SequenceMatcher(None, " ".join(sorted(left_words)), " ".join(sorted(right_words))).ratio()
    as_written = SequenceMatcher(None, left, right).ratio()
    return 0.55 * max(orderless, as_written) + 0.45 * jaccard


def _catalog_lookup(phrase: str, catalogue: list[Product]) -> tuple[Product | None, tuple[Product, ...], str]:
    normalized = normalize(phrase)
    codes = set(filter(None, CODE_TOKEN.split(phrase.upper())))
    seen_variants = _variant_tokens(normalized)
    known_codes = [item for item in catalogue if item.sku in codes or item.ean in codes]
    if known_codes:
        if len(known_codes) != 1:
            return None, tuple(known_codes), "Plusieurs identifiants produit figurent sur cette ligne."
        exact = known_codes[0]
        if seen_variants and seen_variants != _variant_tokens(normalize(exact.variant)):
            return None, (exact,), "L’identifiant et la variante écrite se contredisent."
        return exact, (exact,), "Identifiant catalogue exact."

    ranked = []
    for item in catalogue:
        variant = _variant_tokens(normalize(item.variant))
        if seen_variants and seen_variants != variant:
            continue
        names = {normalize(item.label), *(normalize(alias) for alias in item.aliases)}
        if variant:
            names.update(f"{normalize(alias)} {' '.join(sorted(variant))}" for alias in item.aliases)
        names.update(
            name.replace(" black", " noir").replace(" blue", " bleu")
            for name in tuple(names)
        )
        confidence = max((_similarity(normalized, name) for name in names), default=0.0)
        ranked.append((confidence, item))
    ranked.sort(key=lambda result: (-result[0], result[1].sku))
    if not ranked or ranked[0][0] < 0.60:
        return None, (), "Aucune référence suffisamment proche."
    top_score, top_item = ranked[0]
    choices = tuple(item for score, item in ranked if score >= 0.60 and top_score - score <= 0.11)[:4]
    if len(choices) > 1:
        return None, choices, "Plusieurs variantes compatibles. Choisir la référence."
    if top_score < 0.80:
        return None, choices, "Correspondance probable. Confirmer la référence."
    reason = "Libellé ou alias exact." if top_score >= 0.999 else "Correspondance lexicale du catalogue."
    return top_item, choices, reason


def _assess_line(
    draft: DraftLine, index: int, catalogue: list[Product], tariffs: dict[str, int]
) -> Assessment:
    phrase, requested_qty, requested_unit = _parse_quantity(draft.text)
    product, candidates, match_reason = _catalog_lookup(phrase, catalogue)
    sku = product.sku if product else None
    stock = product.stock if product else None
    price = tariffs.get(sku, product.price_cents) if product else None
    units = None
    if product is None:
        status = "ambigu" if candidates else "inconnu"
        reason = match_reason
    elif requested_qty is None or not 1 <= requested_qty <= MAX_UNITS:
        status, reason = "quantite_invalide", "Quantité absente, invalide ou supérieure à 100 000."
    elif requested_unit in BOX_WORDS or not requested_unit:
        status, reason = "conditionnement_ambigu", "Préciser le conditionnement ou le nombre d’unités."
    else:
        units = requested_qty * product.carton_units if requested_unit in CARTON_WORDS else requested_qty
        if units > MAX_UNITS:
            status, reason = "quantite_invalide", "Nombre d’unités supérieur à 100 000."
        elif units > product.stock:
            status, reason = "stock_insuffisant", f"{units} unités demandées, {product.stock} disponibles."
        else:
            status, reason = "ok", match_reason
    return Assessment(
        line_index=index, text=draft.text, source=draft.source, requested_qty=requested_qty,
        requested_unit=requested_unit, candidates=candidates, sku=sku, units=units,
        unit_price_cents=price, stock=stock, status=status, reason=reason,
    )


def analyze(document: Document, store: Store) -> list[Assessment]:
    """Produire les propositions et les écarts visibles pour validation commerciale."""
    catalogue = store.catalog()
    tariffs = store.tariffs(document.customer)
    return [_assess_line(line, i, catalogue, tariffs) for i, line in enumerate(document.lines)]


def _product(row: sqlite3.Row) -> Product:
    values = dict(row)
    values["aliases"] = tuple(values["aliases"].split("|"))
    return Product(**values)


SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY, ean TEXT NOT NULL UNIQUE, label TEXT NOT NULL, variant TEXT NOT NULL,
    carton_units INTEGER NOT NULL CHECK (carton_units > 0),
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0), stock INTEGER NOT NULL CHECK (stock >= 0),
    aliases TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tariffs (
    customer TEXT NOT NULL, sku TEXT NOT NULL REFERENCES products(sku),
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    PRIMARY KEY (customer, sku)
);
CREATE TABLE IF NOT EXISTS dossiers (
    id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, client_key TEXT NOT NULL, order_key TEXT NOT NULL,
    created_at TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('devis', 'commande')),
    payload TEXT NOT NULL,
    UNIQUE (fingerprint, kind), UNIQUE (client_key, order_key, kind)
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, dossier_id INTEGER NOT NULL REFERENCES dossiers(id),
    happened_at TEXT NOT NULL, action TEXT NOT NULL, reviewer TEXT NOT NULL,
    details TEXT NOT NULL
);
"""


class Store:
    """Catalogue et journal SQLite, avec validation et décrément dans une transaction."""

    def __init__(self, path: str | Path = "runtime/commandes.sqlite3"):
        self.path = str(path)
        self._lock = RLock()
        self._memory = sqlite3.connect(":memory:", check_same_thread=False) if self.path == ":memory:" else None
        if self._memory is None:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as database:
            database.executescript(SCHEMA)
            if not database.execute("SELECT 1 FROM products LIMIT 1").fetchone():
                self._seed(database)

    def close(self) -> None:
        """Fermer la connexion persistante utilisée avec le mode :memory:."""
        with self._lock:
            if self._memory is not None:
                self._memory.close()

    @contextmanager
    def _connection(self):
        with self._lock:
            connection = self._memory if self._memory is not None else sqlite3.connect(self.path, timeout=10)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            try:
                with connection:
                    yield connection
            finally:
                if self._memory is None:
                    connection.close()

    @staticmethod
    def _seed(database: sqlite3.Connection) -> None:
        with (DATA / "catalogue.csv").open(encoding="utf-8", newline="") as stream:
            database.executemany(
                """INSERT OR IGNORE INTO products (sku, ean, label, variant, carton_units, price_cents, stock, aliases)
                   VALUES (:sku, :ean, :label, :variant, :carton_units, :price_cents, :stock, :aliases)""",
                csv.DictReader(stream, delimiter=";"),
            )
        with (DATA / "tarifs.csv").open(encoding="utf-8", newline="") as stream:
            database.executemany(
                "INSERT OR IGNORE INTO tariffs (customer, sku, price_cents) VALUES (?, ?, ?)",
                ((normalize(row["customer"]), row["sku"], row["price_cents"]) for row in csv.DictReader(stream, delimiter=";")),
            )

    def catalog(self) -> list[Product]:
        with self._connection() as database:
            return [_product(row) for row in database.execute("SELECT * FROM products ORDER BY sku")]

    def tariffs(self, customer: str) -> dict[str, int]:
        with self._connection() as database:
            return self._tariffs(database, customer)

    @staticmethod
    def _tariffs(database: sqlite3.Connection, customer: str) -> dict[str, int]:
        return dict(database.execute(
            "SELECT sku, price_cents FROM tariffs WHERE customer = ?", (normalize(customer),)
        ).fetchall())

    @staticmethod
    def _row_payload(row: sqlite3.Row, *, reused: bool = False) -> dict:
        payload = json.loads(row["payload"])
        payload["dossier_id"] = row["id"]
        payload["reused"] = reused
        return payload

    def history(self) -> list[dict]:
        with self._connection() as database:
            return [
                self._row_payload(row)
                for row in database.execute("SELECT id, payload FROM dossiers ORDER BY id DESC")
            ]

    def audit(self, dossier_id: int) -> list[dict]:
        with self._connection() as database:
            return [
                dict(row) for row in database.execute(
                    "SELECT happened_at, action, reviewer, details FROM audit WHERE dossier_id = ? ORDER BY id",
                    (dossier_id,),
                )
            ]

    @staticmethod
    def _existing(database: sqlite3.Connection, document: Document, kind: str | None = None):
        query = """
            SELECT id, fingerprint, kind, payload FROM dossiers
            WHERE (fingerprint = :digest OR (client_key = :client AND order_key = :reference))
        """
        if kind is not None:
            query += " AND kind = :kind"
        return database.execute(query + " ORDER BY id DESC LIMIT 1", {
            "digest": document.fingerprint, "client": normalize(document.customer),
            "reference": normalize(document.order_ref), "kind": kind,
        }).fetchone()

    def lookup(self, document: Document) -> dict | None:
        with self._connection() as database:
            row = self._existing(database, document)
            return self._row_payload(row) if row is not None else None

    def approve(
        self, document: Document, decisions: list[dict], reviewer: str = "",
        note: str = "", kind: str = "devis",
    ) -> dict:
        if kind not in {"devis", "commande"}:
            raise ValidationError("Choisir un devis ou une commande.")
        if not (normalize(document.customer) and normalize(document.order_ref) and reviewer.strip()):
            raise ValidationError("Client, référence et nom du validateur sont requis.")
        with self._connection() as database:
            database.execute("BEGIN IMMEDIATE")
            previous = self._existing(database, document, kind)
            if previous is not None and previous["fingerprint"] == document.fingerprint:
                return self._row_payload(previous, reused=True)
            if previous is not None:
                raise ValidationError("La même référence client a déjà été validée sur un autre fichier.")
            related = self._existing(database, document)
            if related is not None and related["fingerprint"] != document.fingerprint:
                raise ValidationError("Une autre pièce est déjà enregistrée pour cette référence client.")
            if related is not None and related["kind"] == "commande" and kind == "devis":
                raise ValidationError("Une commande est déjà validée pour ce dossier.")
            if not decisions:
                raise ValidationError("Sélectionner au moins une ligne.")
            catalogue = [_product(row) for row in database.execute("SELECT * FROM products ORDER BY sku")]
            by_sku = {item.sku: item for item in catalogue}
            tariffs = self._tariffs(database, document.customer)
            used_lines = set()
            requested = Counter()
            changes = len(decisions) != len(document.lines) or bool(document.warnings)
            approved = []
            for choice in decisions:
                index = choice.get("line_index")
                units = choice.get("units")
                sku = choice.get("sku")
                if type(index) is not int or index in used_lines or not 0 <= index < len(document.lines):
                    raise ValidationError("Ligne de décision inconnue ou dupliquée.")
                if type(units) is not int or not 1 <= units <= MAX_UNITS or not isinstance(sku, str) or sku not in by_sku:
                    raise ValidationError("Les lignes validées exigent une référence catalogue et une quantité entière positive.")
                used_lines.add(index)
                item = by_sku[sku]
                line = document.lines[index]
                result = _assess_line(line, index, catalogue, tariffs)
                changes |= result.status != "ok" or result.sku != item.sku or result.units != units
                requested[item.sku] += units
                price = tariffs.get(item.sku, item.price_cents)
                approved.append({
                    "line_index": index, "sku": item.sku, "label": item.label, "ean": item.ean,
                    "units": units, "unit_price_cents": price, "line_total_cents": price * units,
                    "source": line.source, "text": line.text, "carton_units": item.carton_units,
                    "requested_qty": result.requested_qty, "requested_unit": result.requested_unit,
                    "requested_units": result.units,
                })
            if changes and not note.strip():
                raise ValidationError("Ajouter une note pour justifier l’écart ou le traitement partiel.")
            for sku, units in requested.items():
                if units > by_sku[sku].stock:
                    raise ValidationError(f"Stock insuffisant pour {sku} : {units} demandées, {by_sku[sku].stock} disponibles.")
            if kind == "commande":
                database.executemany(
                    "UPDATE products SET stock = stock - ? WHERE sku = ?",
                    ((units, sku) for sku, units in requested.items()),
                )
            moment = datetime.now(timezone.utc).isoformat(timespec="seconds")
            payload = {
                "document": document.name, "customer": document.customer, "order_ref": document.order_ref,
                "language": document.language, "reviewer": reviewer.strip(), "note": note.strip(),
                "created_at": moment, "kind": kind, "warnings": list(document.warnings),
                "quote_id": related["id"] if related is not None and kind == "commande" else None,
                "lines": sorted(approved, key=lambda row: row["line_index"]),
                "omitted_lines": [
                    {"line_index": i, "source": line.source, "text": line.text}
                    for i, line in enumerate(document.lines) if i not in used_lines
                ],
                "total_cents": sum(line["line_total_cents"] for line in approved),
            }
            cursor = database.execute(
                """INSERT INTO dossiers (fingerprint, client_key, order_key, created_at, kind, payload)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (document.fingerprint, normalize(document.customer), normalize(document.order_ref),
                 moment, kind, json.dumps(payload, ensure_ascii=False)),
            )
            dossier_id = int(cursor.lastrowid)
            database.execute(
                "INSERT INTO audit (dossier_id, happened_at, action, reviewer, details) VALUES (?, ?, ?, ?, ?)",
                (dossier_id, moment, kind, reviewer.strip(), json.dumps({
                    "fingerprint": document.fingerprint, "quote_id": payload["quote_id"],
                    "requested_by_sku": dict(requested), "omitted_lines": payload["omitted_lines"],
                    "note": note.strip(),
                }, ensure_ascii=False)),
            )
            return {**payload, "dossier_id": dossier_id, "reused": False}


def provider_options() -> tuple[str, ...]:
    """L’analyse lexicale s’exécute localement et sans identifiants externes."""
    return ("Local",)
