from dataclasses import replace
from pathlib import Path
import os

import streamlit as st

from copilote import Store, analyze, demo_document, read_document
from exports import email_draft, euros, quote_docx, register_xlsx
from model_advice import configured_providers, suggest


ROOT = Path(__file__).resolve().parent
DATABASE = Path(os.environ.get("GFC_DEVIS_DB", ROOT / "runtime" / "commandes.sqlite3"))
SCENARIOS = {
    "Stock partiel · dossier démonstrateur": "principal",
    "Commande standard": "simple",
    "Variante à clarifier": "ambigu",
    "Bon déjà transmis": "doublon",
    "E-mail avec pièce jointe PDF": "email",
    "Bon scanné": "scan",
    "Bon PDF avec texte": "pdf",
    "Tableur de commande": "tableur",
}

st.set_page_config(page_title="Devis et commandes B2B", page_icon="📋", layout="wide")
st.html(
    """<style>
    [data-testid="stMainBlockContainer"] {max-width: 1220px; padding-top: 2rem;}
    [data-testid="stMetric"] {
      padding: 1rem 1.1rem; border: 1px solid #d5e0e5; border-radius: 12px;
      background: #fff;
    }
    .masthead {background: #102b3c; color: #fff; padding: 26px 30px 24px;
      border-radius: 14px; margin-bottom: 12px; border-left: 6px solid #79d4bf;}
    .masthead h1 {font-size: clamp(1.7rem, 3.2vw, 2.45rem); padding: 0 0 4px; color: #fff;}
    .masthead p {margin: 0; color: #deebef; font-size: .98rem;}
    </style>
    <header class="masthead">
      <h1>Devis et commandes B2B</h1>
      <p>Prototype de candidature pour GFC PROVAP · Environnement de démonstration</p>
    </header>""",
)


def load_case() -> None:
    if "document" not in st.session_state:
        st.session_state.document = demo_document("principal")
        st.session_state.revision = 0


def use_document(document) -> None:
    st.session_state.document = document
    st.session_state.revision += 1
    st.session_state.pop("saved", None)
    st.session_state.pop("save_error", None)
    st.session_state.pop("model_suggestions", None)


def render_intake() -> None:
    with st.expander("Importer une demande ou changer de scénario"):
        sample, upload = st.columns(2)
        with sample:
            scenario = st.selectbox("Demandes fictives", list(SCENARIOS))
            if st.button("Charger le scénario"):
                use_document(demo_document(SCENARIOS[scenario]))
        with upload:
            file = st.file_uploader("Bon de commande", type=["txt", "eml", "csv", "xlsx", "pdf"])
            if st.button("Analyser le document", disabled=not file):
                try:
                    use_document(read_document(file.name, file.getvalue()))
                except (ValueError, OSError) as exc:
                    st.error(str(exc))


def render_result(record: dict) -> None:
    number = record["dossier_id"]
    st.success(f"Dossier {number} enregistré · {euros(record['total_cents'])} HT.")
    if record.get("reused"):
        st.info("Ce bon figure déjà dans le registre. Le dossier existant est affiché.")
    kind = record.get("kind", "devis")
    first, second = st.columns(2)
    first.download_button(
        "Télécharger le dossier Word", quote_docx(record), f"{number}.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        key=f"word_{kind}_{number}",
    )
    second.download_button(
        "Télécharger les lignes Excel", register_xlsx(record), f"{number}.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key=f"xlsx_{kind}_{number}",
    )
    with st.expander("Brouillon de réponse à relire"):
        st.code(email_draft(record, record.get("language", "fr")), language=None, wrap_lines=True)


def render_model_assistance(document, store) -> None:
    providers = configured_providers()
    if not providers:
        return
    with st.expander("Deuxième avis par IA générative"):
        provider = st.selectbox("Fournisseur configuré", providers)
        consent = st.checkbox("J’autorise l’envoi des lignes d’articles au fournisseur sélectionné.")
        if st.button("Demander un avis", disabled=not consent or not document.lines):
            try:
                st.session_state.model_suggestions = suggest(document, store, provider, consent=consent)
            except (OSError, ValueError) as exc:
                st.session_state.pop("model_suggestions", None)
                st.error(str(exc))
        if "model_suggestions" in st.session_state:
            results = st.session_state.model_suggestions
            if results:
                st.dataframe(
                    [{"Ligne": row.line_index + 1, "Référence proposée": row.sku,
                      "Quantité proposée": row.quantity, "Unité": row.unit, "Motif": row.reason,
                      "Modèle": f"{row.provider} · {row.model}", "Prompt": row.prompt_version}
                     for row in results], hide_index=True,
                )
            else:
                st.info("Aucune suggestion exploitable.")


def render_workbench(store: Store) -> None:
    render_intake()
    document = st.session_state.document
    if not document.lines:
        st.warning("Aucune ligne commerciale n’a été extraite. Vérifiez le format ou la lisibilité du document.")
    for warning in document.warnings:
        st.warning(str(warning))
    assessments = analyze(document, store)
    attention = sum(
        line.sku is None or line.units is None or line.stock is None or line.units > line.stock
        for line in assessments
    )
    metrics = st.columns(3)
    metrics[0].metric("Lignes extraites", len(assessments))
    metrics[1].metric("À contrôler", attention)
    metrics[2].metric("Prêtes pour revue", len(assessments) - attention)
    render_model_assistance(document, store)

    left, right = st.columns([1, 1.55], gap="medium")
    with left:
        st.subheader("Demande reçue")
        st.write(document.name)
        for line in assessments:
            with st.container(border=True):
                st.text(line.text)
                st.caption(str(line.source))
    with right:
        st.subheader("Revue commerciale")
        revision = st.session_state.revision
        meta = st.columns(2)
        customer = meta[0].text_input("Revendeur", document.customer or "", key=f"customer_{revision}")
        order_ref = meta[1].text_input("Bon de commande", document.order_ref or "", key=f"ref_{revision}")
        edited = replace(document, customer=customer, order_ref=order_ref)
        if edited.customer != document.customer:
            assessments = analyze(edited, store)
        existing = store.lookup(edited)
        if existing:
            st.info(f"Ce bon a déjà un dossier dans le registre · {existing['dossier_id']}.")

        products = {product.sku: product for product in store.catalog()}
        decisions = []
        with st.form(f"approve_{revision}", border=False):
            for line in assessments:
                status = (
                    "Référence ou quantité à confirmer" if not line.sku or line.units is None
                    else "Stock partiel" if line.stock is not None and 0 < line.stock < line.units
                    else "Rupture" if line.stock == 0 else "Référence rapprochée"
                )
                with st.container(border=True):
                    st.markdown(f"**Ligne {line.line_index + 1} · {status}**")
                    if status not in {"Stock partiel", "Rupture"}:
                        st.caption(str(line.reason))
                    if line.units is not None and line.stock is not None:
                        price = f" · {euros(line.unit_price_cents)} HT / unité" if line.unit_price_cents is not None else ""
                        st.caption(f"{line.units} unités demandées · {line.stock} disponibles{price}")
                    options = [None]
                    options.extend(p.sku for p in line.candidates if p.sku not in options)
                    options.extend(sku for sku in products if sku not in options)
                    preferred = line.sku if line.units is not None else None
                    sku_field, qty_field = st.columns([2, 1])
                    chosen = sku_field.selectbox(
                        "Référence", options, index=options.index(preferred) if preferred in options else 0,
                        format_func=lambda sku: f"{sku} · {products[sku].label}" if sku else "Mettre en attente",
                        key=f"sku_{revision}_{line.line_index}",
                    )
                    units = qty_field.number_input(
                        "Unités retenues", min_value=0, step=1,
                        value=line.units or 0, key=f"units_{revision}_{line.line_index}",
                    )
                    if chosen and units:
                        decisions.append({"line_index": line.line_index, "sku": chosen, "units": units})
            signoff = st.columns([1, 1])
            kind = signoff[0].selectbox("Enregistrer comme", ["devis", "commande"])
            reviewer = signoff[1].text_input("Validé par", value="Commercial démo", max_chars=80)
            note = st.text_input(
                "Note de validation ou motif d’écart", max_chars=250,
                help="Une note est requise pour un dossier partiel, une correction ou une pièce à vérifier.",
            )
            submitted = st.form_submit_button("Valider et préparer les exports", type="primary")
        if submitted:
            st.session_state.pop("saved", None)
            st.session_state.pop("save_error", None)
            try:
                st.session_state.saved = store.approve(edited, decisions, reviewer=reviewer, note=note, kind=kind)
            except ValueError as exc:
                st.session_state.save_error = str(exc)
        if message := st.session_state.get("save_error"):
            st.error(message)
        if record := st.session_state.get("saved"):
            with st.container(border=True, key="result_panel"):
                render_result(record)


def main() -> None:
    load_case()
    store = Store(DATABASE)
    section = st.segmented_control(
        "Navigation", ["Traiter une demande", "Catalogue et disponibilité", "Registre"],
        default="Traiter une demande", label_visibility="collapsed",
    )
    if section in (None, "Traiter une demande"):
        render_workbench(store)
    elif section == "Catalogue et disponibilité":
        st.subheader("Catalogue de démonstration")
        st.dataframe(
            [{"Référence": p.sku, "Article": p.label, "Code EAN": p.ean,
              "Unités par carton": p.carton_units, "Prix unitaire HT": euros(p.price_cents), "Stock en unités": p.stock}
             for p in store.catalog()],
            hide_index=True,
        )
    else:
        st.subheader("Devis et commandes validés")
        records = store.history()
        if records:
            st.dataframe(
                [{"Dossier": r["dossier_id"], "Type": r.get("kind", "devis"),
                  "Revendeur": r.get("customer", ""),
                  "Bon": r.get("order_ref", ""),
                  "Montant HT": euros(r["total_cents"]), "Validation": r["reviewer"], "Date": r["created_at"]}
                 for r in records], hide_index=True,
            )
            selected = st.selectbox("Journal de validation", [r["dossier_id"] for r in records],
                                    format_func=lambda dossier_id: f"Dossier {dossier_id}")
            st.dataframe(
                [{"Date": event["happened_at"], "Action": event["action"],
                  "Validé par": event["reviewer"], "Trace": event["details"]}
                 for event in store.audit(selected)],
                hide_index=True,
            )
        else:
            st.caption("Le registre s’alimente après validation d’un dossier.")


if __name__ == "__main__":
    main()
