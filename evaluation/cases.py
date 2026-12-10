"""Scénarios annotés par produit, format et anomalie attendue."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    key: str
    category: str
    text: str
    sku: str | None
    units: int | None
    status: str


PRODUCTS = (
    ("CART-PULSE-06", "2760000000012", "Cartouches Pulse 0,6 Ω", "Pulse cartridge 0.6 ohm", 12),
    ("CART-PULSE-08", "2760000000029", "Cartouches Pulse 0,8 Ω", "Pulse cartridge 0.8 ohm", 12),
    ("KIT-LUMA-BLEU", "2760000000036", "Kit Luma bleu", "Luma blue kit", 6),
    ("KIT-LUMA-NOIR", "2760000000043", "Kit Luma noir", "Luma black kit", 6),
    ("LIQ-RIVE-CITRON-00", "2760000000050", "E-liquide Rive citron 0 mg", "Rive lemon 0 mg", 10),
    ("LIQ-RIVE-CITRON-03", "2760000000067", "E-liquide Rive citron 3 mg", "Rive lemon 3 mg", 10),
    ("ADAP-USB-C", "2760000000074", "Adaptateur USB-C", "USB C adapter", 24),
    ("ACC-JOINT-PULSE", "2760000000081", "Joint de rechange Pulse", "Pulse O ring", 25),
    ("RES-ATLAS-08", "2760000000098", "Résistances Atlas 0,8 Ω", "Atlas coil 0.8 ohm", 10),
    ("RES-ATLAS-12", "2760000000104", "Résistances Atlas 1,2 Ω", "Atlas coil 1.2 ohm", 10),
)


def build_cases() -> list[Case]:
    result = []
    for sku, ean, label, english, carton_units in PRODUCTS:
        rows = (
            ("code", f"2 unités {sku}", 2),
            ("ean", f"{ean} ; 3 ; unités", 3),
            ("libelle_fr", f"5 × {label.upper()}", 5),
            ("alias_en", f"4 units of {english}", 4),
            ("carton", f"1 carton de {label}", carton_units),
            ("colonnes_pdf", f"{label}     5     unités", 5),
        )
        result.extend(Case(f"{sku}-{category}", category, line, sku, units, "ok") for category, line, units in rows)
    result.extend((
        Case("E01", "ambiguite", "4 unités cartouches pulse", None, None, "ambigu"),
        Case("E02", "ambiguite", "2 cases of Luma kit", None, None, "ambigu"),
        Case("E03", "ambiguite", "3 × rive citron", None, None, "ambigu"),
        Case("E04", "ambiguite", "Atlas coil ; 5 ; units", None, None, "ambigu"),
        Case("E05", "identifiants_contradictoires", "2 unités CART-PULSE-06 / 2760000000029", None, None, "ambigu"),
        Case("E06", "variante_contradictoire", "2 unités CART-PULSE-06 0,8 Ω", None, None, "ambigu"),
        Case("E07", "stock", "2 cartons de CART-PULSE-08", "CART-PULSE-08", 24, "stock_insuffisant"),
        Case("E08", "stock", "6 cartons de Luma black kit", "KIT-LUMA-NOIR", 36, "ok"),
        Case("E09", "stock", "joint pulse × 501 unités", "ACC-JOINT-PULSE", 501, "stock_insuffisant"),
        Case("E10", "stock", "13 unités Pulse cartridge 0.8 ohm", "CART-PULSE-08", 13, "stock_insuffisant"),
        Case("E11", "quantite", "cartouches Pulse 0,8 ohm", "CART-PULSE-08", None, "quantite_invalide"),
        Case("E12", "quantite", "0 unités ADAP-USB-C", "ADAP-USB-C", None, "quantite_invalide"),
        Case("E13", "quantite", "100001 unités KIT-LUMA-BLEU", "KIT-LUMA-BLEU", None, "quantite_invalide"),
        Case("E14", "conditionnement", "2 packs RES-ATLAS-12", "RES-ATLAS-12", None, "conditionnement_ambigu"),
        Case("E15", "conditionnement", "3 boîtes de CART-PULSE-06", "CART-PULSE-06", None, "conditionnement_ambigu"),
        Case("E16", "inconnu", "10 unités étiquette blanche autocollante", None, None, "inconnu"),
        Case("E17", "inconnu", "1 carton de matériel référence XYZ-17", None, None, "inconnu"),
        Case("E18", "faute_frappe", "5 unités cartouchez pulse 0.8 ohm", "CART-PULSE-08", 5, "ok"),
        Case("E19", "faute_frappe", "10 × adapatteur USBC", "ADAP-USB-C", 10, "ok"),
        Case("E20", "faute_frappe", "2 unités Joint pulsee", "ACC-JOINT-PULSE", 2, "ok"),
    ))
    return result
