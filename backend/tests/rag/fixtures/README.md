# Documents de test (SA-46)

Petits fichiers écrits pour les tests, **sans valeur officielle** : ce ne sont pas des documents de
l'établissement, leurs montants et leurs dates ne sont pas réels, et ils ne contiennent aucune donnée
personnelle. Leur titre commence par « DOCUMENT DE TEST ». Format texte/Markdown lu par `Utf8TextExtractor` (`tests/rag/doubles.py`) ; le
caractère saut de page (`\f`) sépare les pages. Chaque fichier parle des « frais
d'inscription » pour qu'une même question les touche tous : seul le filtre « publié et
autorisé » doit faire la différence. Un mot-repère en majuscules identifie chaque cas.

| Fichier | Cas testé | Citable ? |
|---|---|---|
| `guide_licence_v1.md` | version 1, remplacée par la version 2 (validité terminée) | non |
| `guide_licence_v2.md` | version 2 publiée, valide aujourd'hui (2 pages) | **oui** |
| `reglement_brouillon.md` | version en brouillon (`draft`) | non |
| `brochure_archivee.md` | version archivée (`archived`) | non |
| `faq_document_retire.md` | version publiée d'un document retiré (`archived_at`) | non |
| `guide_futur.md` | version publiée, valable seulement à partir d'une date future | non |
| `guide_isb.md` | version publiée d'une autre institution (filtre par institution) | oui |
