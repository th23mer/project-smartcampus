# SA-57 — Jeu d’évaluation de la recherche documentaire

## Corpus IIT

| Formation | Code documentaire | PDF officiel |
| --- | --- | --- |
| Licence informatique GLSI | `SA57-IIT-GLSI` | [Plan_EtudeLicence-Info-1.pdf](https://iit.tn/wp-content/uploads/2025/08/Plan_EtudeLicence-Info-1.pdf) |
| Génie informatique ARSI | `SA57-IIT-ARSI` | [Plan_EtudeARSI-1.pdf](https://iit.tn/wp-content/uploads/2025/08/Plan_EtudeARSI-1.pdf) |

Dans la base locale, les deux versions 1 sont publiées (`published`) et indexées (`indexed`).

## Retrouver les versions sur une autre installation

Les UUID varient selon l’installation. Exécuter cette requête en lecture seule dans la base cible avec un compte autorisé à consulter les deux tables.

```sql
SELECT d.code, d.id AS document_id, v.id AS document_version_id,
       v.version_number, v.publication_status, v.index_status
FROM document AS d
JOIN document_version AS v ON v.document_id = d.id
WHERE d.code IN ('SA57-IIT-GLSI', 'SA57-IIT-ARSI')
  AND v.version_number = 1;
```

Vérifier que la requête renvoie une ligne par code avec les états `published` et `indexed`. Si une version manque ou présente un autre état, signaler l’écart avant l’évaluation.

## Contenu et lecture des cas

[cases.json](cases.json) contient 6 cas et 18 formulations. Chaque cas propose la même question en français (`fr`), en tunisien en écriture arabe (`tn`) et en Arabizi (`arabizi`).

- **4 réponses présentes** (SA57-01 à SA57-04). Un passage doit correspondre à la filière demandée (`program`) et contenir tous les éléments de `expected_source.required_elements` pour la même matière, avec le bon semestre et le bon nombre de crédits. Vérifier le PDF et la page de référence (numérotation à partir de 1). Pour SA57-01 et SA57-04, `distractor` décrit un passage de l’autre filière à écarter.
- **2 réponses absentes du corpus** (SA57-05 et SA57-06). « Absente du corpus » signifie que l’information demandée ne figure dans aucun de ces deux PDF. Le champ `expected_source` vaut `null`. Comparer le passage proche (`near_match`) à l’information manquante (`missing_information`). Les crédits du stage ne donnent pas sa durée en semaines. L’ordre des cours ne suffit pas à établir les prérequis de Machine Learning.

## Périmètre de SA-58

Limiter la recherche aux deux `document_version_id` obtenus ci-dessus avant de classer les passages. Conserver les contrôles de publication et de validité. Laisser le PDF fictif de SA-54 en place, sans l’archiver ni le supprimer. Le filtre sur les deux versions l’exclut de l’évaluation.
