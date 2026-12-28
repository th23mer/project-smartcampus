# Où on en est

> État au 28/12/2026. À mettre à jour dans chaque pull request qui change l'avancement.

| Bloc | Fait | Reste |
|---|---|---|
| Documents (SA-41, 42, 46, 48 à 50) | API, stockage, file, synchronisation | écran staff |
| Frais de scolarité | page `/staff/frais` : saisie par an ou par mois, import Excel / CSV avec aperçu, publication, archivage | vrais montants à saisir puis publier (20 grilles en brouillon) ; saisie des plans de paiement à l'écran (API prête) |
| Extraction et embeddings (SA-44, 45) | extraction PDF et Word, découpage (512 jetons), BGE-M3 branché au worker, commande `make activate-bge-m3` ; désactivé par défaut | télécharger les poids et activer sur chaque poste, compléter la lecture Word. Essai complet fait le 21/12 avec le règlement intérieur de l'IIT (PDF de 7 pages, 8 passages) |
| Recherche documentaire (SA-53 à 58) | filtre « citable », outil `search_documents` de l'agent (SA-53) avec cartes sources, montants écartés en code, proposé seulement si BGE-M3 et le lecteur RAG sont configurés | évaluation (SA-58) ; premier essai réel le 21/12 : 2 questions sur 2 bien répondues et citées dans le chat ; en recherche seule, 5 bons passages sur 6 dans les 5 premiers |
| Agent (SA-61 à 63) | architecture consignée (ADR-07, SA-61), graphe, outils, cartes sources, droits, sécurité des actions (SA-63 : confirmation explicite, rôles, appels répétés limités) | essai avec le vrai modèle, vérificateur de chiffres, langue et repli |
| Orientation (SA-65 à 67) | outils, orientation, réglages admin, page Profil du candidat | effet de l'objectif |
| Équivalence (SA-70 à 72) | dossier, calcul, rapport, décision | cursus officiels publiés, embeddings ; aucun résultat réel avant |
| Pré-inscription et rendez-vous (SA-74 à 76) | pré-inscription et rendez-vous guidés dans le chat, API ; relevé de notes et diplôme obligatoires (dépôt dans la page « Pré-inscription ») ; formulaire de pré-inscription en 4 étapes avec récapitulatif avant soumission (SA-89) ; page « Rendez-vous » : calendrier des créneaux, réservation, confirmation, annulation, export agenda (SA-90) ; page staff `/staff/candidats` : suivi des dossiers, tests et rendez-vous, avec filtres et fiche (SA-97) | e-mails, écran staff des pièces |
| Entretien (SA-78 à 80) | banque de questions (SA-78) : toutes les formations et spécialités officielles, en brouillon ; passage du test dans le chat et par l'API, avec reprise (SA-79) ; note, rapport et validation par le responsable, avec une page staff (SA-80) ; page `/staff/questions` : critères de notation, relecture une par une, création, correction, validation et retrait des questions | relecture des questions et définition des critères par un responsable (sans elles, aucun test ne se crée), essai du rapport avec Qwen3-14B |

## À ne pas oublier
- **Retirer les en-têtes `X-Dev-*`** du backend et des tests (le sélecteur de rôle du front est retiré) : voir `02-architecture.md`.
- Tarifs et conditions d'admission sont en brouillon : un responsable doit les confirmer avant que l'agent puisse les donner.