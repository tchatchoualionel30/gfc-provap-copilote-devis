# Copilote pour les devis et commandes B2B

Prototype de candidature de Lionel Tchatchoua Njanjo pour le poste d’Assistant spécialisé en intelligence artificielle chez GFC PROVAP. Le parcours vise les demandes de devis et les commandes des revendeurs. Le catalogue, les tarifs, les stocks, les clients et les dossiers sont fictifs. [Contexte métier public](https://www.gfc-provap.com/fr/).

![Écran de revue commerciale avec un stock partiel et les pièces de la demande](captures/01-revue-commande.png)

[Guide PDF](docs/guide-devis-commandes-b2b.pdf) · [Devis validé](captures/02-devis-valide.png) · [Registre](captures/03-registre.png)

## Installation locale

Python 3.11 ou plus récent. Dans PowerShell, depuis le dossier cloné :

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
```

Sur macOS ou Linux, employer `.venv/bin/python`. Ouvrir l’URL affichée dans le terminal. La base SQLite se crée au premier lancement. La variable `GFC_DEVIS_DB` permet d’utiliser un fichier distinct pour chaque recette.

## Démonstration

1. L’écran charge une demande pour deux cartons de cartouches Pulse 0,8 Ω. Le système rapproche la bonne variante et convertit deux cartons en 24 unités. Le stock fictif de 12 unités bloque le devis complet.
2. Saisir **12** comme quantité retenue sur la ligne de cartouches. Laisser la ligne d’accessoires telle quelle. Saisir un motif de traitement partiel et cliquer sur **Valider et préparer les exports**.
3. Télécharger le récapitulatif Word et le classeur Excel. Dans le brouillon de réponse, vérifier les quantités. Soumettre à nouveau la même pièce pour constater le retour du dossier existant.
4. Consulter le registre et le journal. Sélectionner **commande** pour enregistrer la réservation du stock dans SQLite si le contrôle confirme que les unités sont encore disponibles.

Les autres scénarios couvrent une commande standard, un nom qui désigne deux variantes et un bon déjà transmis. Le dossier [data](data) contient des exemples TXT, EML, CSV, XLSX, PDF texte et PDF scanné. La démo fonctionne hors ligne. Sous Windows, l’OCR s’appuie sur la reconnaissance installée dans le système. Sur les autres systèmes, on peut installer Tesseract et le module facultatif `pypdfium2` et ajouter Tesseract au PATH. Les pages sans texte exploitable demandent une vérification.

## Contrôles métier

- Les références et les codes EAN priment sur les rapprochements textuels. Les alias, les variantes et le conditionnement départagent les libellés proches. Une correspondance incertaine exige une sélection humaine.
- Le prix, le tarif revendeur, la conversion des cartons et le stock proviennent de SQLite. Un devis garde le stock disponible. Une commande recontrôle et réserve le stock dans la même transaction que l’enregistrement.
- Un dossier conserve l’origine de chaque ligne, le validateur et la justification des écarts. Une demande identique réutilise le dossier. Un bon de même référence et de contenu différent appelle une revue.

## Pré-analyse dans n8n

`python integration.py` lance une passerelle en lecture sur `127.0.0.1:8017`. Importer [le flux n8n](docs/flux-n8n.json) dans une instance locale pour tester une demande. Le corps JSON comprend `name` (par exemple `demande.txt`) et `text` (reprendre [la demande de démonstration](data/devis-principal.txt)). Le webhook renvoie les propositions à contrôler. Les devis et commandes sont validés dans l’interface.

## Évaluation

Le [banc d’essai](evaluation/rapport.json) porte sur 80 cas synthétiques. Les [résultats par cas](evaluation/resultats.csv) permettent de relire les rapprochements et les anomalies. Le chronométrage concerne le calcul local. Une mesure de temps opérateur nécessite une recette avec des utilisateurs.

## Deuxième avis par modèle génératif

L’expandeur apparaît lorsqu’un fournisseur est configuré. Le consentement s’applique à l’envoi des lignes d’articles et d’un extrait du catalogue au modèle sélectionné. Les propositions restent consultatives. Les contrôles et les calculs suivent le parcours local.

| Fournisseur | Clé d’API | Identifiant du modèle |
|---|---|---|
| OpenAI | `OPENAI_API_KEY` | `GFC_OPENAI_MODEL` |
| Anthropic Claude | `ANTHROPIC_API_KEY` | `GFC_CLAUDE_MODEL` |
| Google Gemini | `GEMINI_API_KEY` | `GFC_GEMINI_MODEL` |

Configurer les variables dans l’environnement de lancement avec un modèle disponible sur son compte. Le bench publié couvre le moteur local. Les réponses des trois fournisseurs restent à mesurer sur le même corpus de recette.

## Préparer un pilote

Commencer sur un échantillon de demandes anonymisées et comparer la saisie manuelle au parcours assisté. Mesurer le temps jusqu’à validation, les erreurs de référence ou de quantité et les exceptions manquées. Avant un raccordement réel, valider le référentiel produits, les tarifs, les droits d’accès et le cycle de conservation des pièces.
