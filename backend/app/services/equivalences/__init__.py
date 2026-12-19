"""Équivalences (SA-70 à SA-72 ; SA-3 P4, contrat SA-5 §5.8).

- `requests` : demande, matières confirmées par le candidat, transitions, décisions du staff ;
- `documents` : relevés et descriptifs (dépôt, lecture, retrait) ;
- `pdf_text` : texte d'un PDF (code) ;
- `extraction` : lecture structurée par le LLM, chaque valeur vérifiée dans le texte source ;
- `comparison` : calcul pur (paires, scores, verdict proposé, taux indicatif) ;
- `rationale` : justification rédigée par le LLM à partir des faits calculés ;
- `queue` : jobs `equivalence_analysis` et état d'attente du modèle.
"""
